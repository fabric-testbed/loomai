"""find_resource_slot result parsing (FABRIC returns ``windows``)."""

import asyncio
from unittest.mock import MagicMock, patch

from app.find_slot import slot_windows


def test_reads_windows():
    w = [{"start": "2026-12-29T04:00:00+00:00", "end": "2026-12-30T04:00:00+00:00"}]
    assert slot_windows({"windows": w, "total": 1}) == w


def test_falls_back_to_slots():
    assert slot_windows({"slots": [{"start": "a"}]}) == [{"start": "a"}]


def test_windows_win_over_slots():
    assert slot_windows({"windows": [], "slots": [{"start": "a"}]}) == []


def test_bad_input_is_empty():
    assert slot_windows(None) == []
    assert slot_windows({"windows": None}) == []
    assert slot_windows({"windows": ["junk", {"start": "a"}]}) == [{"start": "a"}]


def test_find_slot_for_site_reads_windows():
    from app.routes import schedule

    fablib = MagicMock()
    fablib.find_resource_slot.return_value = {
        "windows": [{"start": "2026-12-29T04:00:00+00:00", "end": "x"}], "total": 1,
    }

    async def run_now(fn, *a, **k):
        return fn(*a, **k)

    with patch.object(schedule, "get_fablib", return_value=fablib), \
         patch.object(schedule, "run_in_fablib_pool", side_effect=run_now):
        got = asyncio.run(schedule._find_slot_for_site("CERN", 2, 8, 10, ""))
    assert got == {"site": "CERN", "earliest_time": "2026-12-29T04:00:00+00:00"}
