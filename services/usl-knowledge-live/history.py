"""Show a canvas or a note as it was at any moment, from its journal.

    python history.py "Project/Vision.canvas" "2026-12-22 21:40" > then.canvas

Git keeps a version every few minutes at most; the journal keeps every change.
Times are those of the server.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from pycrdt import Doc

from rooms import journals, kind_of


def at(state_root: Path, path: str, moment: float) -> dict:
    """Return the canvas or the note as it was at this time."""
    doc = Doc()
    for journal in journals(state_root, path):
        for when, whole, update in journal.read():
            if when > moment:
                break
            if whole:
                doc = Doc()
            doc.apply_update(update)
    return kind_of(path).export(doc)


if __name__ == "__main__":
    wanted, when = sys.argv[1:]
    then = at(Path(os.environ["USL_KNOWLEDGE_STATE"]), wanted, datetime.fromisoformat(when).timestamp())
    print(kind_of(wanted).serialize(then))
