"""Turn an untrusted JPEG into a clean copy.

The file structure is checked in Python first. The image library then sees only
the segments that a plain JPEG needs, and only with accepted dimensions.
"""
import io
import re

from PIL import Image, JpegImagePlugin

MAX_BYTES = 1024 * 1024
MAX_SIDE = 2000

_MAX_SCANS = 20
_FRAMES = {0xC0, 0xC1, 0xC2}  # baseline, extended and progressive, Huffman coded
_TABLES = {0xC4, 0xDB, 0xDD}
_SCAN = 0xDA
_END = 0xD9
_DROPPED = {*range(0xE0, 0xF0), 0xFE}  # application data (Exif, place, colour profile) and comments
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7]")


class InvalidImage(Exception):
    """The bytes are not one plain JPEG within the limits."""


def rewrite(data):
    """Return a new JPEG with the pixels of ``data`` and nothing else."""
    plain, size = _plain_jpeg(data)
    try:
        # Not Image.open: only the JPEG reader may ever see these bytes.
        with JpegImagePlugin.JpegImageFile(io.BytesIO(plain)) as source:
            if source.size != size or source.mode not in ("L", "RGB"):
                raise InvalidImage
            source.load()
            copy = Image.new(source.mode, size)
            copy.paste(source)
    except InvalidImage:
        raise
    except Exception as error:  # noqa: BLE001 - a reader that fails on untrusted bytes means "refused"
        raise InvalidImage from error
    output = io.BytesIO()
    copy.save(output, "JPEG", quality=88)
    return output.getvalue()


def _plain_jpeg(data):
    if len(data) > MAX_BYTES or data[:2] != b"\xff\xd8":
        raise InvalidImage
    kept, size, scans, position = [b"\xff\xd8"], None, 0, 2
    while True:
        marker, position = _marker(data, position)
        if marker == _END:
            # Nothing may follow the image, and it must hold one.
            if position != len(data) or not size or not scans:
                raise InvalidImage
            kept.append(b"\xff\xd9")
            return b"".join(kept), size
        length = int.from_bytes(data[position:position + 2], "big")
        end = position + length
        if length < 2 or end > len(data):
            raise InvalidImage
        if marker in _FRAMES:
            if size:
                raise InvalidImage
            size = _frame_size(data[position + 2:end])
        elif marker == _SCAN:
            scans += 1
            following = _NEXT_MARKER.search(data, end)
            if not size or scans > _MAX_SCANS or not following:
                raise InvalidImage
            end = following.start()
        elif marker not in _TABLES and marker not in _DROPPED:
            raise InvalidImage
        if marker not in _DROPPED:
            kept += (bytes((0xFF, marker)), data[position:end])
        position = end


def _marker(data, position):
    if data[position:position + 1] != b"\xff":
        raise InvalidImage
    while data[position:position + 1] == b"\xff":  # a marker may have fill bytes in front
        position += 1
    if position >= len(data):
        raise InvalidImage
    return data[position], position + 1


def _frame_size(frame):
    if len(frame) < 6:
        raise InvalidImage
    height, width = int.from_bytes(frame[1:3], "big"), int.from_bytes(frame[3:5], "big")
    components = frame[5]
    if (
        frame[0] != 8 or components not in (1, 3) or len(frame) != 6 + 3 * components
        or not 0 < width <= MAX_SIDE or not 0 < height <= MAX_SIDE
    ):
        raise InvalidImage
    return width, height
