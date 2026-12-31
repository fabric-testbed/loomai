"""Lazy-install manager for AI tools — installs into persistent volume on first use."""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# Base directory for lazy-installed tools (inside the Docker volume)
def _get_ai_tools_dir() -> str:
    from app.settings_manager import get_ai_tools_dir
    return get_ai_tools_dir()

# Module-level constants — computed lazily to avoid circular imports at import time.
# Callers that need the current value should call _get_ai_tools_dir() directly.
# These are set at import time for backward compatibility with direct importers.
_STORAGE_DIR = os.environ.get("FABRIC_STORAGE_DIR", "/home/fabric/work")
AI_TOOLS_DIR = os.path.join(_STORAGE_DIR, ".ai-tools")
_VENV_DIR = os.path.join(AI_TOOLS_DIR, "venv")
_NPM_DIR = os.path.join(AI_TOOLS_DIR, "npm")
_MANIFEST_PATH = os.path.join(AI_TOOLS_DIR, ".installed.json")
_LOCK_DIR = os.path.join(AI_TOOLS_DIR, ".locks")

# Tool registry — defines what to install for each tool
TOOL_REGISTRY: dict[str, dict] = {
    "antigravity": {
        "type": "shell",
        "install_cmd": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
        "binary": "agy",
        "display_name": "Antigravity",
        "size_estimate": "~500 MB",
    },
    "codex": {
        "type": "npm",
        "packages": ["@openai/codex"],
        "binary": "codex",
        "display_name": "Codex",
        "size_estimate": "~300 MB",
    },
    "claude": {
        "type": "npm",
        "packages": ["@anthropic-ai/claude-code@2.1.202"],
        "binary": "claude",
        "display_name": "Claude Code",
        "size_estimate": "~1 GB",
    },
    "aider": {
        "type": "pip",
        "packages": ["aider-chat", "streamlit"],
        "binary": "aider",
        "display_name": "Aider",
        "size_estimate": "~900 MB",
    },
    "opencode": {
        "type": "npm",
        "packages": ["opencode-ai"],
        "binary": "opencode",
        "display_name": "OpenCode",
        "size_estimate": "~200 MB",
    },
    "goose": {
        "type": "archive",
        "archive_url": (
            "https://github.com/aaif-goose/goose/releases/download/v1.41.0/"
            "goose-x86_64-unknown-linux-gnu.tar.bz2"
        ),
        "archive_member": "goose",
        "binary": "goose",
        "display_name": "Goose",
        "size_estimate": "~200 MB",
    },
    "crush": {
        "type": "npm",
        "packages": ["@charmland/crush"],
        "binary": "crush",
        "display_name": "Crush",
        "size_estimate": "~150 MB",
    },
    "pi": {
        "type": "npm",
        "packages": [
            "@earendil-works/pi-coding-agent@0.80.3",
            "pi-mcp-adapter@2.10.0",
            "@gotgenes/pi-permission-system@16.0.1",
            "pi-subagents@0.33.1",
            "pi-web-access@0.10.7",
            "@lebronj/pi-lsp@0.0.3",
            "pyright@1.1.411",
        ],
        "binary": "pi",
        "display_name": "Pi",
        "size_estimate": "~700 MB",
    },
    "deepagents": {
        "type": "pip",
        "packages": ["deepagents-cli[anthropic]"],
        "binary": "deepagents",
        "display_name": "Deep Agents",
        "size_estimate": "~500 MB",
    },
    "jupyterlab": {
        "type": "pip",
        "packages": ["jupyterlab", "jupyter-ai", "ipykernel", "pandas", "matplotlib",
                     "numpy", "fabrictestbed-extensions", "plotly", "scipy", "seaborn",
                     "ipywidgets", "requests"],
        "binary": "jupyter",
        "display_name": "JupyterLab",
        "size_estimate": "~250 MB",
    },
}

# Estimated disk space requirements in MB per tool (used for pre-flight checks)
_SIZE_MB: dict[str, int] = {
    "antigravity": 500,
    "codex": 300,
    "claude": 1000,
    "aider": 900,
    "opencode": 200,
    "goose": 200,
    "crush": 150,
    "pi": 700,
    "deepagents": 500,
    "jupyterlab": 250,
}


def _ensure_dirs() -> None:
    """Create the AI tools directory structure."""
    os.makedirs(AI_TOOLS_DIR, exist_ok=True)
    os.makedirs(_LOCK_DIR, exist_ok=True)


def _venv_bin() -> str:
    return os.path.join(_VENV_DIR, "bin")


def _venv_python() -> str:
    return os.path.join(_venv_bin(), "python")


def _npm_bin() -> str:
    return os.path.join(_NPM_DIR, "bin")


def _ensure_venv() -> None:
    """Create the virtualenv if it doesn't exist."""
    if os.path.isfile(_venv_python()):
        return
    logger.info("Creating AI tools virtualenv at %s", _VENV_DIR)
    subprocess.run(
        [sys.executable, "-m", "venv", _VENV_DIR],
        check=True,
        capture_output=True,
    )
    # Upgrade pip in the venv
    subprocess.run(
        [os.path.join(_venv_bin(), "pip"), "install", "--upgrade", "pip"],
        capture_output=True,
    )


def _ensure_npm_prefix() -> None:
    """Create the npm prefix directory."""
    os.makedirs(_NPM_DIR, exist_ok=True)


def _local_bin() -> str:
    return os.path.join(os.path.expanduser("~"), ".local", "bin")


def get_tool_binary_path(tool_id: str) -> str | None:
    """Return the full path to a tool's binary, or None if not found."""
    info = TOOL_REGISTRY.get(tool_id)
    if not info:
        return None
    binary = info["binary"]
    if info["type"] == "pip":
        path = os.path.join(_venv_bin(), binary)
    elif info["type"] in {"archive", "shell"}:
        # Archive and shell-installed tools typically land in ~/.local/bin
        path = os.path.join(_local_bin(), binary)
    else:
        path = os.path.join(_npm_bin(), binary)
    if os.path.isfile(path):
        return path
    # Fall back to system-wide install (e.g. pre-installed in Docker image)
    return shutil.which(binary)


def is_tool_installed(tool_id: str) -> bool:
    """Check if a tool's binary exists on disk."""
    return get_tool_binary_path(tool_id) is not None


def get_tool_env() -> dict[str, str]:
    """Return env dict with PATH extended for lazy-installed tools."""
    env = dict(os.environ)
    extra_paths = []
    if os.path.isdir(_venv_bin()):
        extra_paths.append(_venv_bin())
    if os.path.isdir(_npm_bin()):
        extra_paths.append(_npm_bin())
    if os.path.isdir(_local_bin()):
        extra_paths.append(_local_bin())
    if extra_paths:
        env["PATH"] = ":".join(extra_paths) + ":" + env.get("PATH", "")
    return env


def _npm_package_name(package_spec: str) -> str:
    """Return the package name portion of an npm package spec."""
    if package_spec.startswith("@"):
        version_marker = package_spec.find("@", 1)
        return package_spec[:version_marker] if version_marker != -1 else package_spec
    return package_spec.split("@", 1)[0]


def _npm_package_version(package_spec: str) -> str | None:
    if package_spec.startswith("@"):
        version_marker = package_spec.find("@", 1)
        return package_spec[version_marker + 1:] if version_marker != -1 else None
    if "@" not in package_spec:
        return None
    return package_spec.rsplit("@", 1)[1]


def _npm_package_path(package_name: str) -> str:
    return os.path.join(_NPM_DIR, "lib", "node_modules", *package_name.split("/"))


def _npm_installed_version(package_name: str) -> str | None:
    package_json = os.path.join(_npm_package_path(package_name), "package.json")
    try:
        with open(package_json, encoding="utf-8") as f:
            data = json.load(f)
        version = data.get("version")
        return str(version) if version else None
    except Exception:
        return None


def _npm_tool_version_status(info: dict, installed: bool) -> dict:
    if info.get("type") != "npm":
        return {}

    package_versions = {}
    version_drift = False
    for package_spec in info.get("packages", []):
        pinned = _npm_package_version(package_spec)
        if not pinned:
            continue
        package_name = _npm_package_name(package_spec)
        installed_version = _npm_installed_version(package_name)
        drift = bool(installed and installed_version != pinned)
        package_versions[package_name] = {
            "pinned": pinned,
            "installed": installed_version,
            "drift": drift,
        }
        version_drift = version_drift or drift

    if not package_versions:
        return {}

    first_name = next(iter(package_versions))
    first = package_versions[first_name]
    status = {
        "pinned_version": first["pinned"],
        "version_drift": version_drift,
        "package_versions": package_versions,
    }
    if first["installed"]:
        status["installed_version"] = first["installed"]
    return status


def _npm_tool_needs_upgrade(info: dict) -> bool:
    if info.get("type") != "npm":
        return False
    for package_spec in info.get("packages", []):
        pinned = _npm_package_version(package_spec)
        if not pinned:
            continue
        package_name = _npm_package_name(package_spec)
        if _npm_installed_version(package_name) != pinned:
            return True
    return False


def tool_needs_upgrade(tool_id: str) -> bool:
    info = TOOL_REGISTRY.get(tool_id)
    if not info or not is_tool_installed(tool_id):
        return False
    return _npm_tool_needs_upgrade(info)


def get_all_tool_status() -> dict[str, dict]:
    """Return install status for all tools."""
    result = {}
    for tool_id, info in TOOL_REGISTRY.items():
        installed = is_tool_installed(tool_id)
        result[tool_id] = {
            "installed": installed,
            "display_name": info["display_name"],
            "size_estimate": info["size_estimate"],
            "type": info["type"],
        }
        result[tool_id].update(_npm_tool_version_status(info, installed))
    return result


def _is_public_managed_harness(tool_id: str) -> bool:
    try:
        from app.harness_config import PUBLIC_MANAGED_HARNESSES

        return tool_id in PUBLIC_MANAGED_HARNESSES
    except Exception:
        return tool_id in {"opencode", "goose", "pi", "aider", "crush", "codex", "claude"}


class _ToolLock:
    """File-based lock to prevent concurrent installs of the same tool."""

    def __init__(self, tool_id: str):
        _ensure_dirs()
        self._path = os.path.join(_LOCK_DIR, f"{tool_id}.lock")
        self._fd: int | None = None

    def acquire(self) -> bool:
        self._fd = os.open(self._path, os.O_CREAT | os.O_WRONLY)
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Write our PID for diagnostics
            os.ftruncate(self._fd, 0)
            os.write(self._fd, str(os.getpid()).encode())
            return True
        except OSError:
            os.close(self._fd)
            self._fd = None
            return False

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
            try:
                os.unlink(self._path)
            except OSError:
                pass


def check_disk_space(tool_id: str) -> dict:
    """Check if enough disk space is available for a tool install."""
    required_mb = _SIZE_MB.get(tool_id, 500)
    storage_dir = os.environ.get("FABRIC_STORAGE_DIR", "/home/fabric/work")
    try:
        usage = shutil.disk_usage(storage_dir)
        available_mb = usage.free // (1024 * 1024)
        total_mb = usage.total // (1024 * 1024)
        used_mb = usage.used // (1024 * 1024)
        # Require 20% buffer beyond the estimate
        needed_mb = int(required_mb * 1.2)
        return {
            "ok": available_mb >= needed_mb,
            "required_mb": required_mb,
            "available_mb": available_mb,
            "total_mb": total_mb,
            "used_mb": used_mb,
            "message": (
                f"{available_mb} MB available, {required_mb} MB required"
                if available_mb >= needed_mb
                else f"Insufficient disk space: {available_mb} MB available, need ~{needed_mb} MB"
            ),
        }
    except Exception as e:
        return {
            "ok": True,
            "required_mb": required_mb,
            "available_mb": -1,
            "total_mb": -1,
            "used_mb": -1,
            "message": f"Could not check disk space: {e}",
        }


async def install_tool(
    tool_id: str,
    progress_callback=None,
) -> bool:
    """Install a tool. Streams progress via optional callback.

    progress_callback(line: str) is called for each line of install output.
    Returns True on success.
    """
    info = TOOL_REGISTRY.get(tool_id)
    if not info:
        if progress_callback:
            await progress_callback(f"Unknown tool: {tool_id}\r\n")
        return False

    installed = is_tool_installed(tool_id)
    needs_upgrade = bool(installed and _npm_tool_needs_upgrade(info))

    if installed and not needs_upgrade:
        if progress_callback:
            await progress_callback(f"{info['display_name']} is already installed.\r\n")
        await _run_post_install_hook(tool_id, progress_callback)
        return True
    if installed and needs_upgrade and progress_callback:
        await progress_callback(
            f"{info['display_name']} is installed but does not match the pinned version; upgrading.\r\n"
        )

    # Pre-flight disk space check
    space = check_disk_space(tool_id)
    if not space["ok"]:
        if progress_callback:
            await progress_callback(
                f"\x1b[31m{space['message']}\x1b[0m\r\n"
            )
        return False

    lock = _ToolLock(tool_id)
    if not lock.acquire():
        if progress_callback:
            await progress_callback(
                f"{info['display_name']} is being installed by another process. Please wait...\r\n"
            )
        # Wait for the other install to finish
        for _ in range(300):  # up to 5 minutes
            await asyncio.sleep(1)
            if is_tool_installed(tool_id) and not _npm_tool_needs_upgrade(info):
                if progress_callback:
                    await progress_callback(f"{info['display_name']} is now available.\r\n")
                await _run_post_install_hook(tool_id, progress_callback)
                return True
        if progress_callback:
            await progress_callback("Timed out waiting for install.\r\n")
        return False

    try:
        _ensure_dirs()
        if progress_callback:
            await progress_callback(
                f"\x1b[36mInstalling {info['display_name']} ({info['size_estimate']})...\x1b[0m\r\n"
            )

        if info["type"] == "pip":
            success = await _install_pip(info["packages"], progress_callback)
        elif info["type"] == "shell":
            success = await _install_shell(info["install_cmd"], info["binary"], progress_callback)
        elif info["type"] == "archive":
            success = await _install_archive_binary(
                info["archive_url"],
                info.get("archive_member", info["binary"]),
                info["binary"],
                progress_callback,
            )
        else:
            success = await _install_npm(info["packages"], progress_callback)

        if success and info["type"] == "npm" and _npm_tool_needs_upgrade(info):
            success = False
            if progress_callback:
                await progress_callback(
                    "\x1b[31mNpm install completed, but managed package versions "
                    "still do not match pinned specs.\x1b[0m\r\n"
                )

        if success:
            _update_manifest(tool_id, info)
            if progress_callback:
                await progress_callback(
                    f"\x1b[32m{info['display_name']} installed successfully.\x1b[0m\r\n"
                )

            # Post-install hooks
            await _run_post_install_hook(tool_id, progress_callback)
        else:
            if progress_callback:
                await progress_callback(
                    f"\x1b[31mFailed to install {info['display_name']}.\x1b[0m\r\n"
                )
        return success
    finally:
        lock.release()


async def _run_post_install_hook(tool_id: str, progress_callback=None) -> None:
    """Run best-effort setup that makes an installed tool ready to launch."""
    if tool_id == "jupyterlab":
        _setup_jupyter_config()
        return
    if not _is_public_managed_harness(tool_id):
        return
    try:
        from app.harness_config import sync_harness_defaults
        from app.settings_manager import get_storage_dir

        workspace = Path(get_storage_dir())
        home = Path(os.path.expanduser("~"))
        sync_harness_defaults(workspace=workspace, home=home, harnesses=[tool_id])
        from app.routes.ai_terminal import _sync_agent_home, agents_run_separately
        if agents_run_separately():
            _sync_agent_home(str(workspace), [tool_id])
        display_name = TOOL_REGISTRY.get(tool_id, {}).get("display_name", tool_id)
        if progress_callback:
            await progress_callback(f"{display_name} LoomAI harness defaults synchronized.\r\n")
    except Exception as exc:
        logger.warning("Failed to synchronize %s harness defaults after install: %s", tool_id, exc)
        if progress_callback:
            await progress_callback(
                f"\x1b[33mWarning: {tool_id} installed, but harness defaults could not be synchronized: {exc}\x1b[0m\r\n"
            )


async def _install_pip(packages: list[str], progress_callback=None) -> bool:
    """Install pip packages into the venv."""
    _ensure_venv()
    pip = os.path.join(_venv_bin(), "pip")
    cmd = [pip, "install", "--no-cache-dir"] + packages
    return await _run_install_cmd(cmd, progress_callback)


def _pip_local_env() -> dict[str, str]:
    env = get_tool_env()
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_INPUT"] = "1"
    env["PIP_NO_INDEX"] = "1"
    return env


def _pip_uninstall_cmd(packages: list[str]) -> list[str] | None:
    python = _venv_python()
    if os.path.isfile(python):
        return [
            python,
            "-m",
            "pip",
            "--disable-pip-version-check",
            "uninstall",
            "-y",
            *packages,
        ]
    pip = os.path.join(_venv_bin(), "pip")
    if os.path.isfile(pip):
        return [
            pip,
            "--disable-pip-version-check",
            "uninstall",
            "-y",
            *packages,
        ]
    return None


def _venv_site_packages_dirs() -> list[Path]:
    """Return site-packages directories inside the shared AI tools venv."""
    lib_dir = Path(_VENV_DIR) / "lib"
    if not lib_dir.is_dir():
        return []
    return [
        path
        for path in sorted(lib_dir.glob("python*/site-packages"))
        if path.is_dir()
    ]


async def _restore_pip_vendored_certifi(progress_callback=None) -> bool:
    """Restore pip's vendored certifi bundle from top-level certifi if missing."""
    ok = True
    repaired = False
    for site_packages in _venv_site_packages_dirs():
        vendored_dir = site_packages / "pip" / "_vendor" / "certifi"
        if not vendored_dir.is_dir():
            continue
        vendored_cacert = vendored_dir / "cacert.pem"
        if vendored_cacert.is_file():
            continue
        source_cacert = site_packages / "certifi" / "cacert.pem"
        if not source_cacert.is_file():
            ok = False
            if progress_callback:
                await progress_callback(
                    f"\x1b[31mCannot restore pip vendored certifi: {source_cacert} is missing.\x1b[0m\r\n"
                )
            continue
        shutil.copy2(source_cacert, vendored_cacert)
        repaired = True
        if progress_callback:
            await progress_callback(
                f"Restored pip vendored certifi bundle from {source_cacert}\r\n"
            )
    if repaired:
        logger.info("Restored missing pip vendored certifi bundle in %s", _VENV_DIR)
    return ok


async def _repair_venv_pip(progress_callback=None) -> bool:
    python = _venv_python()
    if not os.path.isfile(python):
        if progress_callback:
            await progress_callback(
                "\x1b[31mCannot repair pip: venv python is missing.\x1b[0m\r\n"
            )
        return False
    if progress_callback:
        await progress_callback("Repairing virtualenv pip with ensurepip...\r\n")
    await _restore_pip_vendored_certifi(progress_callback)
    repaired = await _run_install_cmd(
        [python, "-m", "ensurepip", "--upgrade"],
        progress_callback,
        extra_env=_pip_local_env(),
    )
    if not repaired:
        return False
    return await _restore_pip_vendored_certifi(progress_callback)


async def _uninstall_pip(packages: list[str], progress_callback=None) -> bool:
    """Uninstall pip packages locally, repairing broken venv pip once if needed."""
    cmd = _pip_uninstall_cmd(packages)
    if cmd is None:
        return True

    success = await _run_install_cmd(cmd, progress_callback, extra_env=_pip_local_env())
    if success:
        return True

    if progress_callback:
        await progress_callback(
            "\x1b[33mPip uninstall failed; attempting local pip repair and retry.\x1b[0m\r\n"
        )
    if not await _repair_venv_pip(progress_callback):
        if progress_callback:
            await progress_callback("\x1b[31mPip repair failed. See output above.\x1b[0m\r\n")
        return False

    retry_cmd = _pip_uninstall_cmd(packages)
    if retry_cmd is None:
        return True
    success = await _run_install_cmd(retry_cmd, progress_callback, extra_env=_pip_local_env())
    if not success and progress_callback:
        await progress_callback(
            "\x1b[31mPip uninstall failed after repair attempt. See pip output above.\x1b[0m\r\n"
        )
    return success


async def _install_npm(packages: list[str], progress_callback=None) -> bool:
    """Install npm packages globally into our prefix."""
    _ensure_npm_prefix()
    cmd = ["npm", "install", "-g", f"--prefix={_NPM_DIR}"] + packages
    return await _run_install_cmd(cmd, progress_callback)


async def _verify_npm_uninstalled(
    packages: list[str],
    binary: str,
    progress_callback=None,
) -> bool:
    """Verify managed npm packages and binary links were actually removed."""
    remaining: list[str] = []
    for package in packages:
        path = _npm_package_path(package)
        if os.path.lexists(path):
            remaining.append(f"{package} ({path})")

    binary_path = os.path.join(_npm_bin(), binary)
    if os.path.lexists(binary_path):
        remaining.append(f"{binary} binary ({binary_path})")

    if not remaining:
        return True

    if progress_callback:
        await progress_callback("\x1b[31mNpm uninstall left managed files behind:\x1b[0m\r\n")
        for item in remaining:
            await progress_callback(f"\x1b[31m- {item}\x1b[0m\r\n")
    return False


async def _install_shell(install_cmd: str, binary: str, progress_callback=None) -> bool:
    """Install a tool via a shell script (e.g. curl | bash).

    The binary is expected to end up in ~/.local/bin/ or somewhere on PATH.
    """
    if progress_callback:
        await progress_callback(f"Running: {install_cmd}\r\n")

    # Ensure ~/.local/bin exists and is on PATH for the install script
    local_bin = _local_bin()
    os.makedirs(local_bin, exist_ok=True)

    env = get_tool_env()
    if local_bin not in env.get("PATH", ""):
        env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"

    success = await _run_install_cmd(
        ["bash", "-c", install_cmd],
        progress_callback,
        extra_env=env,
    )

    if success:
        # Verify the binary is actually available
        found = shutil.which(binary, path=env["PATH"])
        if not found:
            if progress_callback:
                await progress_callback(
                    f"\x1b[33mWarning: {binary} not found on PATH after install. "
                    f"Checked: {local_bin}\x1b[0m\r\n"
                )
            return False
        if progress_callback:
            await progress_callback(f"Binary found at: {found}\r\n")
    return success


def _find_archive_member(extract_dir: Path, archive_member: str) -> Path | None:
    normalized = archive_member.lstrip("./")
    candidates = [extract_dir / archive_member]
    if normalized != archive_member:
        candidates.append(extract_dir / normalized)
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    member_name = Path(normalized).name
    matches = [path for path in extract_dir.rglob(member_name) if path.is_file()]
    if len(matches) == 1:
        return matches[0]
    return None


async def _install_archive_binary(
    archive_url: str,
    archive_member: str,
    binary: str,
    progress_callback=None,
) -> bool:
    """Install a single binary from a tar.bz2 archive into ~/.local/bin."""
    local_bin = _local_bin()
    os.makedirs(local_bin, exist_ok=True)
    os.makedirs(AI_TOOLS_DIR, exist_ok=True)

    env = get_tool_env()
    path_entries = env.get("PATH", "").split(os.pathsep)
    if local_bin not in path_entries:
        env["PATH"] = f"{local_bin}{os.pathsep}{env.get('PATH', '')}"

    with tempfile.TemporaryDirectory(prefix=f"{binary}-install-", dir=AI_TOOLS_DIR) as tmp:
        tmp_dir = Path(tmp)
        archive_path = tmp_dir / "download.tar.bz2"
        extract_dir = tmp_dir / "extract"
        extract_dir.mkdir(parents=True, exist_ok=True)

        if progress_callback:
            await progress_callback(f"Downloading {binary} from {archive_url}\r\n")
        downloaded = await _run_install_cmd(
            [
                "curl",
                "-fL",
                "--show-error",
                "--silent",
                "--output",
                str(archive_path),
                archive_url,
            ],
            progress_callback,
            extra_env=env,
        )
        if not downloaded:
            if progress_callback:
                await progress_callback(
                    f"\x1b[31mDownload failed for {archive_url}. "
                    f"See curl output above.\x1b[0m\r\n"
                )
            return False

        if progress_callback:
            await progress_callback(f"Extracting {archive_path}\r\n")
        extracted = await _run_install_cmd(
            ["tar", "-xjf", str(archive_path), "-C", str(extract_dir)],
            progress_callback,
            extra_env=env,
        )
        if not extracted:
            if progress_callback:
                await progress_callback(
                    f"\x1b[31mExtraction failed for {archive_path}. "
                    f"See tar output above.\x1b[0m\r\n"
                )
            return False

        source = _find_archive_member(extract_dir, archive_member)
        if source is None:
            if progress_callback:
                await progress_callback(
                    f"\x1b[31mArchive did not contain expected member {archive_member!r}.\x1b[0m\r\n"
                )
            return False

        destination = Path(local_bin) / binary
        try:
            shutil.copy2(source, destination)
            os.chmod(destination, 0o755)
        except Exception as exc:
            logger.exception("Failed to install %s from archive member %s", binary, source)
            if progress_callback:
                await progress_callback(f"\x1b[31mFailed to install {binary}: {exc}\x1b[0m\r\n")
            return False

    found = shutil.which(binary, path=env["PATH"])
    if not found:
        if progress_callback:
            await progress_callback(
                f"\x1b[33mWarning: {binary} not found on PATH after install. "
                f"Checked: {local_bin}\x1b[0m\r\n"
            )
        return False
    if progress_callback:
        await progress_callback(f"Binary found at: {found}\r\n")
    return True


async def _run_install_cmd(cmd: list[str], progress_callback=None, extra_env: dict | None = None) -> bool:
    """Run an install command, streaming output line-by-line."""
    logger.info("Running install: %s", " ".join(cmd))
    try:
        env = extra_env if extra_env is not None else get_tool_env()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace")
            if progress_callback:
                await progress_callback(text.rstrip("\n") + "\r\n")
        await proc.wait()
        success = proc.returncode == 0
        if not success:
            logger.error("Install failed (rc=%d): %s", proc.returncode, " ".join(cmd))
        return success
    except Exception as e:
        logger.exception("Install command failed: %s", e)
        if progress_callback:
            await progress_callback(f"\x1b[31mError: {e}\x1b[0m\r\n")
        return False


def _update_manifest(tool_id: str, info: dict) -> None:
    """Update the installed tools manifest."""
    manifest = {}
    if os.path.isfile(_MANIFEST_PATH):
        try:
            with open(_MANIFEST_PATH) as f:
                manifest = json.load(f)
        except Exception:
            pass
    manifest[tool_id] = {
        "packages": info.get("packages", []),
        "type": info["type"],
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with open(_MANIFEST_PATH, "w") as f:
        json.dump(manifest, f, indent=2)


def _setup_jupyter_config() -> None:
    """Configure JupyterLab terminals and kernel (post-install hook)."""
    # Terminal config
    jupyter_dir = os.path.expanduser("~/.jupyter")
    os.makedirs(jupyter_dir, exist_ok=True)
    config_path = os.path.join(jupyter_dir, "jupyter_server_config.py")
    config_line = "c.ServerApp.terminado_settings = {'shell_command': ['/bin/bash']}\n"
    if os.path.isfile(config_path):
        with open(config_path) as f:
            if "terminado_settings" not in f.read():
                with open(config_path, "a") as f2:
                    f2.write(config_line)
    else:
        with open(config_path, "w") as f:
            f.write(config_line)

    # Jupyter AI config is written at JupyterLab startup (jupyter.py) with
    # fresh model data — no need to write it here at install time.

    # Register kernel spec pointing to venv Python explicitly
    kernel_dir = os.path.join(_VENV_DIR, "share", "jupyter", "kernels", "python3")
    os.makedirs(kernel_dir, exist_ok=True)
    kernel_spec = {
        "argv": [os.path.join(_venv_bin(), "python"), "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        "display_name": "Python 3",
        "language": "python",
    }
    with open(os.path.join(kernel_dir, "kernel.json"), "w") as f:
        json.dump(kernel_spec, f, indent=2)


async def uninstall_tool(
    tool_id: str,
    progress_callback=None,
) -> bool:
    """Uninstall a tool by removing its packages.

    progress_callback(line: str) is called for each line of output.
    Returns True on success.
    """
    info = TOOL_REGISTRY.get(tool_id)
    if not info:
        if progress_callback:
            await progress_callback(f"Unknown tool: {tool_id}\r\n")
        return False

    if not is_tool_installed(tool_id):
        if progress_callback:
            await progress_callback(f"{info['display_name']} is not installed.\r\n")
        return True

    lock = _ToolLock(tool_id)
    if not lock.acquire():
        if progress_callback:
            await progress_callback(
                f"{info['display_name']} is being modified by another process.\r\n"
            )
        return False

    try:
        if progress_callback:
            await progress_callback(
                f"\x1b[36mUninstalling {info['display_name']}...\x1b[0m\r\n"
            )

        success = False
        if info["type"] == "pip":
            success = await _uninstall_pip(info["packages"], progress_callback)
        elif info["type"] == "npm":
            packages = list(dict.fromkeys(_npm_package_name(spec) for spec in info["packages"]))
            cmd = ["npm", "uninstall", "-g", f"--prefix={_NPM_DIR}"] + packages
            success = await _run_install_cmd(cmd, progress_callback)
            if success:
                success = await _verify_npm_uninstalled(
                    packages,
                    info["binary"],
                    progress_callback,
                )
        elif info["type"] in {"archive", "shell"}:
            # Archive/shell-installed tools: remove the binary
            binary = info["binary"]
            for d in [_local_bin(), _npm_bin(), _venv_bin()]:
                path = os.path.join(d, binary)
                if os.path.isfile(path):
                    os.remove(path)
                    if progress_callback:
                        await progress_callback(f"Removed {path}\r\n")
            success = True

        if success:
            _remove_from_manifest(tool_id)
            if progress_callback:
                await progress_callback(
                    f"\x1b[32m{info['display_name']} uninstalled successfully.\x1b[0m\r\n"
                )
        else:
            if progress_callback:
                await progress_callback(
                    f"\x1b[31mFailed to uninstall {info['display_name']}.\x1b[0m\r\n"
                )
        return success
    finally:
        lock.release()


def _remove_from_manifest(tool_id: str) -> None:
    """Remove a tool from the installed tools manifest."""
    if not os.path.isfile(_MANIFEST_PATH):
        return
    try:
        with open(_MANIFEST_PATH) as f:
            manifest = json.load(f)
        manifest.pop(tool_id, None)
        with open(_MANIFEST_PATH, "w") as f:
            json.dump(manifest, f, indent=2)
    except Exception:
        pass


def fixup_jupyter_kernel() -> None:
    """Ensure JupyterLab kernel has data science packages (handles pre-existing installs)."""
    if not is_tool_installed("jupyterlab"):
        return
    venv_python = os.path.join(_venv_bin(), "python")
    kernel_json = os.path.join(_VENV_DIR, "share", "jupyter", "kernels", "python3", "kernel.json")

    # Check if kernel spec needs fixing (uses relative "python" instead of absolute path)
    needs_fix = False
    if os.path.isfile(kernel_json):
        try:
            with open(kernel_json) as f:
                spec = json.load(f)
            if spec.get("argv", [None])[0] != venv_python:
                needs_fix = True
        except Exception:
            needs_fix = True
    else:
        needs_fix = True

    if needs_fix:
        # Install missing packages
        pip = os.path.join(_venv_bin(), "pip")
        subprocess.run(
            [pip, "install", "--no-cache-dir", "ipykernel", "pandas", "matplotlib", "numpy",
             "fabrictestbed-extensions", "plotly", "scipy", "seaborn", "ipywidgets", "requests"],
            capture_output=True,
        )
        _setup_jupyter_config()
        logger.info("Fixed JupyterLab kernel spec and installed data science packages")


def clean_stale_locks() -> None:
    """Remove ALL lock files on startup.

    No install can legitimately be in progress when the server is just
    starting, so unconditionally remove every lock.  This is critical in
    K8s where persistent volumes survive container restarts and PIDs from
    the old container may be reused by unrelated processes in the new one,
    causing the old PID-alive check to wrongly keep stale locks.
    """
    if not os.path.isdir(_LOCK_DIR):
        return
    for fname in os.listdir(_LOCK_DIR):
        if not fname.endswith(".lock"):
            continue
        path = os.path.join(_LOCK_DIR, fname)
        try:
            os.unlink(path)
            logger.info("Cleaned lock on startup: %s", fname)
        except OSError:
            pass
