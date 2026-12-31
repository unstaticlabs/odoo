import asyncio
import http.client
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pycrdt import Doc, Map, Text, create_update_message

folder = tempfile.TemporaryDirectory()
os.environ |= {
    "USL_KNOWLEDGE_ODOO_URL": "http://odoo.test/",
    "USL_KNOWLEDGE_ROOT": f"{folder.name}/files",
    "USL_KNOWLEDGE_STATE": f"{folder.name}/state",
}

import app  # noqa: E402
import rooms  # noqa: E402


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

    async def test_odoo_is_asked_again_while_a_pass_lasts(self):
        with patch.object(app, "ASK_AGAIN", 0.05), patch.object(app, "_ask_odoo", return_value=self.said) as ask:
            await app.read_pass("token")
            await asyncio.sleep(0.06)
            await asyncio.gather(*(app.read_pass("token") for _ in range(20)))
            self.assertEqual(ask.call_count, 2)
            # Odoo restarts: nobody is sent away.
            for error in (urllib.error.URLError("down"), OSError("no answer"), ValueError("a page of maintenance")):
                ask.side_effect = error
                await asyncio.sleep(0.06)
                self.assertEqual(await app.read_pass("token"), self.said)
            ask.side_effect, ask.return_value = None, None
            await asyncio.sleep(0.06)
            for _ in range(2):
                with self.assertRaises(PermissionError):
                    await app.read_pass("token")

    def test_an_answer_cut_short_is_no_answer(self):
        with patch("urllib.request.urlopen", side_effect=http.client.IncompleteRead(b"")), self.assertRaises(OSError):
            app._ask_odoo("token")

    async def test_who_loses_access_leaves_an_open_page(self):
        sent, told = [], asyncio.Queue()
        told.put_nowait({"type": "websocket.connect"})

        async def send(message):
            sent.append(message)

        scope = {"type": "websocket", "path": "/live", "raw_path": b"/live", "query_string": b"", "headers": [], "subprotocols": [app.PROTOCOL, "x"]}
        with patch.object(app, "ASK_AGAIN", 0.05), patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Lost.canvas"}) as ask:
            page = asyncio.create_task(app.app(scope, told.get, send))
            async with asyncio.timeout(10):
                while ask.call_count < 3:
                    await asyncio.sleep(0.01)
            self.assertEqual((len(app.store.room("Lost.canvas").clients), page.done()), (1, False))
            # An image was refused first, then Odoo restarts.
            app.passes.clear()
            ask.side_effect, asked = urllib.error.URLError("down"), ask.call_count
            async with asyncio.timeout(10):
                while ask.call_count < asked + 2:
                    await asyncio.sleep(0.01)
            self.assertFalse(page.done())
            ask.side_effect, ask.return_value = None, None
            await asyncio.wait_for(page, 10)
        self.assertEqual([message["code"] for message in sent if message["type"] == "websocket.close"], [app.CLOSE_EXPIRED])
        self.assertFalse(app.store.room("Lost.canvas").clients)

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
        notice = {"aud": "change", "exp": self.said["exp"], "model": "project.task", "id": 1, "field": None, "value": None, "at": 0, "paths": ["V.canvas"], "still": []}
        with patch.object(app, "_ask_odoo", return_value=notice):
            status, body = await self.request("POST", "/records/changed", b"token")
        self.assertEqual((status, json.loads(body)), (200, {"moved": {"V.canvas": []}}))

    async def test_an_image_stays_in_its_project(self):
        for project in ("Ours", "Theirs"):
            rooms.write_atomic(app.store.resolve(f"{project}/images/a.png", (".png",)), project.encode())
        nodes = [{"id": p, "type": "file", "file": f"{p}/images/a.png", "x": 0, "y": 0, "width": 9, "height": 9} for p in ("Ours", "Theirs", "Projects/Ours")]
        rooms.write_atomic(app.store.resolve("Ours/V.canvas"), json.dumps({"nodes": nodes, "edges": []}).encode())
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Ours/V.canvas"}):
            self.assertEqual(await self.request("GET", "/image?path=Ours/images/a.png", token="x"), (200, b"Ours"))
            self.assertEqual((await self.request("GET", "/image?path=Theirs/images/a.png", token="x"))[0], 404)
            # As Obsidian names it when the vault keeps the project in another folder.
            self.assertEqual(await self.request("GET", "/image?path=Projects/Ours/images/a.png", token="x"), (200, b"Ours"))

    async def test_a_version_and_its_images_need_the_pass_of_the_canvas(self):
        card = {"id": "p", "type": "file", "file": "Past/images/a.png", "x": 0, "y": 0, "width": 9, "height": 9}
        rooms.write_atomic(app.store.resolve("Past/images/a.png", (".png",)), b"png")
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Past/V.canvas"}):
            async with app.lifespan(app.app):
                for nodes in ([card], []):
                    rooms.write_atomic(app.store.resolve("Past/V.canvas"), json.dumps({"nodes": nodes, "edges": []}).encode())
                    await app.store.prepare()
                    await app.store.commit("")
                status, body = await self.request("GET", "/history", token="x")
                [version] = json.loads(body)["versions"]
                then = await self.request("GET", f"/history?version={version['id']}", token="x")
                self.assertEqual((status, then[0], json.loads(then[1])["nodes"]), (200, 200, [card]))
                self.assertEqual((await self.request("GET", "/image?path=Past/images/a.png", token="x"))[0], 404)
                with patch.object(app.store, "version", wraps=app.store.version) as reads:
                    asked = [self.request("GET", f"/image?path=Past/images/a.png&version={version['id']}", token="x") for _ in range(3)]
                    self.assertEqual(await asyncio.gather(*asked), [(200, b"png")] * 3)
                self.assertEqual(reads.call_count, 1)
                self.assertEqual((await self.request("GET", "/history?version=main", token="x"))[0], 403)
        app.passes.clear()
        with patch.object(app, "_ask_odoo", return_value=None):
            self.assertEqual((await self.request("GET", "/history", token="y"))[0], 403)

    async def test_a_version_shows_its_images_as_they_were(self):
        images = {name: app.store.resolve(f"Then/images/{name}.png", (".png",)) for name in ("changed", "removed", "late")}
        card = {"type": "file", "x": 0, "y": 0, "width": 9, "height": 9}
        nodes = [{**card, "id": name, "file": f"Then/images/{name}.png"} for name in images]
        first, now = b"\x89PNG\r\n\x1a\n\xff\xed\xa0\x80", b"\x89PNG now"
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Then/V.canvas"}):
            async with app.lifespan(app.app):
                for name in ("changed", "removed"):
                    rooms.write_atomic(images[name], first)
                for shown in (nodes, nodes[::-1]):
                    rooms.write_atomic(app.store.resolve("Then/V.canvas"), json.dumps({"nodes": shown, "edges": []}).encode())
                    await app.store.prepare()
                    await app.store.commit("")
                    rooms.write_atomic(images["changed"], now)
                    rooms.write_atomic(images["late"], now)
                images["removed"].unlink()
                [version] = json.loads((await self.request("GET", "/history", token="x"))[1])["versions"]
                then, today = [
                    [await self.request("GET", f"/image?path=Then/images/{name}.png{asked}", token="x") for name in images]
                    for asked in (f"&version={version['id']}", "")
                ]
                # A Git that fails does not pass for a version without the image.
                with patch.object(app.store, "git", side_effect=rooms.GitError(-9, "killed")), self.assertLogs(app._logger):
                    failed = await self.request("GET", f"/image?path=Then/images/changed.png&version={version['id']}", token="x")
        self.assertEqual(failed[0], 503)
        self.assertEqual(then, [(200, first), (200, first), (200, now)])
        self.assertEqual(today, [(200, now), (404, b""), (200, now)])

    async def test_a_note_shows_the_images_of_its_project(self):
        for name in ("Notes/images/sea.png", "Notes/Deep/images/my boat.png", "Notes/.trash/old.png", "Other/images/secret.png"):
            rooms.write_atomic(app.store.root / name, name.encode())
        rooms.write_atomic(app.store.root / "Notes/Deep/Idea.md", b"![[sea.png]]\r\n")
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Notes/Deep/Idea.md"}):
            async with app.lifespan(app.app):
                for wanted, name in {
                    "sea.png": "Notes/images/sea.png",
                    "images/sea.png": "Notes/images/sea.png",
                    "../images/sea.png": "Notes/images/sea.png",
                    "Notes/images/sea.png": "Notes/images/sea.png",
                    "images/my%20boat.png": "Notes/Deep/images/my boat.png",
                }.items():
                    self.assertEqual(await self.request("GET", f"/image?path={wanted}", token="x"), (200, name.encode()), wanted)
                for wanted in ("secret.png", "Other/images/secret.png", "../../Other/images/secret.png", "old.png", ".trash/old.png", "../.trash/old.png", "Idea.md", "", "/"):
                    self.assertEqual((await self.request("GET", f"/image?path={wanted}", token="x"))[0], 404, wanted)
                self.assertEqual((await self.request("POST", "/image?path=Notes/Deep/images/new-1a.png", b"png", "x"))[0], 200)
                await app.store.commit("")
                await app.store.commit("Notes/Deep/Idea.md")
                app.store.room("Notes/Deep/Idea.md").doc.get("text", type=rooms.note_doc.Text).insert(0, "more ")
                [version] = json.loads((await self.request("GET", "/history", token="x"))[1])["versions"]
                then = json.loads((await self.request("GET", f"/history?version={version['id']}", token="x"))[1])
                self.assertEqual(then, {"text": "![[sea.png]]\n"})
                (app.store.root / "Notes/images/sea.png").unlink()
                asked = f"/image?path=../images/sea.png&version={version['id']}"
                self.assertEqual(await self.request("GET", asked, token="x"), (200, b"Notes/images/sea.png"))

    async def test_a_version_of_a_note_that_moved_shows_its_images(self):
        for name in ("Moved/Deep/images/sea.png", "Moved/images/sea.png"):
            rooms.write_atomic(app.store.root / name, name.encode())
        rooms.write_atomic(app.store.root / "Moved/Deep/Idea.md", b"![[images/sea.png]]\n")
        # A pass that is signed after the move.
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Moved/Idea.md", "exp": time.time() + app.PASS + 60}):
            async with app.lifespan(app.app):
                await app.store.commit("")
                rooms.write_atomic(app.store.root / "Moved/Deep/images/sea.png", b"another one")
                await app.store.move("Moved/Deep/Idea.md", "Moved/Idea.md", [])
                *_later, version = json.loads((await self.request("GET", "/history", token="x"))[1])["versions"]
                then = await self.request("GET", f"/image?path=images/sea.png&version={version['id']}", token="x")
                now = await self.request("GET", "/image?path=Deep/images/sea.png", token="x")
        self.assertEqual((then, now), ((200, b"Moved/Deep/images/sea.png"), (200, b"another one")))

    async def test_a_version_shows_an_image_that_is_gone_since(self):
        """Another one has its name elsewhere in the project."""
        for name in ("Gone/Deep/images/sea.png", "Gone/images/sea.png", "Gone/.trash/late.png"):
            rooms.write_atomic(app.store.root / name, name.encode())
        rooms.write_atomic(app.store.root / "Gone/Deep/Idea.md", b"![[images/sea.png]]\n")
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Gone/Deep/Idea.md", "exp": time.time() + app.PASS}):
            async with app.lifespan(app.app):
                await app.store.commit("")
                version = (await app.store.git("rev-parse", "HEAD")).strip()
                (app.store.root / "Gone/Deep/images/sea.png").unlink()
                await app.store.git("add", "-A")
                await app.store.git("commit", "--quiet", "--author", rooms.identity(rooms.SERVICE), "-m", "gone")
                rooms.write_atomic(app.store.root / "Gone/images/late.png", b"late")
                then = [await self.request("GET", f"/image?path={name}.png&version={version}", token="x") for name in ("images/sea", "late", "none")]
                now = await self.request("GET", "/image?path=images/sea.png", token="x")
        self.assertEqual([*then[:2], now], [(200, b"Gone/Deep/images/sea.png"), (200, b"late"), (200, b"Gone/images/sea.png")])
        self.assertEqual(then[2][0], 404)

    async def test_a_page_asks_for_a_smaller_image(self):
        drawn = io.BytesIO()
        Image.new("RGB", (900, 300)).save(drawn, "PNG")
        rooms.write_atomic(app.store.resolve("Wall/images/a.png", (".png",)), drawn.getvalue())
        rooms.write_atomic(app.store.resolve("Wall/images/hidden.png", (".png",)), drawn.getvalue())
        card = {"id": "a", "type": "file", "file": "Wall/images/a.png", "x": 0, "y": 0, "width": 9, "height": 9}
        rooms.write_atomic(app.store.resolve("Wall/V.canvas"), json.dumps({"nodes": [card], "edges": []}).encode())
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Wall/V.canvas"}), patch.object(rooms.canvas_doc, "export", wraps=rooms.canvas_doc.export) as export:
            room = app.store.room("Wall/V.canvas")
            export.reset_mock()
            asked = [await self.request("GET", f"/image?path=Wall/images/a.png{size}", token="x") for size in ("", "&size=256", "&size=1024", "&size=7")]
            self.assertEqual(export.call_count, 1)
            self.assertEqual((await self.request("GET", "/image?path=Wall/images/hidden.png&size=256", token="x"))[0], 404)
            self.assertEqual((await self.request("GET", "/image?path=Wall/images/a.png&size=big", token="x"))[0], 403)
            # A card that comes later shows its image at once.
            room.doc.get("nodes", type=Map)["b"] = Map({"type": "file", "file": "Wall/images/hidden.png"})
            self.assertEqual((await self.request("GET", "/image?path=Wall/images/hidden.png&size=256", token="x"))[0], 200)
            # A copy as PNG waits for an image that is refused, not for one that does not exist.
            room.doc.get("nodes", type=Map)["c"] = Map({"type": "file", "file": "Wall/.media/odd.png"})
            self.assertEqual((await self.request("GET", "/image?path=Wall/.media/odd.png", token="x"))[0], 404)
        self.assertEqual([status for status, _ in asked], [200] * 4)
        self.assertEqual([content == drawn.getvalue() for _, content in asked], [True, False, True, True])
        with Image.open(io.BytesIO(asked[1][1])) as image:
            self.assertEqual(image.size, (256, 85))

    async def test_an_image_keeps_the_name_the_editor_shows(self):
        with patch.object(app, "_ask_odoo", return_value={**self.said, "path": "Ours/W.canvas"}):
            for _ in range(2):
                self.assertEqual((await self.request("POST", "/image?path=Ours/images/b-1a2b3c.png", b"png", "x"))[0], 200)
            self.assertEqual((await self.request("POST", "/image?path=Ours/images/b-1a2b3c.png", b"other", "x"))[0], 409)
            for path in ("Theirs/images/b.png", "Ours/images/../b.png", "Ours/images/b.svg", "Ours/images/.b.png", "b.png"):
                self.assertEqual((await self.request("POST", f"/image?path={path}", b"png", "x"))[0], 403, path)
        self.assertEqual(app.store.resolve("Ours/images/b-1a2b3c.png", (".png",)).read_bytes(), b"png")

    async def live(self, token):
        """Open a page and return the close code, or None when it opened."""
        sent, told = [], asyncio.Queue()
        told.put_nowait({"type": "websocket.connect"})

        async def send(message):
            sent.append(message)
            if message["type"] == "websocket.accept":
                told.put_nowait({"type": "websocket.disconnect", "code": 1000})

        scope = {"type": "websocket", "path": "/live", "raw_path": b"/live", "query_string": b"", "headers": [], "subprotocols": [app.PROTOCOL, token]}
        await app.app(scope, told.get, send)
        return next((message["code"] for message in sent if message["type"] == "websocket.close"), None)

    async def test_a_move(self):
        await app.store.prepare()
        rooms.write_atomic(app.store.root / "Moves/Idea.md", b"one\n")
        rooms.write_atomic(app.store.root / "Moves/Other.md", b"[[Idea]]\n")
        now = time.time()
        edits = [{"path": "Moves/Other.md", "old": "[[Idea]]", "new": "[[Thought]]"}, {"path": "Moves/Other.md", "old": "none", "new": ""}]
        said = {
            "move": {"aud": "move", "exp": now + 60, "from": "Moves/Idea.md", "to": "Moves/Thought.md", "edits": edits},
            "unknown": {"aud": "move", "exp": now + 60, "from": "Moves/None.md", "to": "Moves/New.md", "edits": []},
            "exists": {"aud": "move", "exp": now + 60, "from": "Moves/Other.md", "to": "Moves/thought.md", "edits": []},
            "outside": {"aud": "move", "exp": now + 60, "from": "Moves/Other.md", "to": "../Other.md", "edits": []},
            "old": {**self.said, "path": "Moves/Idea.md", "exp": now + app.PASS},
            "new": {**self.said, "path": "Moves/Thought.md", "exp": now + 2 + app.PASS},
        }
        with patch.object(app, "_ask_odoo", side_effect=said.get):
            self.assertIsNone(await self.live("old"))
            self.assertEqual((await self.request("POST", "/move", b"old"))[0], 403)
            for _ in range(2):
                status, body = await self.request("POST", "/move", b"move")
                self.assertEqual((status, json.loads(body)), (200, {"moved": True}))
            for token, status, error in (("unknown", 409, b"unknown"), ("exists", 409, b"exists"), ("outside", 403, b"")):
                said_status, body = await self.request("POST", "/move", token.encode())
                self.assertEqual(said_status, status)
                self.assertIn(error, body)
            # The old pass opens nothing, and makes no file.
            self.assertEqual(await self.live("old"), 4403)
            self.assertEqual((await self.request("GET", "/history", token="old"))[0], 403)
            self.assertIsNone(await self.live("new"))
        self.assertEqual(sorted(file.name for file in (app.store.root / "Moves").iterdir()), ["Other.md", "Thought.md"])
        self.assertEqual((app.store.root / "Moves/Other.md").read_text(), "[[Thought]]\n")

    async def test_odoo_gives_the_key_of_the_reports(self):
        for key in ("key", None):
            app.passes.clear()
            claims = {"aud": "repositories", "exp": time.time() + 60, "repositories": [], **({"key": key} if key else {})}
            with patch.object(app, "_ask_odoo", return_value=claims):
                self.assertEqual(await self.request("POST", "/repositories", b"token"), (200, b"{}"))
            self.assertEqual(app.reports.key, "key")
        self.assertEqual(json.loads((app.store.state_root / "reports.json").read_text())["key"], "key")

    def disk(self):
        """Every file of the canvases and of their state, journals included."""
        top = Path(folder.name)
        return {str(file): file.read_bytes() for file in sorted(top.rglob("*")) if file.is_file() and ".git" not in file.parts}

    async def open_page(self, token):
        """A page that stays open on a canvas: what it sends goes into `told`."""
        sent, told = [], asyncio.Queue()
        told.put_nowait({"type": "websocket.connect"})

        async def send(message):
            sent.append(message)

        scope = {"type": "websocket", "path": "/live", "raw_path": b"/live", "query_string": b"", "headers": [], "subprotocols": [app.PROTOCOL, token]}
        page = asyncio.create_task(app.app(scope, told.get, send))
        async with asyncio.timeout(10):
            while not any(message["type"] == "websocket.accept" for message in sent):
                await asyncio.sleep(0.01)
        return told, page

    async def test_odoo_reads_a_canvas_as_people_see_it_now(self):
        zone = {"id": "z", "type": "group", "x": 0, "y": 0, "width": 900, "height": 600, "label": "Ideas", "color": "4", "x-odoo-zone": {"model": "project.task", "field": "stage_id", "value": 3}}
        card = {"id": "a", "type": "text", "text": "Saved", "x": 20, "y": 40, "width": 250, "height": 60, "x-usl-look": "big"}
        task = {"id": "t", "type": "text", "text": "[Plan the week](https://odoo.test/odoo/project.task/7)", "x": 300, "y": 40, "width": 250, "height": 60, "x-odoo": {"model": "project.task", "id": 7}}
        rooms.write_atomic(app.store.resolve("Read/V.canvas"), json.dumps({"nodes": [zone, card, task], "edges": [{"id": "e", "fromNode": "a", "toNode": "t", "fromSide": "right", "label": "why"}]}).encode())
        said = {
            "reading": {"aud": "read", "path": "Read/V.canvas", "exp": time.time() + 60},
            "person": {**self.said, "path": "Read/V.canvas"},
        }
        with patch.object(app, "_ask_odoo", side_effect=said.get):
            # Nobody has it open: the file says it, and no document is opened for it.
            before = self.disk()
            status, body = await self.request("POST", "/read", b"reading")
            self.assertEqual((status, self.disk()), (200, before))
            self.assertNotIn("Read/V.canvas", app.store.rooms)
            self.assertEqual(json.loads(body), {
                "nodes": [
                    {key: value for key, value in zone.items() if key != "color"},
                    {key: value for key, value in card.items() if key != "x-usl-look"},
                    task,
                ],
                "edges": [{"id": "e", "fromNode": "a", "toNode": "t", "label": "why"}],
                "problem": None,
            })
            # A person adds a card, and nothing saves it yet.
            told, page = await self.open_page("person")
            room = app.store.rooms["Read/V.canvas"]
            page_doc = Doc()
            page_doc.apply_update(room.doc.get_update())
            known = page_doc.get_state()
            page_doc.get("nodes", type=Map)["b"] = Map({"type": "text", "text": Text("Not saved yet"), "pos": [20, 140], "size": [250, 60], "ord": 3})
            told.put_nowait({"type": "websocket.receive", "bytes": create_update_message(page_doc.get_update(known))})
            async with asyncio.timeout(10):
                while "b" not in room.doc.get("nodes", type=Map):
                    await asyncio.sleep(0.01)
            before, state = self.disk(), room.doc.get_update()
            status, body = await self.request("POST", "/read", b"reading")
            self.assertEqual((status, self.disk(), room.doc.get_update()), (200, before, state))
            self.assertNotIn("Not saved yet", (app.store.root / "Read/V.canvas").read_text())
            self.assertIn({"id": "b", "type": "text", "text": "Not saved yet", "x": 20, "y": 140, "width": 250, "height": 60}, json.loads(body)["nodes"])
            told.put_nowait({"type": "websocket.disconnect", "code": 1000})
            await asyncio.wait_for(page, 10)

    async def test_the_reading_pass_reads_one_canvas_and_opens_nothing(self):
        rooms.write_atomic(app.store.resolve("Only/V.canvas"), b'{"nodes":[],"edges":[]}')
        rooms.write_atomic(app.store.root / "Only/Idea.md", b"An idea\n")
        rooms.write_atomic(app.store.resolve("Only/images/a.png", (".png",)), b"png")
        now = time.time()
        said = {
            "reading": {"aud": "read", "path": "Only/V.canvas", "exp": now + 60},
            "old": {"aud": "read", "path": "Only/V.canvas", "exp": now - 1},
            "person": {**self.said, "path": "Only/V.canvas"},
            "notice": {"aud": "change", "path": "Only/V.canvas", "exp": now + 60},
            "note": {"aud": "read", "path": "Only/Idea.md", "exp": now + 60},
            "outside": {"aud": "read", "path": "../V.canvas", "exp": now + 60},
            "nowhere": {"aud": "read", "exp": now + 60},
        }
        with patch.object(app, "_ask_odoo", side_effect=said.get):
            self.assertEqual(await self.request("POST", "/read", b"reading"), (200, b'{"nodes":[],"edges":[],"problem":null}'))
            for token in ("old", "person", "notice", "note", "outside", "nowhere", "unknown", ""):
                self.assertEqual((await self.request("POST", "/read", token.encode()))[0], 403, token)
            # Each other route refuses it: it opens no page, no image, no version, and changes nothing.
            self.assertEqual(await self.live("reading"), 4403)
            for method, path, body in (
                ("GET", "/history", b""),
                ("GET", "/image?path=Only/images/a.png", b""),
                ("POST", "/image?path=Only/images/b-1a.png", b"png"),
                ("POST", "/records/changed", b"reading"),
                ("POST", "/repositories", b"reading"),
                ("POST", "/move", b"reading"),
            ):
                self.assertEqual((await self.request(method, path, body, token="reading"))[0], 403, path)
        self.assertFalse(app.store.resolve("Only/images/b-1a.png", (".png",)).exists())

    async def test_a_canvas_that_cannot_be_read_now(self):
        rooms.write_atomic(app.store.resolve("Odd/V.canvas"), b'{"nodes": "none"}')
        with patch.object(app, "_ask_odoo", return_value={"aud": "read", "path": "Odd/V.canvas", "exp": time.time() + 60}):
            # As a page that opens it: no card, and the notice that the file cannot be read.
            status, body = await self.request("POST", "/read", b"reading")
            self.assertEqual((status, json.loads(body)), (200, {"nodes": [], "edges": [], "problem": "unreadable"}))
            # Git gave it another name, which Odoo does not know yet.
            moved = {"from": "Odd/V.canvas", "to": "Odd/W.canvas", "at": time.time(), "edits": None, "uncommitted": {}, "untold": True}
            app.store.moves.append(moved)
            try:
                self.assertEqual(await self.request("POST", "/read", b"reading"), (409, b'{"error":"moved"}'))
            finally:
                app.store.moves.remove(moved)

    async def test_a_pass_signed_before_a_move_reads_nothing_after_it(self):
        rooms.write_atomic(app.store.resolve("Late/V.canvas"), b'{"nodes":[],"edges":[]}')
        now = time.time()
        # Odoo learned of the move 20 seconds ago, and signed this pass 10 seconds before it arrives.
        moved = {"from": "Late/V.canvas", "to": "Late/W.canvas", "at": now - 30, "told": now - 20, "edits": None, "uncommitted": {}, "untold": False}
        app.store.moves.append(moved)
        try:
            with patch.object(app, "_ask_odoo", return_value={"aud": "read", "path": "Late/V.canvas", "exp": now + 50}):
                self.assertEqual(await self.request("POST", "/read", b"reading"), (409, b'{"error":"moved"}'))
            with patch.object(app, "_ask_odoo", return_value={"aud": "read", "path": "Late/V.canvas", "exp": now + 59}):
                app.passes.clear()
                self.assertEqual((await self.request("POST", "/read", b"reading"))[0], 200)
        finally:
            app.store.moves.remove(moved)

    async def test_a_reading_while_a_page_opens_the_canvas(self):
        path = "Race/V.canvas"
        rooms.write_atomic(app.store.resolve(path), json.dumps({"nodes": [{"id": "a", "type": "text", "text": "plan", "x": 0, "y": 0, "width": 250, "height": 60}], "edges": []}).encode())
        room = app.store.room(path)
        person = rooms.Client(None, {"name": "Anna", "login": "anna"}, can_write=True)
        room.join(person)
        page = Doc()
        page.apply_update(room.doc.get_update())
        known = page.get_state()
        page.get("nodes", type=Map)["a"]["text"].insert(0, "one ")
        room.receive(person, create_update_message(page.get_update(known)))
        room.leave(person)
        # The service stops before it saves: the change is in the journal only.
        del app.store.rooms[path]
        last_state = app.store._last_state

        def visit(path):
            # A page opens it between the reading of the file and that of the state.
            app.store.room(path)
            return last_state(path)

        try:
            with patch.object(app, "_ask_odoo", return_value={"aud": "read", "path": path, "exp": time.time() + 60}), patch.object(app.store, "_last_state", side_effect=visit):
                status, body = await self.request("POST", "/read", b"reading")
            self.assertEqual((status, [node["text"] for node in json.loads(body)["nodes"]]), (200, ["one plan"]))
        finally:
            app.store.rooms.pop(path, None)

    async def test_a_canvas_that_moves_while_it_is_read(self):
        await app.store.prepare()
        source, target = "Moving/V.canvas", "Moving/W.canvas"
        rooms.write_atomic(app.store.resolve(source), json.dumps({"nodes": [{"id": "a", "type": "text", "text": "plan", "x": 0, "y": 0, "width": 250, "height": 60}], "edges": []}).encode())
        app.store.room(source).save()
        del app.store.rooms[source]
        last_state, loop, moved = app.store._last_state, asyncio.get_running_loop(), []

        def move(path):
            # Odoo moves it between the reading of the file and that of the state.
            if not moved:
                moved.append(path)
                asyncio.run_coroutine_threadsafe(app.store.move(source, target, []), loop).result(20)
            return last_state(path)

        with patch.object(app, "_ask_odoo", return_value={"aud": "read", "path": source, "exp": time.time() + 60}), patch.object(app.store, "_last_state", side_effect=move):
            # Its old place holds nothing any more: an answer would say that the canvas has no card.
            self.assertEqual(await self.request("POST", "/read", b"reading"), (409, b'{"error":"moved"}'))
        self.assertEqual(moved, [source])
        app.passes.clear()
        with patch.object(app, "_ask_odoo", return_value={"aud": "read", "path": target, "exp": time.time() + 60}):
            status, body = await self.request("POST", "/read", b"reading")
        self.assertEqual((status, [node["text"] for node in json.loads(body)["nodes"]]), (200, ["plan"]))

    async def test_when_odoo_does_not_answer(self):
        with patch.object(app, "_ask_odoo", side_effect=urllib.error.URLError("down")):
            self.assertEqual((await self.request("GET", "/image?path=a.png", token="x"))[0], 503)
            self.assertEqual((await self.request("POST", "/records/changed", b"x"))[0], 403)
