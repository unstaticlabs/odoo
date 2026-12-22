import asyncio
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

folder = tempfile.TemporaryDirectory()
os.environ |= {
    "USL_KNOWLEDGE_ODOO_URL": "http://odoo.test/",
    "USL_KNOWLEDGE_ROOT": f"{folder.name}/files",
    "USL_KNOWLEDGE_STATE": f"{folder.name}/state",
}

import app  # noqa: E402


class PassTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        app.passes.clear()
        self.said = {"aud": "canvas", "path": "V.canvas", "name": "Anna", "login": "anna", "write": True, "exp": time.time() + 60}

    async def test_odoo_is_asked_once_per_pass(self):
        with patch.object(app, "_ask_odoo", return_value=self.said) as ask:
            for _ in range(3):
                self.assertEqual(await app.read_pass("token"), self.said)
        ask.assert_called_once_with("token")

    async def test_refused(self):
        for said, audience in ((None, "canvas"), (self.said, "change"), ({**self.said, "exp": time.time() - 1}, "canvas")):
            app.passes.clear()
            with patch.object(app, "_ask_odoo", return_value=said), self.assertRaises(PermissionError):
                await app.read_pass("token", audience)
        with patch.object(app, "_ask_odoo") as ask, self.assertRaises(PermissionError):
            await app.read_pass("")
        ask.assert_not_called()

    async def test_a_confirmed_pass_still_expires(self):
        with patch.object(app, "_ask_odoo", return_value={**self.said, "exp": time.time() + 0.05}):
            await app.read_pass("token")
            await asyncio.sleep(0.1)
        with patch.object(app, "_ask_odoo", return_value=None), self.assertRaises(PermissionError):
            await app.read_pass("token")

    async def test_a_new_server_starts_with_an_empty_git_folder(self):
        async with app.lifespan(app.app):
            self.assertTrue(Path(folder.name, "files/.git").is_dir())

    async def request(self, method, path, body=b"", token=""):
        sent = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        route, _, query = path.partition("?")
        scope = {
            "type": "http", "method": method, "path": route, "raw_path": route.encode(), "query_string": query.encode(),
            "headers": [(b"authorization", f"Bearer {token}".encode())], "http_version": "1.1", "scheme": "http", "server": ("live", 80),
        }
        await app.app(scope, receive, send)
        return sent[0]["status"], sent[-1].get("body", b"")

    async def test_a_change_needs_a_notice_and_not_a_canvas_pass(self):
        with patch.object(app, "_ask_odoo", return_value=self.said):
            self.assertEqual((await self.request("POST", "/records/changed", b"token"))[0], 403)
        app.passes.clear()
        notice = {"aud": "change", "exp": self.said["exp"], "model": "project.task", "id": 1, "field": None, "value": None, "paths": ["V.canvas"], "origin": None}
        with patch.object(app, "_ask_odoo", return_value=notice):
            status, body = await self.request("POST", "/records/changed", b"token")
        self.assertEqual((status, json.loads(body)), (200, {"moved": {"V.canvas": []}}))

    async def test_when_odoo_does_not_answer(self):
        with patch.object(app, "_ask_odoo", side_effect=urllib.error.URLError("down")):
            self.assertEqual((await self.request("GET", "/image?path=a.png", token="x"))[0], 503)
            self.assertEqual((await self.request("POST", "/records/changed", b"x"))[0], 403)
