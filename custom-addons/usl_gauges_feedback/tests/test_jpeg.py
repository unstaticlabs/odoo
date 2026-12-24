"""P5: one strict JPEG goes in, a clean copy that Odoo wrote comes out."""
import io
from unittest.mock import patch

from PIL import Image, JpegImagePlugin

from odoo.tests import BaseCase, tagged

from .common import picture
from odoo.addons.usl_gauges_feedback.services import jpeg

GPS_MARK = b"SYNTHETIC-PLACE"


def with_gps(size=(320, 200)):
    exif = Image.Exif()
    exif[0x010F] = GPS_MARK.decode()
    exif.get_ifd(0x8825)[29] = "2026:12:24"
    return picture(size, exif=exif, comment=GPS_MARK)


def resized_header(data, width, height):
    """The same file, with other dimensions announced in its frame header."""
    at = data.index(b"\xff\xc0") + 5
    return data[:at] + height.to_bytes(2, "big") + width.to_bytes(2, "big") + data[at + 4:]


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestJpeg(BaseCase):
    def assert_refused(self, data):
        with self.assertRaises(jpeg.InvalidImage):
            jpeg.rewrite(data)

    def test_other_formats_are_refused_whatever_their_name(self):
        for name, data in {
            "png": picture(image_format="PNG"),
            "gif": picture(image_format="GIF"),
            "webp": b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f" + bytes(12),
            "tiff": picture(image_format="TIFF"),
            "svg": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            "html": b"<!doctype html><script>alert(1)</script>",
            "jpeg magic then html": b"\xff\xd8\xff<!doctype html><script>alert(1)</script>",
            "empty": b"",
        }.items():
            with self.subTest(name), patch.object(JpegImagePlugin, "JpegImageFile") as reader:
                self.assert_refused(data)
                reader.assert_not_called()

    def test_a_second_file_behind_the_image_is_refused(self):
        for tail in (b"PK\x03\x04archive", b"<script>", b"\x00", picture()):
            self.assert_refused(picture() + tail)

    def test_a_cut_image_is_refused(self):
        data = picture((600, 600), quality=95)
        for length in (3, 20, len(data) // 2, len(data) - 2, len(data) - 1):
            with self.subTest(length):
                self.assert_refused(data[:length])

    def test_giant_dimensions_are_refused_before_the_reader_opens_them(self):
        for width, height in ((2001, 10), (10, 2001), (65535, 65535), (0, 10), (10, 0)):
            with self.subTest(f"{width}x{height}"), patch.object(JpegImagePlugin, "JpegImageFile") as reader:
                self.assert_refused(resized_header(picture(), width, height))
                reader.assert_not_called()
        self.assertTrue(jpeg.rewrite(picture((2000, 40))))

    def test_too_many_bytes_are_refused(self):
        self.assert_refused(b"\xff\xd8" + b"\xff" * jpeg.MAX_BYTES)

    def test_a_scan_bomb_is_refused(self):
        data = picture(progressive=True)
        self.assertTrue(jpeg.rewrite(data))
        last_scan = data.rindex(b"\xff\xda")
        self.assert_refused(data[:-2] + data[last_scan:-2] * 200 + b"\xff\xd9")

    def test_four_colour_images_are_refused(self):
        stream = io.BytesIO()
        Image.new("CMYK", (20, 20)).save(stream, "JPEG")
        self.assert_refused(stream.getvalue())

    def test_the_kept_image_is_rewritten_without_place_or_device(self):
        data = with_gps()
        self.assertIn(GPS_MARK, data)
        kept = jpeg.rewrite(data)
        self.assertNotEqual(kept, data)
        self.assertNotIn(GPS_MARK, kept)
        self.assertNotIn(b"Exif", kept)
        image = Image.open(io.BytesIO(kept))
        self.assertEqual((image.format, image.size), ("JPEG", (320, 200)))
        self.assertFalse(image.getexif())
        self.assertGreater(image.getpixel((160, 100))[0], 150)

    def test_metadata_never_reaches_the_reader(self):
        real = JpegImagePlugin.JpegImageFile
        seen = []

        def reader(stream):
            seen.append(stream.getvalue())
            return real(stream)

        with patch.object(JpegImagePlugin, "JpegImageFile", reader):
            jpeg.rewrite(with_gps())
        self.assertNotIn(GPS_MARK, seen[0])
        self.assertNotIn(b"Exif", seen[0])

    def test_grey_images_are_kept(self):
        stream = io.BytesIO()
        Image.new("L", (30, 20), 90).save(stream, "JPEG")
        self.assertEqual(Image.open(io.BytesIO(jpeg.rewrite(stream.getvalue()))).size, (30, 20))
