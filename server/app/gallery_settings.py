"""Persist the two intervals and one outstanding request across container restarts."""
import json
import os
from pathlib import Path
from threading import Lock

FILE = Path("data/gallery.json")
MINUTES = int(os.getenv("INTERVAL_MINUTES", "1440"))
CHECK = int(os.getenv("CHECK_MINUTES", "15"))
if not (5 <= MINUTES <= 43200 and 5 <= CHECK <= 43200):
    raise ValueError("INTERVAL_MINUTES and CHECK_MINUTES must be between 5 and 43200")
DEFAULTS = dict(minutes=MINUTES, check=CHECK, selected=None, crc=None)
lock = Lock()


def stored():
    return json.loads(FILE.read_text()) if FILE.exists() else {}


def settings():
    return DEFAULTS | stored()


def update(*, expected=None, **changes):
    with lock:
        state = stored()
        # A download in progress must not clear a more recent selection.
        if expected is not None and state.get("selected") != expected:
            return DEFAULTS | state
        state.update(changes)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(FILE)
        return DEFAULTS | state
