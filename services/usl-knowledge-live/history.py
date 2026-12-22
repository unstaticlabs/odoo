"""Show a canvas as it was at any moment, from its journal.

    python history.py "Project/Vision.canvas" "2026-12-22 21:40" > then.canvas

Git keeps a version every few minutes at most; the journal keeps every change.
Times are those of the server.
"""

from __future__ import annotations

import glob
import os
import sys
from datetime import datetime
from pathlib import Path

from pycrdt import Doc

import canvas_doc
from rooms import Journal


def at(state_root: Path, path: str, moment: float) -> dict:
    """Return the canvas as it was at this time."""
    doc = Doc()
    name = glob.escape(path.replace("/", "__"))
    for file in sorted((state_root / "journal").glob(f"{name}.????-??")):
        for when, whole, update in Journal(file).read():
            if when > moment:
                break
            if whole:
                doc = Doc()
            doc.apply_update(update)
    return canvas_doc.export(doc)


if __name__ == "__main__":
    canvas, when = sys.argv[1:]
    print(canvas_doc.serialize(at(Path(os.environ["USL_KNOWLEDGE_STATE"]), canvas, datetime.fromisoformat(when).timestamp())))
