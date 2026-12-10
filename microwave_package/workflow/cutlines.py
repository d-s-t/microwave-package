"""Run-history cutlines: timestamped divider notes interleaved in the
run list, stored in `paths.RUNS_ROOT / "cutlines.json"`.

Cutlines mark external milestones between runs (for example "fix the PCB
trace" or "fix simulation port"). Keeping them in a single JSON file in
`RUNS_ROOT` avoids creating fake run folders, and `Run.list_runs()` ignores
anything in `RUNS_ROOT` without a `state.json`.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import paths

_ID = re.compile(r"cut_[0-9a-f]{12}")
_LOCK = threading.Lock()
_UNSET: Any = object()


def _storage_path() -> Path:
    return Path(paths.RUNS_ROOT) / "cutlines.json"


def normalize_message(message: Any) -> str:
    """Validate and trim a cutline message; raise ValueError if missing or blank."""
    if not isinstance(message, str):
        raise ValueError("Cutline message must be a non-empty string.")
    trimmed = message.strip()
    if not trimmed:
        raise ValueError("Cutline message cannot be empty.")
    return trimmed


def normalize_at(at: Any = None) -> str:
    """Normalize a cutline timestamp to `YYYY-MM-DDTHH:MM:SS`.

    Omitted or blank values default to the current local time. Accepts ISO
    datetime strings including `<input type="datetime-local">` values
    (`YYYY-MM-DDTHH:MM`) and strings with fractional seconds or timezone
    suffixes.
    """
    if at is None:
        return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    if isinstance(at, _dt.datetime):
        dt = at
    elif isinstance(at, str):
        text = at.strip()
        if not text:
            return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        try:
            dt = _dt.datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"Invalid cutline timestamp: {at!r}") from exc
    else:
        raise ValueError(f"Invalid cutline timestamp: {at!r}")
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _clean_entry(raw: Any) -> Optional[Dict[str, str]]:
    if not isinstance(raw, dict):
        return None
    cid = raw.get("id")
    if not isinstance(cid, str) or not _ID.fullmatch(cid):
        return None
    try:
        message = normalize_message(raw.get("message"))
        at_raw = raw.get("at")
        if not isinstance(at_raw, str) or not at_raw.strip():
            return None
        at = normalize_at(at_raw)
    except ValueError:
        return None
    return {"id": cid, "at": at, "message": message}


def _load_unlocked() -> List[Dict[str, str]]:
    path = _storage_path()
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    entries = []
    for item in data:
        cleaned = _clean_entry(item)
        if cleaned is not None:
            entries.append(cleaned)
    return entries


def _write_unlocked(entries: List[Dict[str, str]]) -> None:
    path = _storage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(entries, handle, indent=1)
    os.replace(tmp_path, path)


def _sorted_newest_first(entries: List[Dict[str, str]]) -> List[Dict[str, str]]:
    return sorted(entries, key=lambda c: c["at"], reverse=True)


def list_cutlines() -> List[Dict[str, str]]:
    """Return all cutlines sorted newest-first by `at`."""
    with _LOCK:
        return _sorted_newest_first(_load_unlocked())


def get_cutline(cutline_id: str) -> Optional[Dict[str, str]]:
    """Return one cutline by id, or None if not found."""
    if not isinstance(cutline_id, str) or not _ID.fullmatch(cutline_id):
        return None
    with _LOCK:
        for entry in _load_unlocked():
            if entry["id"] == cutline_id:
                return entry
    return None


def create_cutline(message: Any, at: Any = None) -> Dict[str, str]:
    """Create and persist a new cutline, returning the created record."""
    clean_message = normalize_message(message)
    clean_at = normalize_at(at)
    record = {
        "id": "cut_" + uuid.uuid4().hex[:12],
        "at": clean_at,
        "message": clean_message,
    }
    with _LOCK:
        entries = _load_unlocked()
        entries.append(record)
        _write_unlocked(_sorted_newest_first(entries))
    return record


def update_cutline(
    cutline_id: str,
    message: Any = _UNSET,
    at: Any = _UNSET,
) -> Optional[Dict[str, str]]:
    """Update an existing cutline's message and/or timestamp.

    Returns None when `cutline_id` does not exist. Raises ValueError for
    invalid `message` or `at`.
    """
    new_message = None if (message is _UNSET or message is None) else normalize_message(message)
    new_at = None if (at is _UNSET or at is None) else normalize_at(at)

    if not isinstance(cutline_id, str) or not _ID.fullmatch(cutline_id):
        return None

    with _LOCK:
        entries = _load_unlocked()
        updated = None
        for entry in entries:
            if entry["id"] == cutline_id:
                if new_message is not None:
                    entry["message"] = new_message
                if new_at is not None:
                    entry["at"] = new_at
                updated = dict(entry)
                break
        if updated is None:
            return None
        _write_unlocked(_sorted_newest_first(entries))
        return updated


def delete_cutline(cutline_id: str) -> bool:
    """Delete a cutline by id. Returns True if removed, False if not found."""
    if not isinstance(cutline_id, str) or not _ID.fullmatch(cutline_id):
        return False
    with _LOCK:
        entries = _load_unlocked()
        kept = [entry for entry in entries if entry["id"] != cutline_id]
        if len(kept) == len(entries):
            return False
        _write_unlocked(_sorted_newest_first(kept))
        return True
