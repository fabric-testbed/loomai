"""Build Jupyter notebooks a few cells at a time.

A model that writes a whole notebook in one tool call has to produce all of
its JSON in a single reply, which can run past the model read timeout (seen
on a hosted session: a Flightplan notebook request timed out after 300 s and
nothing was written). ``write_file`` therefore accepts notebook content in
the "percent" script format and can append it to an existing notebook:

    # %% [markdown]
    # # Title
    # Some text.

    # %%
    from fabrictestbed_extensions.fablib.fablib import FablibManager
    fablib = FablibManager()

``# %%`` starts a code cell; ``# %% [markdown]`` (or ``# %% [md]``) starts a
markdown cell whose lines lose one leading ``# ``. Text before the first
marker becomes a code cell. Full notebook JSON is accepted too.
"""
from __future__ import annotations

import json
import re
from typing import Any

_MARKER = re.compile(r"^#\s*%%(?P<rest>.*)$")
_MARKDOWN_TAG = re.compile(r"\[\s*(markdown|md)\s*\]", re.IGNORECASE)


def empty_notebook() -> dict[str, Any]:
    return {
        "cells": [],
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def _source(lines: list[str]) -> list[str]:
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return [line + "\n" for line in lines[:-1]] + lines[-1:]


def _cell(kind: str, lines: list[str]) -> dict[str, Any] | None:
    if kind == "markdown":
        lines = [re.sub(r"^# ?", "", line) for line in lines]
    source = _source(lines)
    if not source:
        return None
    if kind == "markdown":
        return {"cell_type": "markdown", "metadata": {}, "source": source}
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": source}


def cells_from_percent(text: str) -> list[dict[str, Any]]:
    """Split percent-format text into notebook cells."""
    cells: list[dict[str, Any]] = []
    kind, lines = "code", []
    for line in text.splitlines():
        match = _MARKER.match(line)
        if match:
            cell = _cell(kind, lines)
            if cell:
                cells.append(cell)
            kind = "markdown" if _MARKDOWN_TAG.search(match.group("rest")) else "code"
            lines = []
        else:
            lines.append(line)
    cell = _cell(kind, lines)
    if cell:
        cells.append(cell)
    return cells


def parse_notebook_content(text: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return (notebook, cells): the notebook when ``text`` is notebook JSON, else
    the cells parsed from percent format."""
    stripped = text.lstrip()
    if stripped.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("cells"), list):
            return data, list(data["cells"])
    return None, cells_from_percent(text)


def append_cells(existing_text: str | None, content: str) -> tuple[dict[str, Any], int]:
    """Append ``content``'s cells to the notebook in ``existing_text`` (or a new one).

    Returns the updated notebook and how many cells were added. Raises
    ValueError when the existing file is not a notebook.
    """
    if existing_text and existing_text.strip():
        try:
            notebook = json.loads(existing_text)
        except ValueError as exc:
            raise ValueError("the existing file is not valid notebook JSON") from exc
        if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
            raise ValueError("the existing file is not a notebook")
    else:
        notebook = empty_notebook()
    _, cells = parse_notebook_content(content)
    notebook["cells"].extend(cells)
    return notebook, len(cells)


def notebook_from_content(content: str) -> tuple[dict[str, Any], int]:
    """A whole notebook from notebook JSON or percent-format text."""
    notebook, cells = parse_notebook_content(content)
    if notebook is None:
        notebook = empty_notebook()
        notebook["cells"] = cells
    return notebook, len(notebook["cells"])
