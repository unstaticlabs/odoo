import asyncio
import contextlib
import io
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import chain, repeat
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


def never_ends(*_):
    time.sleep(60)


OPENS_ONE = """
import asyncio, pathlib, time, pictures
asyncio.run(pictures.smaller(pathlib.Path("/nowhere"), b"not a picture", 256))
print(*pictures._worker._processes, flush=True)
time.sleep(60)
"""


def _alive(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    # In a container nobody may clear a process that has ended.
    with contextlib.suppress(OSError):
        return ") Z " not in Path(f"/proc/{process}/stat").read_text()
    return True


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

    async def test_a_photo_with_two_views_does_not_move(self):
        views = [Image.new("RGB", (2000, 1000), color) for color in ("red", "blue")]
        photo = io.BytesIO()
        views[0].save(photo, "MPO", save_all=True, append_images=views[1:])
        with Image.open(io.BytesIO(await self.smaller(photo.getvalue(), 1024))) as image:
            self.assertEqual(image.size, (1024, 512))

    async def test_only_the_kinds_an_editor_accepts_are_opened(self):
        with self.assertLogs(pictures._logger):
            self.assertIsNone(await self.smaller(drawn((2000, 1000), kind="TIFF")))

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
        # All of a progressive photo is in memory before any part of it.
        self.assertIsNone(await self.smaller(drawn((10000, 3000), kind="JPEG", progressive=True)))
        self.assertTrue(await self.smaller(drawn((3000, 1000), kind="JPEG", progressive=True)))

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

    async def test_an_image_that_never_ends_holds_the_others_for_a_while_only(self):
        pictures.stop()
        with patch.object(pictures, "_make", never_ends), patch.object(pictures, "PATIENCE", 1), self.assertLogs(pictures._logger):
            async with asyncio.timeout(20):
                self.assertIsNone(await self.smaller(b"image"))
        self.assertTrue(await self.smaller(drawn((2000, 1000))))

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

    async def test_a_name_from_another_system_stops_nothing(self):
        root = self.folder.parent / "files"
        root.mkdir()
        try:
            Path(root, os.fsdecode(b"caf\xe9.png")).write_bytes(drawn((900, 300)))
        except OSError:
            self.skipTest("This disk only takes names in UTF-8")
        Path(root, "a.png").write_bytes(drawn((900, 400)))
        with patch.object(pictures, "PAUSE", 0.01):
            work = asyncio.create_task(pictures.prepare(root, self.folder))
            self.addCleanup(work.cancel)
            async with asyncio.timeout(10):
                while not self.folder.exists() or len(list(self.folder.glob("*-256"))) < 2:
                    await asyncio.sleep(0.01)

    async def test_a_round_that_fails_is_not_the_last(self):
        root = self.folder.parent / "files"
        root.mkdir()
        Path(root, "a.png").write_bytes(drawn((900, 300)))
        rounds = chain([RuntimeError("away")], repeat(pictures._images(root)))
        with patch.object(pictures, "PAUSE", 0.01), patch.object(pictures, "_images", side_effect=rounds), self.assertLogs(pictures._logger):
            work = asyncio.create_task(pictures.prepare(root, self.folder))
            self.addCleanup(work.cancel)
            async with asyncio.timeout(10):
                while not self.folder.exists():
                    await asyncio.sleep(0.01)

    async def test_the_process_that_opens_images_goes_with_the_service(self):
        service = await asyncio.create_subprocess_exec(sys.executable, "-c", OPENS_ONE, cwd=Path(__file__).parent, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        worker = int(await service.stdout.readline())
        service.kill()
        await service.wait()
        async with asyncio.timeout(10):
            while _alive(worker):
                await asyncio.sleep(0.05)

    async def test_new_images_are_ready_before_a_board_opens(self):
        root = self.folder.parent / "files"
        for height, name in enumerate(("Wall/images/a.png", "Wall/images/b.JPG", ".git/objects/c.png", "Wall/note.md"), 300):
            Path(root, name).parent.mkdir(parents=True, exist_ok=True)
            Path(root, name).write_bytes(drawn((900, height)))
        Path(root, "Wall/images/broken.png").symlink_to(root / "nowhere")
        kept = lambda: sorted(self.folder.glob("*-*")) if self.folder.exists() else []  # noqa: E731
        with patch.object(pictures, "PAUSE", 0.01):
            work = asyncio.create_task(pictures.prepare(root, self.folder))
            try:
                for many, change in ((2, None), (3, "Wall/images/late.png"), (3, "Wall/images/a.png")):
                    before = kept()
                    change and Path(root, change).write_bytes(drawn((900, 500 + many + len(change))))
                    async with asyncio.timeout(10):
                        while len(kept()) != many or kept() == before:
                            await asyncio.sleep(0.01)
                # What an image leaves goes with it.
                await self.smaller(root / "Wall/images/a.png", 512)
                self.assertEqual(len(kept()), 4)
                Path(root, "Wall/images/a.png").unlink()
                async with asyncio.timeout(10):
                    while len(kept()) != 2:
                        await asyncio.sleep(0.01)
                self.assertFalse(work.done())
            finally:
                work.cancel()
