"""Tests for app.notebook_cells and write_file's append / notebook handling."""
import json
import os
from unittest.mock import patch

import pytest

from app.notebook_cells import append_cells, cells_from_percent, notebook_from_content

PERCENT = """# %% [markdown]
# # Flightplan on FABRIC
# Split P4 programs across nodes.

# %%
from fabrictestbed_extensions.fablib.fablib import FablibManager
fablib = FablibManager()
"""


def test_cells_from_percent_splits_markdown_and_code():
    cells = cells_from_percent(PERCENT)
    assert [c["cell_type"] for c in cells] == ["markdown", "code"]
    assert cells[0]["source"] == ["# Flightplan on FABRIC\n", "Split P4 programs across nodes."]
    assert cells[1]["source"][-1] == "fablib = FablibManager()"
    assert cells[1]["outputs"] == [] and cells[1]["execution_count"] is None


def test_text_before_first_marker_is_a_code_cell():
    cells = cells_from_percent("import os\n# %%\nprint(1)\n")
    assert [c["source"] for c in cells] == [["import os"], ["print(1)"]]


def test_empty_cells_are_dropped():
    assert cells_from_percent("# %%\n\n# %% [md]\n\n") == []


def test_notebook_from_json_is_kept_as_is():
    nb = {"cells": [{"cell_type": "code", "source": ["x"]}], "metadata": {"a": 1}, "nbformat": 4, "nbformat_minor": 5}
    result, count = notebook_from_content(json.dumps(nb))
    assert result == nb and count == 1


def test_append_cells_builds_a_notebook_in_parts():
    nb, added = append_cells(None, PERCENT)
    assert added == 2
    nb, added = append_cells(json.dumps(nb), "# %%\nslice = fablib.new_slice('fp')\n")
    assert added == 1
    assert len(nb["cells"]) == 3
    assert nb["nbformat"] == 4


def test_append_to_non_notebook_raises():
    with pytest.raises(ValueError):
        append_cells("not json", "# %%\nx\n")


@pytest.fixture
def storage(tmp_path):
    with patch("app.user_context.get_user_storage", return_value=str(tmp_path)):
        yield tmp_path


async def test_write_file_appends_text(storage):
    from app.routes.ai_chat import execute_tool

    await execute_tool("write_file", {"path": "a/run.sh", "content": "line1\n"})
    result = json.loads(await execute_tool("write_file", {"path": "a/run.sh", "content": "line2\n", "append": True}))
    assert result["status"] == "appended"
    assert (storage / "a" / "run.sh").read_text() == "line1\nline2\n"


async def test_write_file_builds_notebook_from_percent_parts(storage):
    from app.routes.ai_chat import execute_tool

    first = json.loads(await execute_tool("write_file", {"path": "nb/exp.ipynb", "content": PERCENT}))
    assert first["status"] == "written" and first["total_cells"] == 2
    second = json.loads(await execute_tool("write_file", {
        "path": "nb/exp.ipynb", "content": "# %%\nprint('more')\n", "append": True,
    }))
    assert second == {**second, "status": "appended", "cells_added": 1, "total_cells": 3}
    nb = json.loads((storage / "nb" / "exp.ipynb").read_text())
    assert [c["cell_type"] for c in nb["cells"]] == ["markdown", "code", "code"]


async def test_write_file_append_to_broken_notebook_errors(storage):
    from app.routes.ai_chat import execute_tool

    os.makedirs(storage / "nb")
    (storage / "nb" / "bad.ipynb").write_text("{oops")
    result = json.loads(await execute_tool("write_file", {"path": "nb/bad.ipynb", "content": "# %%\nx\n", "append": True}))
    assert "error" in result
    assert (storage / "nb" / "bad.ipynb").read_text() == "{oops"
