"""Browsers receive the USL frontend, whatever compression they accept."""

import gzip

import brotli
from django.test import SimpleTestCase

FRONTEND = "/static/frontend/fr-FR/main.js"
# The overlay's My profile section, compiled into the frontend bundle.
OVERLAY_COMPONENT = b"pngx-personal-ai-settings"
# Compiled only when My profile also saves the Gemini section, in French.
OVERLAY_PROFILE_WARNING = "modifications sous « Gemini personnel »".encode()
DECODERS = {"": lambda body: body, "gzip": gzip.decompress, "br": brotli.decompress}


class TestServedFrontend(SimpleTestCase):
    def test_every_accepted_encoding_serves_the_usl_frontend(self):
        for encoding, decode in DECODERS.items():
            with self.subTest(encoding=encoding or "identity"):
                response = self.client.get(FRONTEND, HTTP_ACCEPT_ENCODING=encoding)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get("Content-Encoding", ""), encoding)
                body = b"".join(response.streaming_content)
                served = decode(body)
                for expected in (OVERLAY_COMPONENT, OVERLAY_PROFILE_WARNING):
                    self.assertTrue(
                        expected in served,
                        f"{encoding or 'identity'} response is not the USL frontend",
                    )
