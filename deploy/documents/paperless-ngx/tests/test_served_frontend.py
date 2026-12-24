"""Browsers receive the USL frontend, whatever compression they accept."""

import gzip

import brotli
from django.test import SimpleTestCase

FRONTEND = "/static/frontend/fr-FR/main.js"
# The overlay's My profile section, compiled into the frontend bundle.
OVERLAY_COMPONENT = b"pngx-personal-ai-settings"
DECODERS = {"": lambda body: body, "gzip": gzip.decompress, "br": brotli.decompress}


class TestServedFrontend(SimpleTestCase):
    def test_every_accepted_encoding_serves_the_usl_frontend(self):
        for encoding, decode in DECODERS.items():
            with self.subTest(encoding=encoding or "identity"):
                response = self.client.get(FRONTEND, HTTP_ACCEPT_ENCODING=encoding)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get("Content-Encoding", ""), encoding)
                body = b"".join(response.streaming_content)
                self.assertTrue(
                    OVERLAY_COMPONENT in decode(body),
                    f"{encoding or 'identity'} response is not the USL frontend",
                )
