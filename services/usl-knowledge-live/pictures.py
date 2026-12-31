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
import signal
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import get_context, parent_process
from pathlib import Path

from PIL import Image, ImageOps

from rooms import IMAGE_TYPES, write_atomic

_logger = logging.getLogger("usl.knowledge.pictures")
# The longest side of each version; the editor has the same list.
SIZES = (256, 1024)
# An image of more pixels takes too much memory to open. A photo is opened at a part of its size,
# unless it is a progressive one.
LARGEST = 4096 * 4096
# What the names of IMAGE_TYPES may hold.
FORMATS = ("PNG", "JPEG", "GIF", "WEBP")
# How often to look for new images, in seconds.
PAUSE = 20
# An image that takes longer never ends, and holds all the others.
PATIENCE = 60
# An image may take 300 MB to open, or crash what opens it, and this service keeps what people
# write. So a process of its own opens them, one at a time, and it is the one that may stop.
_worker = None


def _start() -> None:
    """When the memory runs out, the system stops this process and not the service, and it never outlives it."""
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000")
    threading.Thread(target=lambda: (parent_process().join(), os._exit(0)), daemon=True).start()


def _key(source: Path | bytes) -> str:
    if isinstance(source, Path):
        # Its last change tells one content from another without reading it.
        stat = source.stat()
        source = os.fsencode(source) + f"\n{stat.st_mtime_ns}\n{stat.st_size}".encode()
    return hashlib.sha256(source).hexdigest()


def _in_time(seconds: int, make, *arguments) -> bytes | None:
    # Stops this process when nothing takes it back.
    signal.alarm(seconds)
    try:
        return make(*arguments)
    finally:
        signal.alarm(0)


def _make(source: Path | bytes, size: int, kept: Path) -> bytes | None:
    if kept.is_file():
        # Somebody else asked for it meanwhile.
        return kept.read_bytes()
    with Image.open(source if isinstance(source, Path) else io.BytesIO(source), formats=FORMATS) as image:
        # One that moves stands still from afar only.
        # A phone may keep two views of a photo in one JPEG: that one does not move.
        moves = image.format != "MPO" and getattr(image, "is_animated", False)
        if max(image.size) <= size or (size > SIZES[0] and moves):
            return None
        if not image.info.get("progressive"):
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
    worker = _worker = _worker or ProcessPoolExecutor(1, get_context("spawn"), _start)
    try:
        kept = folder / f"{_key(source)}-{size}"
        if kept.is_file():
            return kept.read_bytes()
        return await asyncio.get_running_loop().run_in_executor(worker, _in_time, PATIENCE, _make, source, size, kept)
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


def _images(root: Path) -> dict[Path, str]:
    """Every image of the canvases, with what its versions are kept under."""
    found = {}
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        for name in names:
            if Path(name).suffix.lower() in IMAGE_TYPES and not name.startswith("."):
                with contextlib.suppress(OSError):
                    path = Path(folder, name)
                    found[path] = _key(path)
    return found


def _forget(folder: Path, keys: set[str]) -> None:
    """Delete the versions of images that changed or went away. One an earlier canvas shows is made again."""
    if folder.is_dir():
        for kept in folder.iterdir():
            if kept.name.split("-")[0] not in keys:
                kept.unlink(missing_ok=True)


async def prepare(root: Path, folder: Path) -> None:
    """Make the smallest versions before anybody opens the board, wherever an image comes from."""
    ready = {}
    while True:
        try:
            there = await asyncio.to_thread(_images, root)
            if there != ready:
                for path in [path for path, key in there.items() if ready.get(path) != key]:
                    await smaller(folder, path, SIZES[0])
                ready = there
                await asyncio.to_thread(_forget, folder, set(there.values()))
        except Exception as error:  # noqa: BLE001 - the next round may do better, and a request makes its own
            _logger.warning("The small versions of the images are not all ready: %s", error)
        await asyncio.sleep(PAUSE)
