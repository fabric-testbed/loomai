"""The policy bundle: what each tool does, declared as data.

WARP phase 1, item 1 ("effects declared"). Every tool an agent can call states
its effects in ``effects.yaml``. This module loads and validates that file and
answers three questions for the rest of the backend:

* is this tool declared? (``is_declared``) A tool that is not does not mount.
* what are its effects? (``effects_for``)
* which rulebook is in force? (``bundle_hash``)

The bundle also carries the level table (``levels.yaml``): what the gate
decides for each effect class at each level. ``app.policy.gate`` reads both.

Fail closed: if the bundle is missing or invalid, no tool is declared, so no
tool mounts and none can be called. ``load_error`` says why.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any, Iterable

logger = logging.getLogger(__name__)

POLICY_DIR = os.path.dirname(os.path.abspath(__file__))
EFFECTS_FILE = "effects.yaml"

READ, WRITE_REVERSIBLE, WRITE_IRREVERSIBLE, SPEND, COMMAND, SEND_OUTSIDE = (
    "R", "W1", "W2", "S", "X", "E",
)
EFFECT_CLASSES = (READ, WRITE_REVERSIBLE, WRITE_IRREVERSIBLE, SPEND, COMMAND, SEND_OUTSIDE)
X_TARGETS = ("container", "node", "by_argument")
SURFACES = ("chat", "harness", "rest")
SUPPORTED_VERSION = 1
LEVELS_FILE = "levels.yaml"
LEVELS = ("L0", "L1", "L2", "L3")
TABLE_DECISIONS = ("auto", "ask")
ENVIRONMENTS = ("hub", "local")

_ENTRY_KEYS = {
    "effects", "x_target", "resource_id_args", "spend_args", "path_arg", "effects_from",
}


class PolicyError(ValueError):
    """The bundle is missing, unreadable or breaks a rule of its own schema."""


@dataclass(frozen=True)
class ToolEffects:
    """One tool's declaration."""

    name: str
    surface: str
    effects: tuple[str, ...]
    x_target: str | None = None
    resource_id_args: tuple[str, ...] = ()
    spend_args: tuple[str, ...] = ()
    path_arg: str | None = None
    effects_from: str | None = None

    @property
    def read_only(self) -> bool:
        return self.effects == (READ,)

    def named_args(self) -> tuple[str, ...]:
        """Every argument the declaration refers to by name."""
        names = list(self.resource_id_args) + list(self.spend_args)
        if self.path_arg:
            names.append(self.path_arg)
        return tuple(dict.fromkeys(names))


@dataclass(frozen=True)
class LevelTable:
    """The class x level table, and how a mode maps onto it."""

    modes: dict[str, str]            # mode -> level
    default_mode: str
    invalid_mode: str
    max_level: str
    rows: dict[str, dict[str, str]]  # level -> effect class -> auto | ask
    environment_ceilings: dict[str, str]  # hub | local -> level
    model_ceilings: dict[str, str]        # model tier -> level


@dataclass(frozen=True)
class PolicyBundle:
    version: int
    tools: dict[str, dict[str, ToolEffects]]  # surface -> tool name -> declaration
    hash: str
    load_error: str | None = None
    levels: LevelTable | None = None

    def get(self, name: str, surface: str = "chat") -> ToolEffects | None:
        return self.tools.get(surface, {}).get(name)


def _string_list(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise PolicyError(f"{where} must be a non-empty list of strings")
    if len(set(value)) != len(value):
        raise PolicyError(f"{where} repeats a value")
    return tuple(value)


def _parse_entry(surface: str, name: str, raw: Any) -> ToolEffects:
    where = f"{surface}.{name}"
    if not isinstance(raw, dict):
        raise PolicyError(f"{where} must be a mapping")
    unknown = set(raw) - _ENTRY_KEYS
    if unknown:
        raise PolicyError(f"{where} has unknown field(s): {', '.join(sorted(unknown))}")
    if "effects" not in raw:
        raise PolicyError(f"{where} declares no effects")

    effects = _string_list(raw["effects"], f"{where}.effects")
    bad = [e for e in effects if e not in EFFECT_CLASSES]
    if bad:
        raise PolicyError(f"{where}.effects has unknown class(es): {', '.join(bad)}")

    x_target = raw.get("x_target")
    if COMMAND in effects:
        if x_target not in X_TARGETS:
            raise PolicyError(f"{where} has X and needs x_target, one of: {', '.join(X_TARGETS)}")
    elif x_target is not None:
        raise PolicyError(f"{where} sets x_target without the X effect")

    resource_id_args: tuple[str, ...] = ()
    if WRITE_IRREVERSIBLE in effects:
        if "resource_id_args" not in raw:
            raise PolicyError(f"{where} has W2 and needs resource_id_args")
        resource_id_args = _string_list(raw["resource_id_args"], f"{where}.resource_id_args")
    elif "resource_id_args" in raw:
        raise PolicyError(f"{where} sets resource_id_args without the W2 effect")

    spend_args: tuple[str, ...] = ()
    if "spend_args" in raw:
        if SPEND not in effects:
            raise PolicyError(f"{where} sets spend_args without the S effect")
        spend_args = _string_list(raw["spend_args"], f"{where}.spend_args")

    for key in ("path_arg", "effects_from"):
        if key in raw and not (isinstance(raw[key], str) and raw[key]):
            raise PolicyError(f"{where}.{key} must be a non-empty string")

    return ToolEffects(
        name=name,
        surface=surface,
        effects=effects,
        x_target=x_target,
        resource_id_args=resource_id_args,
        spend_args=spend_args,
        path_arg=raw.get("path_arg"),
        effects_from=raw.get("effects_from"),
    )


def parse_effects(document: Any) -> tuple[int, dict[str, dict[str, ToolEffects]]]:
    """Validate a parsed ``effects.yaml`` and return its version and declarations."""
    if not isinstance(document, dict):
        raise PolicyError("effects.yaml must be a mapping")
    unknown = set(document) - {"version", *SURFACES}
    if unknown:
        raise PolicyError(f"effects.yaml has unknown section(s): {', '.join(sorted(map(str, unknown)))}")
    version = document.get("version")
    if version != SUPPORTED_VERSION:
        raise PolicyError(f"effects.yaml version must be {SUPPORTED_VERSION}, got {version!r}")

    tools: dict[str, dict[str, ToolEffects]] = {}
    for surface in SURFACES:
        section = document.get(surface)
        if not isinstance(section, dict) or not section:
            raise PolicyError(f"effects.yaml needs a non-empty `{surface}` section")
        tools[surface] = {}
        for name, raw in section.items():
            if not isinstance(name, str) or not name:
                raise PolicyError(f"{surface} has a tool name that is not a string")
            tools[surface][name] = _parse_entry(surface, name, raw)
    return version, tools


def parse_levels(document: Any) -> LevelTable:
    """Validate a parsed ``levels.yaml`` and return the table."""
    if not isinstance(document, dict):
        raise PolicyError("levels.yaml must be a mapping")
    keys = {"version", "modes", "default_mode", "invalid_mode", "max_level", "levels", "ceilings"}
    unknown = set(document) - keys
    if unknown:
        raise PolicyError(f"levels.yaml has unknown field(s): {', '.join(sorted(map(str, unknown)))}")
    missing = keys - set(document)
    if missing:
        raise PolicyError(f"levels.yaml is missing: {', '.join(sorted(missing))}")
    if document["version"] != SUPPORTED_VERSION:
        raise PolicyError(f"levels.yaml version must be {SUPPORTED_VERSION}, got {document['version']!r}")

    max_level = document["max_level"]
    if max_level not in LEVELS:
        raise PolicyError(f"levels.yaml max_level must be one of: {', '.join(LEVELS)}")

    raw_rows = document["levels"]
    if not isinstance(raw_rows, dict) or not raw_rows:
        raise PolicyError("levels.yaml needs a non-empty `levels` table")
    rows: dict[str, dict[str, str]] = {}
    for level, row in raw_rows.items():
        if level not in LEVELS:
            raise PolicyError(f"levels.yaml has an unknown level: {level!r}")
        if not isinstance(row, dict) or set(row) != set(EFFECT_CLASSES):
            raise PolicyError(f"levels.{level} must give one decision for each of: {', '.join(EFFECT_CLASSES)}")
        bad = sorted({str(v) for v in row.values() if v not in TABLE_DECISIONS})
        if bad:
            raise PolicyError(f"levels.{level} has unknown decision(s): {', '.join(bad)}")
        rows[level] = dict(row)
    # Every level a run can land on needs a row, or a call there has no answer.
    for level in LEVELS[: LEVELS.index(max_level) + 1]:
        if level not in rows:
            raise PolicyError(f"levels.yaml has no row for {level}, which max_level {max_level} allows")

    modes = document["modes"]
    if not isinstance(modes, dict) or not modes:
        raise PolicyError("levels.yaml needs a non-empty `modes` mapping")
    for mode, level in modes.items():
        if not isinstance(mode, str) or not mode:
            raise PolicyError("levels.yaml has a mode name that is not a string")
        if level not in LEVELS:
            raise PolicyError(f"modes.{mode} must be one of: {', '.join(LEVELS)}")
    for key in ("default_mode", "invalid_mode"):
        if document[key] not in modes:
            raise PolicyError(f"levels.yaml {key} must be one of the modes")
    # A setting nobody can read must not land on a looser level than any other mode.
    strictest = min(LEVELS.index(level) for level in modes.values())
    if LEVELS.index(modes[document["invalid_mode"]]) != strictest:
        raise PolicyError("levels.yaml invalid_mode must be the mode with the lowest level")

    ceilings = document["ceilings"]
    if not isinstance(ceilings, dict) or set(ceilings) != {"environment", "model_tier"}:
        raise PolicyError("levels.yaml ceilings needs exactly `environment` and `model_tier`")
    for kind, table in ceilings.items():
        if not isinstance(table, dict):
            raise PolicyError(f"ceilings.{kind} must be a mapping")
        for key, level in table.items():
            if not isinstance(key, str) or not key or level not in LEVELS:
                raise PolicyError(f"ceilings.{kind} maps names to one of: {', '.join(LEVELS)}")
    if set(ceilings["environment"]) != set(ENVIRONMENTS):
        raise PolicyError(f"ceilings.environment must name exactly: {', '.join(ENVIRONMENTS)}")

    return LevelTable(
        environment_ceilings=dict(ceilings["environment"]),
        model_ceilings=dict(ceilings["model_tier"]),
        modes=dict(modes),
        default_mode=document["default_mode"],
        invalid_mode=document["invalid_mode"],
        max_level=max_level,
        rows=rows,
    )


def _bundle_files(policy_dir: str) -> list[str]:
    """The data files that make up the bundle, as sorted relative paths."""
    found: list[str] = []
    for root, dirs, files in os.walk(policy_dir):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for filename in files:
            if filename.endswith((".yaml", ".yml", ".txt")):
                found.append(os.path.relpath(os.path.join(root, filename), policy_dir))
    return sorted(found)


def compute_hash(policy_dir: str = POLICY_DIR) -> str:
    """Hash of every data file in the bundle: its path, then its bytes."""
    digest = hashlib.sha256()
    for rel in _bundle_files(policy_dir):
        with open(os.path.join(policy_dir, rel), "rb") as handle:
            data = handle.read()
        path = rel.replace(os.sep, "/").encode()
        digest.update(len(path).to_bytes(8, "big") + path)
        digest.update(len(data).to_bytes(8, "big") + data)
    return "sha256:" + digest.hexdigest()


def load_bundle(policy_dir: str = POLICY_DIR) -> PolicyBundle:
    """Load the bundle from disk. Never raises: a bad bundle declares nothing."""
    try:
        import yaml

        with open(os.path.join(policy_dir, EFFECTS_FILE), "r", encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        version, tools = parse_effects(document)
        with open(os.path.join(policy_dir, LEVELS_FILE), "r", encoding="utf-8") as handle:
            levels = parse_levels(yaml.safe_load(handle))
        return PolicyBundle(version=version, tools=tools, hash=compute_hash(policy_dir), levels=levels)
    except Exception as exc:  # fail closed, whatever went wrong
        logger.error("Policy bundle did not load; no tool will mount: %s", exc)
        return PolicyBundle(
            version=0,
            tools={surface: {} for surface in SURFACES},
            hash="",
            load_error=f"{type(exc).__name__}: {exc}",
        )


_bundle: PolicyBundle | None = None
_bundle_lock = threading.Lock()


def bundle() -> PolicyBundle:
    """The bundle in force. Read once per process."""
    global _bundle
    if _bundle is None:
        with _bundle_lock:
            if _bundle is None:
                _bundle = load_bundle()
    return _bundle


def reset_bundle_cache() -> None:
    """Forget the loaded bundle. For tests."""
    global _bundle
    with _bundle_lock:
        _bundle = None


def effects_for(name: str, surface: str = "chat") -> ToolEffects | None:
    return bundle().get(name, surface)


def is_declared(name: str, surface: str = "chat") -> bool:
    return effects_for(name, surface) is not None


def bundle_hash() -> str:
    """``sha256:<hex>`` of the bundle in force, or ``""`` if it did not load."""
    return bundle().hash


def _schema_name(schema: dict) -> str | None:
    function = schema.get("function") if isinstance(schema, dict) else None
    name = function.get("name") if isinstance(function, dict) else None
    return name if isinstance(name, str) else None


def mountable_tool_schemas(schemas: Iterable[dict], surface: str = "chat") -> list[dict]:
    """Drop every tool schema the bundle does not properly declare.

    The schemas are in the OpenAI function-calling shape. A tool is dropped if
    it has no declaration, or if its declaration names an argument the tool
    does not accept: a rule written against that argument could never apply.
    A dropped tool is logged as an error.
    """
    kept: list[dict] = []
    for schema in schemas:
        name = _schema_name(schema)
        declaration = effects_for(name, surface) if name is not None else None
        if declaration is None:
            logger.error("Tool %r has no effect declaration in the policy bundle; not mounted", name)
            continue
        parameters = schema["function"].get("parameters")
        properties = parameters.get("properties") if isinstance(parameters, dict) else None
        missing = undeclared_arguments(declaration, properties if isinstance(properties, dict) else ())
        if missing:
            logger.error(
                "Tool %r is declared with argument(s) it does not accept (%s); not mounted",
                name, ", ".join(missing),
            )
            continue
        kept.append(schema)
    return kept


def status() -> dict[str, Any]:
    """A summary for the health endpoint: content-free."""
    current = bundle()
    return {
        "hash": current.hash,
        "version": current.version,
        "declared": {surface: len(current.tools.get(surface, {})) for surface in SURFACES},
        "ok": current.load_error is None,
        "gate_enforcing": _gate_enforcing(),
        **({"error": current.load_error} if current.load_error else {}),
    }


def _gate_enforcing() -> bool:
    from app.policy import gate

    return gate.enforcing()


def undeclared_arguments(declaration: ToolEffects, properties: Iterable[str]) -> list[str]:
    """Arguments the declaration names that the tool does not accept."""
    accepted = set(properties)
    return [arg for arg in declaration.named_args() if arg not in accepted]
