import asyncio
import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import pictures


def drawn(size, mode="RGB", color=(200, 30, 30), kind="PNG", **options) -> bytes:
    result = io.BytesIO()
    Image.new(mode, size, color).save(result, kind, **options)
    return result.getvalue()


def crash(*_):
    os._exit(1)


class SmallerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name, "pictures")
        # In a thread here: a test then sees what is opened, and starts at once.
        self.addCleanup(pictures.stop)
        pictures._worker = ThreadPoolExecutor(1)

    async def smaller(self, content, size=256):
        return await pictures.smaller(self.folder, content, size)

    async def test_the_longest_side_fits_and_the_shape_stays(self):
        with Image.open(io.BytesIO(await self.smaller(drawn((2000, 1000))))) as image:
            self.assertEqual((image.format, image.size), ("WEBP", (256, 128)))

    async def test_a_picture_that_is_small_enough_stays_as_it_is(self):
        content = drawn((256, 40))
        self.assertIsNone(await self.smaller(content))
        self.assertFalse(self.folder.exists())

    async def test_what_is_transparent_stays_transparent(self):
        for content in (drawn((600, 600), "RGBA", (0, 0, 0, 0)), drawn((600, 600), "P", 0, "GIF", transparency=0)):
            with Image.open(io.BytesIO(await self.smaller(content))) as image:
                self.assertEqual(image.convert("RGBA").getpixel((5, 5))[3], 0)

    async def test_a_picture_that_moves_still_does_when_close(self):
        frames = [Image.new("RGB", (1600, 900), color) for color in ("red", "blue")]
        moving = io.BytesIO()
        frames[0].save(moving, "GIF", save_all=True, append_images=frames[1:])
        self.assertIsNone(await self.smaller(moving.getvalue(), 1024))
        with Image.open(io.BytesIO(await self.smaller(moving.getvalue()))) as image:
            self.assertEqual((image.n_frames, image.size), (1, (256, 144)))

    async def test_a_photo_taken_sideways_stands_up(self):
        turned = Image.Exif()
        turned[0x0112] = 6
        with Image.open(io.BytesIO(await self.smaller(drawn((2000, 1000), kind="JPEG", exif=turned)))) as image:
            self.assertEqual(image.size, (128, 256))

    async def test_a_picture_for_print_shows_too(self):
        with Image.open(io.BytesIO(await self.smaller(drawn((600, 600), "CMYK", (0, 0, 0, 0), "JPEG")))) as image:
            self.assertGreater(min(image.convert("RGB").getpixel((5, 5))), 240)

    async def test_an_image_that_would_fill_the_memory_stays_as_it_is(self):
        huge = drawn((10000, 3000), "1", 0)
        self.assertLess(len(huge), 10000)
        self.assertIsNone(await self.smaller(huge))
        with Image.open(io.BytesIO(await self.smaller(drawn((10000, 3000), kind="JPEG")))) as photo:
            self.assertEqual(photo.size, (256, 77))

    async def test_few_colors_are_blended(self):
        lines = Image.new("P", (1024, 1024), 0)
        lines.putpalette([0, 0, 0, 255, 255, 255])
        lines.paste(1, (0, 0, 1024, 1024), Image.effect_noise((1024, 1024), 100).convert("1"))
        content = io.BytesIO()
        lines.save(content, "PNG")
        with Image.open(io.BytesIO(await self.smaller(content.getvalue()))) as image:
            self.assertGreater(len(image.convert("L").getcolors()), 20)

    async def test_what_cannot_be_read_goes_to_the_browser_as_it_is(self):
        with self.assertLogs(pictures._logger):
            self.assertIsNone(await self.smaller(b"not a picture"))
            self.assertIsNone(await self.smaller(self.folder / "gone.png"))

    async def test_a_version_is_kept(self):
        content = drawn((2000, 1000))
        with patch.object(Image, "open", wraps=Image.open) as opened:
            # Five people open the board together: it is made once.
            first, *others = await asyncio.gather(*(self.smaller(content) for _ in range(5)))
            self.assertEqual(opened.call_count, 1)
            opened.reset_mock()
            await self.smaller(content)
            opened.assert_not_called()
            self.assertNotEqual(await self.smaller(content, 1024), first)
        self.assertEqual(set(others), {first})

    async def test_an_image_that_crashes_what_opens_it_stops_nothing_else(self):
        pictures.stop()
        with patch.object(pictures, "_make", crash), self.assertLogs(pictures._logger):
            self.assertEqual(await asyncio.gather(*(self.smaller(bytes([number])) for number in range(3))), [None] * 3)
        content = drawn((2000, 1000))
        for made in await asyncio.gather(*(self.smaller(content, size) for size in pictures.SIZES)):
            self.assertTrue(made)

    async def test_an_image_that_changes_shows_its_new_content(self):
        path = self.folder.parent / "a.png"
        path.write_bytes(drawn((900, 300)))
        before = await self.smaller(path)
        self.assertEqual(await self.smaller(path), before)
        path.write_bytes(drawn((900, 600)))
        with Image.open(io.BytesIO(await self.smaller(path))) as image:
            self.assertEqual(image.size, (256, 171))

    async def test_a_full_disk_takes_no_picture_away(self):
        with patch.object(pictures, "write_atomic", side_effect=OSError("full")):
            made = await self.smaller(drawn((2000, 1000)))
        with Image.open(io.BytesIO(made)) as image:
            self.assertEqual(image.size, (256, 128))

    async def test_new_images_are_ready_before_a_board_opens(self):
        root = self.folder.parent / "files"
        for height, name in enumerate(("Wall/images/a.png", "Wall/images/b.JPG", ".git/objects/c.png", "Wall/note.md"), 300):
            Path(root, name).parent.mkdir(parents=True, exist_ok=True)
            Path(root, name).write_bytes(drawn((900, height)))
        Path(root, "Wall/images/broken.png").symlink_to(root / "nowhere")
        kept = lambda: len(list(self.folder.glob("*-256"))) if self.folder.exists() else 0  # noqa: E731
        with patch.object(pictures, "PAUSE", 0.01):
            work = asyncio.create_task(pictures.prepare(root, self.folder))
            try:
                for many, change in ((2, None), (3, "Wall/images/late.png"), (4, "Wall/images/a.png")):
                    change and Path(root, change).write_bytes(drawn((900, 500 + many)))
                    async with asyncio.timeout(5):
                        while kept() < many:
                            await asyncio.sleep(0.01)
                await asyncio.sleep(0.1)
                self.assertEqual(kept(), 4)
                self.assertFalse(work.done())
            finally:
                work.cancel()
