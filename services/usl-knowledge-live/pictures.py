"""Smaller versions of the images. A board shows hundreds of them from afar: at full
size a browser spends seconds on each zoom, and minutes on a slow network.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import logging
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import get_context
from pathlib import Path

from PIL import Image, ImageOps

from rooms import IMAGE_TYPES, write_atomic

_logger = logging.getLogger("usl.knowledge.pictures")
# The longest side of each version; the editor has the same list.
SIZES = (256, 1024)
# An image of more pixels takes too much memory to open. A photo is opened at a part of its size.
LARGEST = 4096 * 4096
# How often to look for new images, in seconds.
PAUSE = 20
# An image may take 300 MB to open, or crash what opens it, and this service keeps what people
# write. So a process of its own opens them, one at a time, and it is the one that may stop.
_worker = None


def _first_to_stop() -> None:
    """When the memory runs out, the system stops this process and not the service."""
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")


def _kept(folder: Path, source: Path | bytes, size: int) -> Path:
    if isinstance(source, Path):
        # Its last change tells one content from another without reading it.
        stat = source.stat()
        source = f"{source}\n{stat.st_mtime_ns}\n{stat.st_size}".encode()
    return folder / f"{hashlib.sha256(source).hexdigest()}-{size}"


def _make(source: Path | bytes, size: int, kept: Path) -> bytes | None:
    if kept.is_file():
        # Somebody else asked for it meanwhile.
        return kept.read_bytes()
    with Image.open(source if isinstance(source, Path) else io.BytesIO(source)) as image:
        # One that moves stands still from afar only.
        if max(image.size) <= size or (size > SIZES[0] and getattr(image, "is_animated", False)):
            return None
        image.draft(None, (size * 2, size * 2))
        if image.width * image.height > LARGEST:
            return None
        if image.mode in ("1", "P", "PA"):
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
        image.thumbnail((size, size))
        # A phone writes how it was held next to the picture, not in it.
        image = ImageOps.exif_transpose(image)
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        image = image.convert("RGBA" if image.has_transparency_data else "RGB")
        result = io.BytesIO()
        image.save(result, "WEBP", quality=82, method=3, icc_profile=profile)
    with contextlib.suppress(OSError):
        # On a full disk it is made again next time.
        write_atomic(kept, result.getvalue())
    return result.getvalue()


async def smaller(folder: Path, source: Path | bytes, size: int) -> bytes | None:
    """An image with sides of `size` at most, or nothing when it is no larger or cannot be opened."""
    global _worker
    worker = _worker = _worker or ProcessPoolExecutor(1, get_context("spawn"), _first_to_stop)
    try:
        kept = _kept(folder, source, size)
        if kept.is_file():
            return kept.read_bytes()
        return await asyncio.get_running_loop().run_in_executor(worker, _make, source, size, kept)
    except Exception as error:  # noqa: BLE001 - a file from anywhere, and Pillow raises many kinds
        _logger.warning("No smaller version of an image: %s", error)
        if isinstance(error, BrokenProcessPool) and _worker is worker:
            _worker = None
        return None


def stop() -> None:
    global _worker
    if _worker:
        _worker.shutdown(wait=False, cancel_futures=True)
        _worker = None


def _images(root: Path) -> dict[Path, int]:
    """Every image of the canvases, with the time of its last change."""
    found = {}
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        for name in names:
            if Path(name).suffix.lower() in IMAGE_TYPES and not name.startswith("."):
                with contextlib.suppress(OSError):
                    path = Path(folder, name)
                    found[path] = path.stat().st_mtime_ns
    return found


async def prepare(root: Path, folder: Path) -> None:
    """Make the smallest versions before anybody opens the board, wherever an image comes from."""
    ready = {}
    while True:
        there = await asyncio.to_thread(_images, root)
        for path in [path for path, changed in there.items() if ready.get(path) != changed]:
            await smaller(folder, path, SIZES[0])
        ready = there
        await asyncio.sleep(PAUSE)
