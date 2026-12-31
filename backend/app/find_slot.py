"""Read the result of FABlib's ``find_resource_slot``.

The orchestrator (and the Reports API it delegates to) returns the matching
time windows under ``windows``::

    {"windows": [{"start": ..., "end": ...}], "total": 1,
     "search_start": ..., "search_end": ..., "duration_hours": 24}

LoomAI used to read ``slots``, a key FABRIC never sends, so every search
came back empty. ``slots`` is still accepted in case an older client
returns it.
"""

from typing import Any


def slot_windows(result: Any) -> list[dict[str, Any]]:
    """Return the time windows in a ``find_resource_slot`` result."""
    if not isinstance(result, dict):
        return []
    windows = result.get("windows")
    if windows is None:
        windows = result.get("slots")
    return [w for w in (windows or []) if isinstance(w, dict)]
