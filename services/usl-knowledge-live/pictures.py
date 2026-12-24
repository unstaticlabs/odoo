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
from pathlib import Path

from PIL import Image, ImageOps

from rooms import IMAGE_TYPES, write_atomic

_logger = logging.getLogger("usl.knowledge.pictures")
# The longest side of each version; the editor has the same list.
SIZES = (256, 1024)
# More pixels than this take too much memory to open; a photo is opened at a part of its size.
LARGEST = 25_000_000
# How often to look for new images, in seconds.
PAUSE = 20
# Two at a time: a page asks for all of them at once, and people write meanwhile.
_making = asyncio.Semaphore(2)


def _make(content: bytes, size: int, kept: Path) -> bytes:
    if kept.is_file():
        # Somebody else asked for it meanwhile.
        return kept.read_bytes()
    with Image.open(io.BytesIO(content)) as image:
        # One that moves stands still from afar only.
        if max(image.size) <= size or (size > SIZES[0] and getattr(image, "is_animated", False)):
            return content
        image.draft(None, (size * 2, size * 2))
        if image.width * image.height > LARGEST:
            return content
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


async def smaller(folder: Path, content: bytes, size: int) -> bytes:
    """An image with sides of `size` at most, or as it is when it is no larger or cannot be opened."""
    kept = folder / f"{hashlib.sha256(content).hexdigest()}-{size}"
    if kept.is_file():
        return kept.read_bytes()
    try:
        async with _making:
            return await asyncio.to_thread(_make, content, size, kept)
    except Exception as error:  # noqa: BLE001 - a file from anywhere, and Pillow raises many kinds
        _logger.warning("No smaller version of an image: %s", error)
        return content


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
            with contextlib.suppress(OSError):
                await smaller(folder, await asyncio.to_thread(path.read_bytes), SIZES[0])
        ready = there
        await asyncio.sleep(PAUSE)
