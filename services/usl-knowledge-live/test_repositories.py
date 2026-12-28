import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from pycrdt import create_update_message

import canvas_doc as c
import rooms
from repositories import Repositories, problem_of, said_by
from test_rooms import ANNA, Page


def note(identifier, text, x=0, **more):
    return {"id": identifier, "type": "text", "text": text, "x": x, "y": 0, "width": 200, "height": 100, **more}


def picture(name, folder="Studio"):
    return {"id": name, "type": "file", "file": f"{folder}/images/{name}.png", "x": 0, "y": 0, "width": 9, "height": 9}


def canvas(*nodes):
    return c.serialize({"nodes": list(nodes), "edges": []})


class RepositoriesTest(unittest.IsolatedAsyncioTestCase):
    """`team` is the Git server, `laptop` somebody's Obsidian, `root` this service."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        # As in the image: only the committer is named.
        committer = {"GIT_COMMITTER_NAME": "Service", "GIT_COMMITTER_EMAIL": "service@example.com"}
        (home / ".gitconfig").write_text("[user]\nuseConfigOnly = true\n[init]\ndefaultBranch = main\n")
        change = patch.dict(os.environ, {"HOME": folder.name, "GIT_ALLOW_PROTOCOL": "file", **committer})
        change.start()
        self.addCleanup(change.stop)
        self.team, self.laptop, self.root, self.state = home / "team.git", home / "laptop", home / "vault", home / "state"
        subprocess.run(["git", "init", "-q", "--bare", self.team], check=True)
        subprocess.run(["git", "clone", "-q", self.team, self.laptop], check=True, stderr=subprocess.DEVNULL)

    async def asyncSetUp(self):
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        self.links = Repositories(self.store)

    def git(self, *arguments, at=None):
        bob = {f"GIT_{role}_{part}": said for role in ("AUTHOR", "COMMITTER") for part, said in (("NAME", "Bob"), ("EMAIL", "bob@example.com"))}
        command = ["git", "-C", at or self.laptop, *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True, env=os.environ | bob).stdout

    def push(self, files, message="from the laptop"):
        for name, content in files.items():
            target = self.laptop / name
            if content is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content if isinstance(content, bytes) else content.encode())
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        self.git("push", "-q", "origin", "HEAD:main")

    def pull(self):
        self.git("pull", "-q", "--no-rebase", "origin", "main")

    async def link(self, folder="Studio", url=None, branch="main", deleted=(), **more):
        link = {"folder": folder, "url": str(url or self.team), "branch": branch, "deleted": list(deleted), **more}
        return (await self.links.follow([link]))[folder]

    def in_git(self, name=None, team=None):
        said = ("show", f"main:{name}") if name else ("ls-tree", "-r", "--name-only", "main")
        found = self.git(*said, at=team or self.team)
        return found if name else found.split()

    def other_team(self, files):
        """Another repository, with one commit when it has files."""
        team, laptop = self.team, self.laptop
        self.team, self.laptop = team.with_name("other.git"), laptop.with_name("other-laptop")
        subprocess.run(["git", "init", "-q", "--bare", self.team], check=True)
        subprocess.run(["git", "clone", "-q", self.team, self.laptop], check=True, stderr=subprocess.DEVNULL)
        if files:
            self.push(files)
        other, self.team, self.laptop = self.team, team, laptop
        return other

    def failing(self, *commands):
        """The first of these Git commands fails once, as on a full disk."""
        run, left = self.store.git, list(commands)

        async def git(*arguments, **options):
            if left and arguments[0] == left[0]:
                left.clear()
                raise RuntimeError("error: No space left on device")
            return await run(*arguments, **options)

        return patch.object(self.store, "git", git)

    def write(self, room, change):
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        doc = rooms.Doc()
        doc.apply_update(room.doc.get_update())
        before = doc.get_state()
        change(c.roots(doc)[0])
        room.receive(client, create_update_message(doc.get_update(before)))

    def texts(self, file):
        return {node["id"]: node["text"] for node in json.loads(file.read_text("utf-8"))["nodes"]}

    def texts_of(self, file):
        return [node["text"] for node in json.loads(file.read_text("utf-8"))["nodes"] if "text" in node]

    async def test_a_new_repository_receives_what_the_project_already_has(self):
        self.store.room("Studio/Vision.canvas")
        (self.root / "Studio").mkdir()
        (self.root / "Studio/Vision.canvas").write_text(canvas(note("a", "A")))
        self.store.to_commit(self.store.room("Studio/Vision.canvas"))
        await self.store.commit("Studio/Vision.canvas")
        (self.root / "Other.canvas").write_text(canvas())
        report = await self.link()
        self.assertIsNone(report["problem"], report)
        self.assertRegex(report["key"], "^ssh-ed25519 ")
        self.assertEqual(report["canvases"], ["Studio/Vision.canvas"])
        self.pull()
        self.assertEqual(self.texts(self.laptop / "Vision.canvas"), {"a": "A"})
        # The shared folder no longer follows it, and keeps its past.
        self.assertEqual(self.git("ls-files", at=self.root), "")
        self.assertIn("update Studio/Vision.canvas", self.git("log", "--format=%s", at=self.root))
        await self.store.prepare()
        await self.store.commit("")
        self.assertEqual(self.git("ls-files", at=self.root), "Other.canvas\n")

    async def test_a_page_knows_when_git_has_what_it_says(self):
        room = self.store.room("Studio/Week.md")
        page = Page(room)

        def told():
            room.tell_git()
            page.read()
            return [said["has"] for said in page.said if said["type"] == "git"][-1]

        async def commit():
            room.save()
            await self.store.commit(room.path)

        page.type("Monday. ")
        await commit()
        self.assertIsNone(told())
        await self.link()
        self.assertTrue(told())
        page.type("Tuesday. ")
        self.assertFalse(told())
        await commit()
        self.assertFalse(told())
        remote = self.links.remote

        async def written_meanwhile(folder, *arguments):
            if arguments[0] == "push" and "Wednesday" not in room.file.read_text():
                page.type("Wednesday. ")
                await commit()
            return await remote(folder, *arguments)

        with patch.object(self.links, "remote", written_meanwhile):
            await self.links.sync("Studio")
        self.assertIn("Tuesday", self.in_git("Week.md"))
        self.assertNotIn("Wednesday", self.in_git("Week.md"))
        self.assertFalse(told())
        await self.links.sync("Studio")
        self.assertIn("Wednesday", self.in_git("Week.md"))
        self.assertTrue(told())
        # Somebody who comes later knows it too.
        self.assertTrue([said["has"] for said in Page(room).said if said["type"] == "git"][-1])
        # A server that never answered has nothing, whatever the one before it had.
        self.assertEqual((await self.link(url=self.team.with_name("missing.git")))["problem"], "address")
        self.assertFalse(told())
        await self.links.follow([])
        self.assertIsNone(told())
        await self.link(url=self.team.with_name("missing.git"))
        self.assertFalse(told())

    async def test_a_board_changed_before_a_note_moves_waits_for_git(self):
        (self.root / "Studio").mkdir(exist_ok=True)
        (self.root / "Studio/Board.canvas").write_text(canvas(note("a", "A"), {**picture("card"), "file": "Studio/Idea.md"}))
        (self.root / "Studio/Idea.md").write_text("An idea\n")
        board, page = self.store.room("Studio/Board.canvas"), None
        await self.link()
        page = Page(board)
        running = asyncio.create_task(self.store.run())
        self.addAsyncCleanup(asyncio.wait, [running])
        self.addCleanup(running.cancel)

        async def told(has):
            for _ in range(100):
                page.read()
                if [said["has"] for said in page.said if said["type"] == "git"][-1] is has:
                    return
                await asyncio.sleep(0.05)
            self.fail(f"The page was not told {has}")

        await told(True)
        remote = self.links.remote

        async def away(folder, *arguments):
            raise RuntimeError("Connection refused")

        with patch.object(self.links, "remote", away):
            self.write(board, lambda nodes: nodes["a"]["text"].insert(0, "Written while Git is away. "))
            await told(False)
            await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
            await self.links.sync("Studio")
            self.assertIn("while Git is away", board.file.read_text())
            board.tell_git()
            await told(False)
        self.assertEqual(self.links.remote, remote)
        await self.links.sync("Studio")
        self.assertIn("while Git is away", self.in_git("Board.canvas"))
        await told(True)

    async def test_earlier_versions_are_found_in_both_repositories(self):
        room = self.store.room("Studio/V.canvas")
        for text in ("one", "two"):
            self.write(room, lambda nodes, text=text: nodes.update({"a": c.Map({"type": "text", "text": c.Text(text), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
            await self.store.versions("Studio/V.canvas")
        await self.link()
        self.pull()
        self.push({"V.canvas": canvas(note("a", "three"))}, "three")
        await self.link()
        found = (await self.store.versions("Studio/V.canvas"))["versions"]
        texts = [(await self.store.version("Studio/V.canvas", version["id"]))["nodes"][0]["text"] for version in found]
        self.assertEqual(texts, ["two", "one"], "what its own repository begins with is said once")

    async def test_earlier_versions_stay_when_a_history_is_replaced(self):
        await self.link()
        room = self.store.room("Studio/V.canvas")

        async def write(text):
            values = {"type": "text", "text": c.Text(text), "pos": [0, 0], "size": [9, 9], "ord": 1}
            self.write(room, lambda nodes: nodes.update({"a": c.Map(values)}))
            await self.store.versions("Studio/V.canvas")

        for text in ("one", "two"):
            await write(text)
        # Another canvas and a note of that history are not versions of this one.
        (self.root / "Studio/W.canvas").write_text(canvas(note("a", "another canvas")))
        (self.root / "Studio/V.md").write_text("a note")
        self.git("add", "-A", at=self.root / "Studio")
        self.git("commit", "-qm", "more", at=self.root / "Studio")
        # As the first contact with a Git server does, twice.
        for later in ("three", "four"):
            before = self.git("rev-parse", "HEAD", at=self.root / "Studio").strip()
            new = self.git("commit-tree", "HEAD^{tree}", "-m", "one version", at=self.root / "Studio").strip()
            self.git("update-ref", f"refs/usl/before/{before}", before, at=self.root / "Studio")
            self.git("update-ref", "HEAD", new, at=self.root / "Studio")
            await write(later)
        with patch.object(rooms, "VERSIONS", 1):
            pages = [await self.store.versions("Studio/V.canvas", skip) for skip in range(3)]
        found = [await self.store.version("Studio/V.canvas", version["id"]) for page in pages for version in page["versions"]]
        self.assertEqual([version["nodes"][0]["text"] for version in found], ["three", "two", "one"])
        self.assertEqual([page["more"] for page in pages], [True, True, False])

    async def test_a_repository_with_content_brings_its_notes_and_canvases(self):
        self.push({"Vision.canvas": canvas(note("a", "A")), "Notes/Idea.md": "# Idea", "images/x.png": b"\x89PNG"})
        report = await self.link()
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Studio/Vision.canvas"]))
        self.assertEqual((self.root / "Studio/Notes/Idea.md").read_text(), "# Idea")
        self.assertEqual(self.store.room("Studio/Vision.canvas").base["nodes"][0]["text"], "A")

    async def test_two_sides_that_never_met_are_put_together(self):
        (self.root / "Studio").mkdir()
        (self.root / "Studio/Vision.canvas").write_text(canvas(note("a", "Odoo"), note("same", "Here")))
        self.push({"Vision.canvas": canvas(note("b", "Obsidian"), note("same", "There")), "Idea.md": "x"})
        self.assertIsNone((await self.link())["problem"])
        found = self.texts(self.root / "Studio/Vision.canvas")
        self.assertEqual((found["a"], found["b"]), ("Odoo", "Obsidian"))
        self.assertTrue("Here" in found["same"] and "There" in found["same"], found)
        self.assertEqual((self.root / "Studio/Idea.md").read_text(), "x")
        self.pull()
        self.assertEqual(self.texts(self.laptop / "Vision.canvas"), found)

    async def test_a_canvas_changed_on_both_sides_merges_card_by_card_and_live(self):
        self.push({"Vision.canvas": canvas(note("a", "one two"), note("b", "B"), note("c", "C")), "Idea.md": "1"})
        await self.link()
        room = self.store.room("Studio/Vision.canvas")
        self.push({"Vision.canvas": canvas(note("a", "one two three", color="4"), note("b", "B"), note("d", "D")), "Idea.md": "2"})
        self.write(room, lambda nodes: (nodes["a"]["text"].insert(0, "zero "), nodes["b"].update({"pos": [50, 60]})))
        seen = next(iter(room.clients))
        while not seen.queue.empty():
            seen.queue.get_nowait()
        self.assertIsNone((await self.link())["problem"])
        self.assertFalse(seen.queue.empty(), "the person on the canvas is told")
        self.assertEqual(self.texts(self.root / "Studio/Vision.canvas"), {"a": "zero one two three", "b": "B", "d": "D"})
        self.pull()
        there = {node["id"]: node for node in json.loads((self.laptop / "Vision.canvas").read_text())["nodes"]}
        self.assertEqual((there["a"]["text"], there["a"]["color"], there["b"]["x"]), ("zero one two three", "4", 50))
        self.assertEqual((self.root / "Studio/Idea.md").read_text(), "2")
        # Nothing left to do on either side.
        head = self.git("rev-parse", "main", at=self.team)
        await self.link()
        self.assertEqual(self.git("rev-parse", "main", at=self.team), head)

    async def test_the_same_change_on_both_sides_is_not_doubled(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "A same"))})
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " same"))
        await self.link()
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A same"})

    async def test_a_canvas_or_an_image_deleted_in_git_stays_and_a_note_goes(self):
        self.push({"V.canvas": canvas(note("a", "A")), "images/x.png": b"x", "Idea.md": "x"})
        await self.link()
        self.push({"V.canvas": None, "images/x.png": None, "Idea.md": None})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A"})
        self.assertTrue((self.root / "Studio/images/x.png").exists())
        self.assertFalse((self.root / "Studio/Idea.md").exists())

    async def test_a_version_git_broke_never_replaces_the_canvas(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        odd = [{**note("a", "A"), key: value} for key, value in (("label", "\ud83d"), ("x-size", 1 << 70))]
        for broken in ("<<<<<<< HEAD\n", "", '{"nodes": 3}', b"\xff", *(json.dumps({"nodes": [card]}) for card in odd)):
            self.push({"V.canvas": broken, "Idea.md": str(broken)})
            with self.assertLogs("usl.knowledge.live", "WARNING"):
                report = await self.link()
            self.assertIsNone(report["problem"])
            self.pull()
            self.assertEqual(self.texts(self.laptop / "V.canvas"), {"a": "A"})
            self.assertIn("V.canvas could not be read. The version of Odoo replaces it.", self.git("log", "-1", "--format=%b", "origin/main"))
            self.assertEqual((self.root / "Studio/Idea.md").read_text(), str(broken))
        # Until a version that can be read.
        self.push({"V.canvas": canvas(note("a", "A repaired"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A repaired"})

    async def test_work_goes_on_while_the_git_server_is_away(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        away = self.team.with_name("away.git")
        self.team.rename(away)
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " offline"))
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link()
        self.assertEqual(report["problem"], "address")
        self.assertTrue(report["synced"])
        away.rename(self.team)
        self.assertIsNone((await self.link())["problem"])
        self.pull()
        self.assertEqual(self.texts(self.laptop / "V.canvas"), {"a": "A offline"})

    async def test_a_stop_in_the_middle_of_a_merge_loses_nothing(self):
        self.push({"V.canvas": canvas(note("a", "A")), "Idea.md": "1"})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "A git"), note("b", "B")), "Idea.md": "2"})
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(0, "live "))
        run = self.store.git

        async def killed(*arguments, **options):
            if arguments[0] == "write-tree":
                raise asyncio.CancelledError
            return await run(*arguments, **options)

        with patch.object(self.store, "git", killed), self.assertRaises(asyncio.CancelledError):
            await self.links.sync("Studio")
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        self.links = Repositories(self.store)
        self.push({"V.canvas": canvas(note("a", "A git"), note("b", "B later"))})
        self.assertIsNone((await self.link())["problem"])
        self.pull()
        self.assertEqual(self.texts(self.laptop / "V.canvas"), {"a": "live A git", "b": "B later"})
        self.assertEqual((self.laptop / "Idea.md").read_text(), "2")

    async def test_a_git_command_that_fails_once_loses_nothing(self):
        for step, command in enumerate(("add", "commit", "read-tree", "update-index", "checkout-index", "write-tree", "commit-tree", "update-ref")):
            with self.subTest(command):
                folder = f"Studio {step}"
                (self.root / folder / "images").mkdir(parents=True)
                (self.root / folder / "images/photo.png").write_bytes(b"photo")
                (self.root / folder / "V.canvas").write_text(canvas(note("a", "Odoo")))
                (self.root / folder / "Plan.canvas").write_text(canvas(picture("photo", folder)))
                team = self.other_team({"V.canvas": canvas(note("b", "Obsidian")), "New.canvas": canvas(note("n", "N")), "Idea.md": "x"})
                with self.failing(command), self.assertLogs("usl.knowledge.live", "WARNING"):
                    self.assertEqual((await self.link(folder, url=team))["problem"], "other")
                self.assertIsNone((await self.link(folder, url=team))["problem"])
                self.assertEqual(self.texts(self.root / folder / "V.canvas"), {"a": "Odoo", "b": "Obsidian"})
                self.assertEqual(json.loads(self.in_git("V.canvas", team)), json.loads((self.root / folder / "V.canvas").read_text()))
                self.assertEqual(self.in_git(team=team), ["Idea.md", "New.canvas", "Plan.canvas", "V.canvas", "images/photo.png"])
                self.assertTrue((self.root / folder / "New.canvas").exists())
                for place in (team, team.with_name("other-laptop")):
                    shutil.rmtree(place)

    async def test_work_leaves_after_a_git_command_was_killed(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        room = self.store.room("Studio/V.canvas")
        self.write(room, lambda nodes: nodes["a"]["text"].insert(1, " live"))
        lock = self.root / "Studio/.git/index.lock"
        lock.write_text("")
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link())["problem"], "other")
        os.utime(lock, (0, 0))
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertIsNone((await self.link())["problem"])
        self.assertIn("A live", self.in_git("V.canvas"))

    async def test_an_image_the_repository_ignores_still_leaves(self):
        self.push({".gitignore": "*.png\n", "V.canvas": canvas(note("a", "A"), picture("x"))})
        await self.link()
        room = self.store.room("Studio/V.canvas")
        rooms.write_atomic(self.root / "Studio/images/x.png", b"x")
        self.store.to_commit(room, "Studio/images/x.png")
        self.write(room, lambda nodes: nodes["a"]["text"].insert(1, " live"))
        self.assertIsNone((await self.link())["problem"])
        self.assertIn("images/x.png", self.in_git())
        self.assertIn("A live", self.in_git("V.canvas"))

    async def test_a_canvas_nobody_can_open_blocks_nothing_and_can_be_repaired(self):
        odd = {".trash/Old.canvas": canvas(note("a", "1")), "Folder/" * 10 + "e" * 170 + ".canvas": canvas(note("a", "1"))}
        self.push({"V.canvas": "<<<<<<< HEAD\n", "Fine.canvas": canvas(note("f", "F")), **odd})
        report = await self.link()
        self.assertEqual((report["problem"], report["detail"]), ("canvas", "V.canvas"))
        self.assertEqual(report["canvases"], ["Studio/Fine.canvas", "Studio/V.canvas"])
        # Somebody opens it in Odoo and writes a card on it.
        room = self.store.room("Studio/V.canvas")
        self.assertTrue(room.problem)
        self.write(room, lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("Odoo"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
        self.write(self.store.room("Studio/Fine.canvas"), lambda nodes: nodes["f"]["text"].insert(1, " live"))
        self.push({"Idea.md": "2", **{name: canvas(note("a", "2")) for name in odd}})
        self.assertEqual((await self.link())["problem"], "canvas")
        self.assertIn("F live", self.in_git("Fine.canvas"))
        self.assertEqual((self.root / "Studio/Idea.md").read_text(), "2")
        # A new service knows it too.
        self.links = Repositories(self.store)
        self.assertEqual((await self.link())["detail"], "V.canvas")
        self.pull()
        self.push({"V.canvas": canvas(note("a", "repaired"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "repaired", "o": "Odoo"})
        self.assertIsNone(room.problem)

    async def test_the_repair_of_a_broken_version_gets_in(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": "<<<<<<< HEAD\n"})
        hook = self.team / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho 'This key is marked as read only' >&2; exit 1\n")
        hook.chmod(0o755)
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link())["problem"], "write")
        hook.unlink()
        self.push({"V.canvas": canvas(note("a", "A"), note("b", "repaired"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A", "b": "repaired"})

    async def test_a_note_nobody_changed_here_is_what_git_says(self):
        self.push({"Idea.md": "zero"})
        self.push({"Idea.md": "first", "V.canvas": canvas(note("a", "A"))})
        await self.link()
        (self.laptop / "Idea.md").write_text("better")
        self.git("commit", "-qa", "--amend", "-m", "amended")
        self.git("push", "-qf", "origin", "HEAD:main")
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual((self.in_git("Idea.md"), (self.root / "Studio/Idea.md").read_text()), ("better", "better"))
        # Also after a branch that had it otherwise.
        self.pull()
        self.git("checkout", "-qb", "team")
        (self.laptop / "Idea.md").write_text("of the team")
        self.git("commit", "-qam", "team")
        self.git("push", "-q", "origin", "team")
        await self.link(branch="team")
        self.assertEqual((self.root / "Studio/Idea.md").read_text(), "of the team")
        await self.link()
        self.assertEqual((self.in_git("Idea.md"), (self.root / "Studio/Idea.md").read_text()), ("better", "better"))

    async def test_a_new_address_gets_the_canvases_and_no_note_of_the_old_one(self):
        self.push({"README.md": "wrong", "Secret/s.md": "secret", "V.canvas": canvas(note("a", "A"), picture("x")), "images/x.png": b"x"})
        await self.link()
        right = self.other_team({"README.md": "right"})
        self.assertIsNone((await self.link(url=right))["problem"])
        self.assertEqual(self.in_git(team=right), ["README.md", "V.canvas", "images/x.png"])
        self.assertEqual(self.in_git("README.md", right), "right")
        self.assertNotIn("Secret", self.git("log", "--name-only", "main", at=right))
        self.assertFalse((self.root / "Studio/Secret").exists())
        # The first history is still on this server.
        self.assertIn("Secret", self.git("log", "--all", "--name-only", at=self.root / "Studio"))
        # And one that is empty.
        for place in (right, right.with_name("other-laptop")):
            shutil.rmtree(place)
        empty = right.with_name("empty.git")
        subprocess.run(["git", "init", "-q", "--bare", empty], check=True)
        self.assertIsNone((await self.link(url=empty))["problem"])
        self.assertEqual(self.in_git(team=empty), ["V.canvas", "images/x.png"])
        # The same repository at another address goes on from there.
        moved = empty.with_name("moved.git")
        empty.rename(moved)
        head = self.git("rev-parse", "main", at=moved)
        self.assertIsNone((await self.link(url=moved))["problem"])
        self.assertEqual(self.git("rev-parse", "main", at=moved), head)

    async def test_a_canvas_deleted_in_odoo_leaves_git(self):
        self.push({"V.canvas": canvas(note("a", "A")), "W.canvas": canvas(note("w", "W")), "images/x.png": b"x"})
        await self.link()
        room = self.store.room("Studio/V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        await self.link(deleted=["Studio/V.canvas"])
        self.assertIn("V.canvas", self.in_git(), "somebody still has it open")
        self.assertEqual((await self.links.report("Studio"))["canvases"], ["Studio/W.canvas"])
        room.leave(client)
        report = await self.link(deleted=["Studio/V.canvas"])
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Studio/W.canvas"]))
        self.assertEqual(self.in_git(), ["W.canvas", "images/x.png"])
        self.assertEqual(self.links.links["Studio"]["done"], ["Studio/V.canvas"])
        # Somebody makes one with the same name in Obsidian: it is a new one, for a new service too.
        self.pull()
        self.push({"V.canvas": canvas(note("b", "B"))})
        for _again in range(2):
            self.links = Repositories(self.store)
            self.links.load()
            report = await self.link(deleted=["Studio/V.canvas"])
            self.assertEqual(report["canvases"], ["Studio/V.canvas", "Studio/W.canvas"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"b": "B"})
        self.assertEqual({node["id"] for node in c.export(self.store.room("Studio/V.canvas").doc)["nodes"]}, {"b"})
        # Odoo shows it again, then deletes it again.
        await self.link()
        self.store.rooms.clear()
        await self.link(deleted=["Studio/V.canvas"])
        self.assertEqual(self.in_git(), ["W.canvas", "images/x.png"])

    async def test_a_canvas_deleted_in_odoo_and_changed_in_git_stays(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "A in Obsidian"))})
        for _again in range(2):
            self.assertEqual((await self.link(deleted=["Studio/V.canvas"]))["canvases"], ["Studio/V.canvas"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A in Obsidian"})
        self.assertEqual(self.in_git(), ["V.canvas"])

    async def test_a_canvas_made_here_while_the_same_name_comes_from_git(self):
        self.push({"Idea.md": "1"})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "Obsidian"))})
        run = self.store.git

        async def meanwhile(*arguments, **options):
            if arguments[0] == "checkout-index":
                room = self.store.room("Studio/V.canvas")
                self.write(room, lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("Odoo"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
                room.save()
            return await run(*arguments, **options)

        with patch.object(self.store, "git", meanwhile):
            await self.link()
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "Obsidian", "o": "Odoo"})
        self.assertIsNone((await self.link())["problem"])
        self.assertIn("Odoo", self.in_git("V.canvas"))

    async def test_an_image_follows_the_side_that_changed_it(self):
        self.push({"V.canvas": canvas(picture("z")), "images/x.png": b"1", "images/y.png": b"1", "images/z.png": b"1"})
        await self.link()
        self.push({"images/x.png": b"2 Git", "images/y.png": b"2 Git", "images/z.png": None})
        rooms.write_atomic(self.root / "Studio/images/y.png", b"2 Odoo")
        self.assertIsNone((await self.link())["problem"])
        for name, content in {"x": "2 Git", "y": "2 Odoo", "z": "1"}.items():
            self.assertEqual((self.in_git(f"images/{name}.png"), (self.root / f"Studio/images/{name}.png").read_text()), (content, content))

    async def test_an_image_in_deep_folders_stays_and_leaves(self):
        """No file is named after an image, as one is after a note: its path may be longer."""
        deep, name = f"{'a' * 80}/{'b' * 80}", f"{'c' * 60}.png"
        self.push({f"{deep}/Shelf.md": "Of oak\n"})
        await self.link()
        page = Page(self.store.room(f"Studio/{deep}/Shelf.md"))
        rooms.write_atomic(self.root / f"Studio/{deep}/images/{name}", b"1")
        page.type(f"![[{name}]] ")
        page.room.save()
        self.store.to_commit(page.room, f"Studio/{deep}/images/{name}")
        for text in ("one", "two"):
            self.pull()
            self.push({"Other.md": text})
            self.assertIsNone((await self.link())["problem"])
            self.assertEqual((self.in_git(f"{deep}/images/{name}"), (self.root / f"Studio/{deep}/images/{name}").read_text()), ("1", "1"))

    async def test_a_stop_before_the_files_are_in_place(self):
        self.push({"V.canvas": canvas(note("a", "A")), "Idea.md": "1"})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        self.assertFalse((self.root / "Studio/V.canvas").exists())
        self.links = Repositories(self.store)
        self.push({"V.canvas": canvas(note("a", "A and more"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A and more"})
        self.assertEqual((self.root / "Studio/Idea.md").read_text(), "1")
        self.assertEqual(self.in_git(), ["Idea.md", "V.canvas"])

    async def test_a_repository_removed_after_a_stop_is_complete(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        await self.links.follow([])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A"})
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        self.store.room("Studio/V.canvas").save()
        await self.store.commit("Studio/V.canvas")
        self.assertIn("A live", await self.store.git("show", "HEAD:V.canvas", at="Studio"))

    async def test_a_canvas_made_here_after_a_stop_keeps_what_came_from_git(self):
        for number, command in enumerate(("checkout-index", "config")):
            name = f"V{number}.canvas"
            number and self.pull()
            self.push({name: canvas(note("a", "Git"))})
            with self.failing(command), self.assertLogs("usl.knowledge.live", "WARNING"):
                await self.link()
            room = self.store.room(f"Studio/{name}")
            self.write(room, lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("Odoo"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
            room.save()
            await self.store.commit(f"Studio/{name}")
            self.assertIsNone((await self.link())["problem"])
            self.assertEqual(self.texts(self.root / f"Studio/{name}"), {"a": "Git", "o": "Odoo"}, command)
            self.assertIn("Odoo", self.in_git(name))

    async def test_a_push_in_between_is_taken_in_at_once(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        remote, pushed = self.links.remote, []

        async def meanwhile(folder, *arguments):
            if arguments[0] == "push" and not pushed:
                pushed.append(True)
                self.push({"Idea.md": "x"})
            return await remote(folder, *arguments)

        with patch.object(self.links, "remote", meanwhile):
            self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Idea.md", "V.canvas"])
        self.assertIn("A live", self.in_git("V.canvas"))

    async def test_one_synchronisation_at_a_time(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        first = self.links.start("Studio")
        self.assertIs(self.links.start("Studio"), first)
        self.assertEqual(self.links.next["Studio"], 0, "once more after it")
        await first
        self.assertIsNot(self.links.start("Studio"), first)
        await self.links.running["Studio"]

    async def test_a_project_called_canvases(self):
        (self.root / "Other").mkdir()
        (self.root / "Other/O.canvas").write_text(canvas(note("a", "A")))
        await self.link("canvases")
        await self.store.prepare()
        await self.store.commit("")
        self.assertEqual(self.git("ls-files", at=self.root), "Other/O.canvas\n")

    async def test_a_link_in_git_does_not_open_another_project(self):
        (self.root / "Secret").mkdir(parents=True)
        (self.root / "Secret/S.canvas").write_text(canvas(note("s", "secret")))
        (self.laptop / "V.canvas").symlink_to("../Secret/S.canvas")
        self.push({})
        await self.link()
        self.assertFalse((self.root / "Studio/V.canvas").is_symlink())

    async def test_what_a_person_must_settle_has_its_own_name(self):
        self.push({"V.canvas": canvas()})
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link(branch="other"))["problem"], "branch")
        for folder in ("../out", ".git", "a/b"):
            with self.assertRaises(ValueError):
                await self.link(folder)
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link(url="ext::sh -c touch% /tmp/no")
        self.assertEqual((report["problem"], report["detail"]), ("other", "fatal: transport 'ext' not allowed"))
        last = "fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\n"
        answers = {
            "@@@@\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n@@@@\nHost key verification failed.\n": "host",
            "remote: ERROR: This deploy key does not have write access to this project.\n": "write",
            "ERROR: Permission to demo/studio.git denied to deploy key\n": "write",
            "remote: ERROR: The project you were looking for could not be found or you don't have permission to view it.\n": "address",
            "remote: ERROR: The quota is reached.\n": "other",
        }
        for said, problem in answers.items():
            self.assertEqual(problem_of(RuntimeError(said + last)), problem)
        self.assertEqual(said_by(RuntimeError("remote: \n" + said + last)), said.strip())

    async def test_the_list_is_kept_and_what_is_written_leaves_by_itself(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        again = Repositories(self.store)
        again.load()
        self.assertEqual(again.links, self.links.links)
        again.next = {folder: float("inf") for folder in again.links}
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " new"))
        self.store.rooms["Studio/V.canvas"].save()
        await self.store.commit("Studio/V.canvas")
        self.assertEqual(again.next["Studio"], 0)
        await again.start("Studio")
        self.pull()
        self.assertEqual(self.texts(self.laptop / "V.canvas"), {"a": "A new"})
        self.assertIn("Anna", self.git("log", "--format=%an"))


    async def restart(self):
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        self.links = Repositories(self.store)
        self.links.load()

    async def shared_canvas(self, path):
        """A canvas of a project without a repository."""
        rooms.write_atomic(self.root / path, canvas(note("s", "secret")).encode())
        self.store.to_commit(self.store.room(path))
        await self.store.commit(path)

    async def test_an_unfinished_repository_never_stands_for_the_shared_one(self):
        await self.shared_canvas("Payroll/Secret.canvas")
        # What a full disk leaves of `git init`.
        (self.root / "Studio/.git/objects").mkdir(parents=True)
        (self.root / "Studio/V.canvas").write_text(canvas(note("a", "A")))
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["V.canvas"])
        self.assertNotIn("Payroll", self.git("log", "--all", "--name-only", at=self.team))
        # A damaged one is mended, with its history.
        (self.root / "Studio/.git/HEAD").write_text("")
        with self.assertRaises(rooms.GitError):
            await self.store.git("rev-parse", "HEAD", at="Studio")
        await self.restart()
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        self.assertIsNone((await self.link())["problem"])
        self.assertIn("A live", self.in_git("V.canvas"))
        self.assertEqual(self.in_git(), ["V.canvas"])

    async def test_a_name_this_disk_refuses_is_left_out_until_it_is_shorter(self):
        self.push({"Idea.md": "1"})
        await self.link()
        long = "é" * 138 + ".md"
        content = self.git("hash-object", "-w", "Idea.md").strip()
        self.git("update-index", "--add", "--cacheinfo", f"100644,{content},{long}")
        self.git("commit", "-qm", "long")
        self.git("push", "-q", "origin", "HEAD:main")
        for _again in range(2):
            report = await self.link()
            self.assertEqual((report["problem"], report["detail"]), ("canvas", long))
            await self.restart()
        self.git("rm", "-q", "--cached", long)
        self.push({"Short.md": "2"})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual((self.root / "Studio/Short.md").read_text(), "2")

    async def test_what_the_repository_says_about_its_files_changes_none(self):
        crlf = b"\x89PNG\r\n\x1a\n"
        self.git("config", "core.autocrlf", "false")
        self.push({"V.canvas": canvas(note("a", "A"), picture("x")), "Idea.md": "1"})
        await self.link()
        (self.laptop / ".gitattributes").write_text("* text eol=lf\n*.canvas working-tree-encoding=UTF-16\n")
        self.git("add", ".gitattributes")
        self.git("commit", "-qm", "attributes")
        self.git("push", "-q", "origin", "HEAD:main")
        self.assertIsNone((await self.link())["problem"])
        rooms.write_atomic(self.root / "Studio/images/x.png", crlf)
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        self.assertIsNone((await self.link())["problem"])
        self.assertIn("A live", self.in_git("V.canvas"))
        sent = subprocess.run(["git", "-C", self.team, "show", "main:images/x.png"], check=True, capture_output=True).stdout
        self.assertEqual(sent, crlf)

    async def test_the_identity_of_a_server_has_a_file_of_its_own(self):
        for folder in ("Studio Lyon", "100% studio", "Studio"):
            host = str(self.links.hosts_file(folder))
            said = subprocess.run([*self.links.ssh(folder), "-G", "example.com"], check=True, capture_output=True, text=True).stdout
            self.assertIn(f"userknownhostsfile {host}\n", said)
            self.assertNotRegex(Path(host).name, "[^0-9a-f.host]")

    async def test_a_transfer_that_is_stopped_leaves_nothing(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "A more"))})
        packs, run = self.root / "Studio/.git/objects/pack", self.store.git

        async def slow(*arguments, **options):
            if arguments[0] == "fetch":
                (packs / "tmp_pack_half").write_bytes(b"x" * 1000)
                await asyncio.sleep(60)
            return await run(*arguments, **options)

        with patch.object(self.store, "git", slow), patch("repositories.TRANSFER", 0.05), self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link())["problem"], "large")
        self.assertFalse(list(packs.glob("tmp_*")))
        # It is not asked for again at once, unless somebody wants it or gives another address.
        with patch.object(self.store, "git", slow), patch("repositories.TRANSFER", 0.05):
            self.links.soon("Studio")
            self.assertEqual((await self.link())["problem"], "large")
            self.assertFalse(list(packs.glob("tmp_*")))
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A"})
        with patch.dict(self.links.later):
            self.assertIsNone((await self.link(url=self.other_team({})))["problem"])
        self.links.later["Studio"] = float("inf")
        self.assertIsNone((await self.link(again=True))["problem"])
        # Also when the whole service was stopped.
        (packs / "tmp_pack_half").write_bytes(b"x")
        await self.restart()
        self.assertIsNone((await self.link())["problem"])
        self.assertFalse(list(packs.glob("tmp_*")))
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A more"})

    async def test_a_new_address_never_gets_the_past_of_the_previous_one(self):
        self.push({"Secret.md": "secret", "V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"Secret.md": None})
        await self.link()
        empty = self.other_team({})
        self.assertIsNone((await self.link(url=empty))["problem"])
        self.assertEqual(self.in_git(team=empty), ["V.canvas"])
        self.assertNotIn("Secret", self.git("log", "--all", "--name-only", at=empty))
        # Nor a copy of it made some time ago.
        copy = self.team.with_name("copy.git")
        await self.link()
        subprocess.run(["git", "clone", "-q", "--bare", self.team, copy], check=True, stderr=subprocess.DEVNULL)
        self.push({"Later.md": "secret"})
        await self.link()
        self.assertIsNone((await self.link(url=copy))["problem"])
        self.assertNotIn("Later", self.git("log", "--all", "--name-only", at=copy))

    async def test_an_import_that_was_cut_does_not_open_the_wrong_repository_to_the_right_one(self):
        self.push({"Secret.md": "secret", "V.canvas": canvas(note("a", "A"))})
        for case, files in enumerate(({}, {"README.md": "right"})):
            folder = f"Studio {case}"
            with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
                await self.link(folder)
            await self.restart()
            for _again in range(2):
                self.assertIsNone((await self.link(folder))["problem"])
            right = self.other_team(files)
            self.assertIsNone((await self.link(folder, url=right))["problem"])
            self.assertEqual(self.in_git(team=right), [*files, "V.canvas"])
            self.assertNotIn("Secret", self.git("log", "--all", "--name-only", at=right))
            for used in (right, right.with_name("other-laptop")):
                shutil.rmtree(used)

    async def test_an_address_put_back_after_a_full_disk_keeps_both_repositories_apart(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        other = self.other_team({"Secret.md": "secret"})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link(url=other)
        self.assertIsNone((await self.link())["problem"])
        self.assertNotIn("Secret", self.git("log", "--all", "--name-only", at=self.team))
        self.assertFalse((self.root / "Studio/Secret.md").exists())

    def sent(self, *words, at=None):
        """Which of these words the Git server has, in a file or its name, now or in its history."""
        at = at or self.team
        objects = self.git("rev-list", "--all", "--objects", at=at).splitlines()
        everything = [line.partition(" ")[2] for line in objects] + [self.git("cat-file", "-p", line.split()[0], at=at) for line in objects]
        return {word for word in words if any(word in text for text in everything)}

    async def test_what_was_deleted_before_git_had_it_never_leaves(self):
        images = self.root / "Studio/images"
        images.mkdir(parents=True)
        for name in ("salaries", "both", "plan", "removed"):
            (images / f"{name}.png").write_bytes(f"image {name}".encode())
        (self.root / "Studio/Plan.canvas").write_text(canvas(note("a", "A"), picture("both"), picture("plan")))
        (self.root / "Studio/Salaries.canvas").write_text(canvas(note("s", "Anna earns 100"), picture("both"), picture("salaries")))
        # Git does not answer yet, or the key is not there: it is all in the history of this server.
        away = self.team.with_name("away.git")
        self.team.rename(away)
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link())["problem"], "address")
        away.rename(self.team)
        room = self.store.room("Studio/Salaries.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        deleted = ["Studio/Salaries.canvas"]
        for _again in range(2):
            report = await self.link(deleted=deleted)
            self.assertEqual((report["problem"], report["canvases"]), (None, ["Studio/Plan.canvas"]))
        self.assertEqual(self.in_git(), ["Plan.canvas", "images/both.png", "images/plan.png"])
        self.assertEqual(self.sent("alaries", "earns", "removed", "image plan"), {"image plan"})
        # This server still has it, and whoever has it open is sent back to Odoo.
        self.assertIn("Anna earns 100", self.git("log", "--all", "-p", at=self.root / "Studio"))
        sent = [client.queue.get_nowait() for _message in range(client.queue.qsize())]
        self.assertEqual(sent[-1], b"")
        # Nor does a page left open bring it back.
        self.write(self.store.room("Studio/Salaries.canvas"), lambda nodes: nodes["s"]["text"].insert(0, "Late: "))
        await self.store.commit("Studio")
        report = await self.link(deleted=deleted)
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Studio/Plan.canvas"]))
        self.assertEqual(self.sent("alaries", "earns"), set())
        self.assertFalse((self.root / "Studio/Salaries.canvas").exists())
        # Made again in Obsidian, it is a new one.
        self.pull()
        self.push({"Salaries.canvas": canvas(note("n", "New"))})
        self.assertEqual((await self.link(deleted=deleted))["canvases"], ["Studio/Plan.canvas", "Studio/Salaries.canvas"])

    async def test_a_repository_has_one_key(self):
        stopped = asyncio.create_task(self.links.public_key("Studio"))
        await asyncio.sleep(0.005)
        stopped.cancel()
        keys = await asyncio.gather(*(self.links.public_key("Studio") for _ in range(5)))
        self.assertEqual(len({*keys}), 1)
        half = subprocess.run(["ssh-keygen", "-y", "-f", self.links.key_file("Studio")], capture_output=True, text=True, check=True)
        self.assertEqual(half.stdout.split()[:2], keys[0].split()[:2])

    async def test_a_key_without_the_right_to_write_makes_one_version(self):
        rooms.write_atomic(self.root / "Studio/V.canvas", canvas(note("a", "A")).encode())
        hook = self.team / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho 'This key is marked as read only' >&2; exit 1\n")
        hook.chmod(0o755)
        versions = set()
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            for _again in range(3):
                self.assertEqual((await self.link())["problem"], "write")
                versions.add(self.git("for-each-ref", "refs/usl/before", at=self.root / "Studio") + self.git("rev-parse", "HEAD", at=self.root / "Studio"))
        self.assertEqual(len(versions), 1)
        hook.unlink()
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.git("log", "--format=%an %s", "main", at=self.team), "USL Knowledge docs: update Studio\n")

    async def test_what_was_deleted_while_git_was_away_never_leaves(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        rooms.write_atomic(self.root / "Studio/images/salaries.png", b"image salaries")
        rooms.write_atomic(self.root / "Studio/Salaries.canvas", canvas(note("s", "Anna earns 100"), picture("salaries")).encode())
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        away = self.team.with_name("away.git")
        self.team.rename(away)
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
            await self.link(deleted=["Studio/Salaries.canvas"])
        away.rename(self.team)
        before = self.git("rev-parse", "main", at=self.team).strip()
        self.assertIsNone((await self.link(deleted=["Studio/Salaries.canvas"]))["problem"])
        self.assertEqual(self.sent("alaries", "earns", "A live"), {"A live"})
        # The history of the Git server goes on.
        self.git("merge-base", "--is-ancestor", before, "main", at=self.team)

    async def test_a_card_deleted_while_git_was_away_never_leaves(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        room = self.store.room("Studio/V.canvas")
        private = {"type": "text", "text": c.Text("Anna earns 100"), "pos": [0, 0], "size": [9, 9], "ord": 2}

        def instead(nodes):
            nodes["p"].update({c.GONE: "t"})
            nodes["a"]["text"].insert(1, " live")

        changes = [lambda nodes: nodes.update({"p": c.Map(private)}), instead]
        away = self.team.with_name("away.git")
        self.team.rename(away)
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            for change, person in zip(changes, (ANNA, {"name": "Zoe", "login": "zoe@example.com"})):
                self.write(room, change)
                room.save()
                self.store.pending[room.path]["authors"] = {person["login"]: person}
                await self.store.commit(room.path)
                self.assertEqual((await self.link())["problem"], "address")
        away.rename(self.team)
        before = self.git("rev-parse", "main", at=self.team).strip()
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.sent("earns", "A live"), {"A live"})
        # It is one version, by everybody who wrote it, and this server keeps each one.
        said = self.git("log", "--format=%an, %(trailers:key=Co-authored-by,valueonly,separator=%x2C )", f"{before}..main", at=self.team)
        self.assertEqual(said, f"{ANNA['name']}, Zoe <zoe@example.com>\n")
        self.assertIn("Anna earns 100", self.git("log", "--all", "-p", at=self.root / "Studio"))
        # What Git gets as it is written stays apart, with its author.
        for text in ("one", "two"):
            self.write(room, lambda nodes: nodes["a"]["text"].insert(1, f" {text}"))
            room.save()
            self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.git("log", "-2", "--format=%an %P", "main", at=self.team).split()[::2], [ANNA["name"]] * 2)

    async def test_an_image_leaves_only_when_a_canvas_shows_it(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        room = self.store.room("Studio/V.canvas")
        rooms.write_atomic(self.root / "Studio/images/x.png", b"image x")
        self.store.to_commit(room, "Studio/images/x.png")
        for _again in range(2):
            self.assertIsNone((await self.link())["problem"])
            self.assertEqual(self.sent("image x"), set())
        self.assertTrue((self.root / "Studio/images/x.png").exists())
        card = {"type": "file", "file": "Studio/images/x.png", "pos": [0, 0], "size": [9, 9], "ord": 2}
        self.write(room, lambda nodes: nodes.update({"x": c.Map(card)}))
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["V.canvas", "images/x.png"])

    async def test_what_somebody_took_out_of_the_history_in_git_never_comes_back(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        clean = self.git("rev-parse", "HEAD").strip()
        self.push({"Password.md": "hunter2", "V.canvas": canvas(note("a", "A"), note("b", "B"))})
        await self.link()
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        for wrote in ("", " again"):
            # Somebody goes on from before the password, and sends that history instead.
            self.git("reset", "-q", "--hard", clean)
            (self.laptop / "V.canvas").write_text(canvas(note("a", "A"), note("b", "B in Git" + wrote)))
            self.git("commit", "-qam", "without the password")
            self.git("push", "-qf", "origin", "HEAD:main")
            self.git("reflog", "expire", "--expire=now", "--all", at=self.team)
            self.git("gc", "-q", "--prune=now", at=self.team)
            self.assertEqual(self.sent("hunter2", "Password"), set())
            self.assertIsNone((await self.link())["problem"])
            self.assertEqual(self.sent("hunter2", "Password", "B in Git" + wrote), {"B in Git" + wrote})
            self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A live", "b": "B in Git" + wrote})
            self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {node["id"]: node["text"] for node in json.loads(self.in_git("V.canvas"))["nodes"]})
            self.assertFalse((self.root / "Studio/Password.md").exists())

    async def test_the_last_version_of_a_file_nobody_can_read_is_the_one_of_git(self):
        self.push({"V.canvas": "<<<<<<< one\n"})
        self.assertEqual((await self.link())["problem"], "canvas")
        self.push({"V.canvas": "<<<<<<< two\n"})
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link()
        self.assertEqual((report["problem"], report["detail"]), ("canvas", "V.canvas"))
        self.assertEqual((self.in_git("V.canvas"), (self.root / "Studio/V.canvas").read_text()), ("<<<<<<< two\n", "<<<<<<< two\n"))
        self.push({"V.canvas": canvas(note("a", "repaired"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "repaired"})

    async def test_a_commit_changed_afterwards_is_not_doubled(self):
        self.push({"V.canvas": canvas(note("a", "The plan"))})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "The plan for spring"))})
        await self.link()
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(0, "Our: "))
        (self.laptop / "V.canvas").write_text(canvas(note("a", "The plan for spring and summer")))
        self.git("commit", "-qa", "--amend", "-m", "amended")
        self.git("push", "-qf", "origin", "HEAD:main")
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "Our: The plan for spring and summer"})

    async def test_a_stop_while_a_canvas_takes_a_version_doubles_nothing(self):
        self.push({"V.canvas": canvas(note("a", "one"))})
        await self.link()
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(0, "live "))
        self.push({"V.canvas": canvas(note("a", "one two"))})
        keep = rooms.Room._keep_state

        def stopped(room):
            if room.brought and "two" in str(c.export(room.doc)):
                raise asyncio.CancelledError
            keep(room)

        with patch.object(rooms.Room, "_keep_state", stopped), self.assertRaises(asyncio.CancelledError):
            await self.links.sync("Studio")
        self.store.rooms.clear()
        await self.restart()
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "live one two"})

    async def test_a_long_merge_does_not_stop_the_other_canvases(self):
        self.write(self.store.room("Other.canvas"), lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("O"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
        with patch("rooms.COMMIT_IDLE", 0), patch("rooms.SAVE_IDLE", 0):
            async with self.store.git_lock:
                running = asyncio.create_task(self.store.run())
                self.store.pending["Studio/V.canvas"] = {"since": 0, "last": 0, "authors": {}, "paths": {"Studio/V.canvas"}}
                await asyncio.sleep(0.5)
                self.assertEqual(self.texts_of(self.root / "Other.canvas"), ["O"])
            running.cancel()

    async def test_the_next_change_after_a_new_address_is_only_that_change(self):
        self.push({"Note.md": "x", "V.canvas": canvas()})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "one"))})
        await self.link()
        made = lambda: c.Map({"type": "text", "text": c.Text("B"), "pos": [0, 0], "size": [9, 9], "ord": 1})
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: (nodes["a"]["text"].insert(3, " two"), nodes.update({"b": made()})))
        right = self.other_team({})
        await self.link(url=right)
        self.team, self.laptop = right, right.with_name("other-laptop")
        self.pull()
        self.push({"V.canvas": canvas(note("a", "one two three"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "one two three"})

    async def test_a_deletion_waits_until_git_has_it(self):
        gone = ["Studio/V.canvas"]
        self.push({"V.canvas": canvas(note("a", "A")), "W.canvas": canvas(note("w", "W"))})
        await self.link()
        remote = self.links.remote

        async def away(folder, *arguments, **options):
            if arguments[0] == "push":
                raise rooms.GitError(1, "ssh: connect: Connection refused")
            return await remote(folder, *arguments, **options)

        with patch.object(self.links, "remote", away), self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link(deleted=gone)
        self.assertEqual((report["problem"], report["canvases"]), ("network", ["Studio/W.canvas"]))
        self.push({"Idea.md": "somebody else"})
        for _again in range(2):
            await self.restart()
            report = await self.link(deleted=gone)
            self.assertEqual((report["problem"], report["canvases"]), (None, ["Studio/W.canvas"]))
            self.assertEqual(self.in_git(), ["Idea.md", "W.canvas"])

    async def test_a_new_repository_does_not_stop_the_other_projects(self):
        for name in ("Other/O.canvas", "Studio/V.canvas"):
            rooms.write_atomic(self.root / name, canvas(note("a", "A")).encode())
        await self.restart()
        self.assertIsNone((await self.link())["problem"])
        await self.store.commit("")
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "HEAD", at=self.root), "Other/O.canvas\n")

    async def test_a_repository_removed_meanwhile_receives_nothing_more(self):
        rooms.write_atomic(self.root / "Studio/V.canvas", canvas(note("a", "A")).encode())
        remote, asked = self.links.remote, asyncio.Event()

        async def slow(folder, *arguments, **options):
            if arguments[0] == "ls-remote":
                asked.set()
                await asyncio.sleep(0.2)
            return await remote(folder, *arguments, **options)

        with patch.object(self.links, "remote", slow), patch("repositories.ANSWER", 0.05):
            await self.link()
            await asked.wait()
            await self.links.follow([])
            await asyncio.wait([self.links.running["Studio"]])
        self.assertEqual(self.git("for-each-ref", at=self.team), "")

    async def test_one_repository_that_cannot_be_completed_does_not_block_the_others(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        other = self.other_team({"W.canvas": canvas(note("w", "W"))})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link("Other", url=other)
        self.assertIsNone(report["problem"])
        self.assertFalse((self.root / "Studio/V.canvas").exists())
        await self.link("Other", url=other)
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A"})

    async def test_an_image_from_git_shows_on_the_open_canvas(self):
        card = {"id": "i", "type": "file", "file": "Studio/images/x.png", "x": 0, "y": 0, "width": 9, "height": 9}
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        room = self.store.room("Studio/V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        self.push({"V.canvas": canvas(note("a", "A"), card), "images/x.png": b"x"})
        await self.link()
        said = [client.queue.get_nowait() for _ in range(client.queue.qsize())]
        self.assertIn(rooms.json_message({"type": "image", "path": "Studio/images/x.png"}), said)

    async def test_a_canvas_and_a_folder_of_the_same_name_drop_nothing(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": None})
        self.push({"V.canvas/Moved.canvas": canvas(note("b", "B"))})
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link()
        self.assertEqual(report["problem"], "other")
        self.assertIn("V.canvas is a file on one side", report["detail"])
        self.assertEqual(self.in_git(), ["V.canvas/Moved.canvas"])
        self.pull()
        self.push({"V.canvas/Moved.canvas": None})
        self.push({"Moved.canvas": canvas(note("b", "B"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Moved.canvas", "V.canvas"])

    async def test_a_folder_named_like_a_canvas_is_none(self):
        self.push({"Old.canvas/Idea.md": "x", "V.canvas": canvas()})
        self.assertEqual((await self.link())["canvases"], ["Studio/V.canvas"])


    async def test_one_repository_holds_all_projects(self):
        """Its folders are the projects; the canvases, the notes and the images of each one follow."""
        await self.shared_canvas("Studio/Vision.canvas")
        await self.shared_canvas("Shop/Plan.canvas")
        report = await self.link("")
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Shop/Plan.canvas", "Studio/Vision.canvas"]))
        self.assertRegex(report["key"], "^ssh-ed25519 ")
        self.assertEqual(self.in_git(), ["Shop/Plan.canvas", "Studio/Vision.canvas"])
        self.pull()
        self.push({
            "Studio/Vision.canvas": canvas(note("s", "secret"), note("b", "from Obsidian", 300)), "README.md": "Knowledge",
            "Shop/images/x.png": b"x", "Shop/Plan.canvas": canvas(note("s", "secret"), picture("x", "Shop")),
            "Atelier/2027/New.canvas": canvas(note("n", "N")), "Atelier/Idea.md": "1",
        })
        room = self.store.room("Studio/Vision.canvas")
        self.write(room, lambda nodes: nodes["s"]["text"].insert(0, "no "))
        shop = self.store.room("Shop/Plan.canvas")
        client, other = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, ANNA, can_write=True)
        shop.join(client)
        room.join(other)
        report = await self.link("")
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Atelier/2027/New.canvas", "Shop/Plan.canvas", "Studio/Vision.canvas"]))
        self.assertEqual(self.texts(self.root / "Studio/Vision.canvas"), {"s": "no secret", "b": "from Obsidian"})
        self.assertEqual(((self.root / "README.md").read_text(), (self.root / "Atelier/Idea.md").read_text()), ("Knowledge", "1"))
        said = [client.queue.get_nowait() for _ in range(client.queue.qsize())]
        self.assertIn(rooms.json_message({"type": "image", "path": "Shop/images/x.png"}), said)
        # The canvases of another project do not learn the name of the image.
        self.assertNotIn("images/x.png", str([other.queue.get_nowait() for _ in range(other.queue.qsize())]))
        self.pull()
        self.assertEqual(self.texts(self.laptop / "Studio/Vision.canvas"), {"s": "no secret", "b": "from Obsidian"})
        self.assertIn("Anna", self.git("log", "--format=%an"))
        # What is written here later leaves by itself, also for a new service.
        await self.restart()
        self.links.next = {"": float("inf")}
        await self.shared_canvas("Club/First.canvas")
        self.assertEqual(self.links.next[""], 0)
        await self.links.start("")
        self.assertIn("Club/First.canvas", self.in_git())
        head = self.git("rev-parse", "main", at=self.team)
        await self.link("")
        self.assertEqual(self.git("rev-parse", "main", at=self.team), head)

    async def test_a_canvas_deleted_in_odoo_leaves_the_repository_of_all_projects(self):
        self.push({"Studio/V.canvas": canvas(note("a", "A")), "Shop/V.canvas": canvas(note("w", "W")), "Studio/Idea.md": "1"})
        await self.link("")
        report = await self.link("", deleted=["Studio/V.canvas"])
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Shop/V.canvas"]))
        self.assertEqual(self.in_git(), ["Shop/V.canvas", "Studio/Idea.md"])
        self.assertEqual(self.links.links[""]["done"], ["Studio/V.canvas"])
        self.assertFalse((self.root / "Studio/V.canvas").exists())

    async def test_an_image_waits_for_its_canvas_in_the_repository_of_all_projects(self):
        self.push({"Studio/V.canvas": canvas(note("a", "A"))})
        await self.link("")
        room = self.store.room("Studio/V.canvas")
        rooms.write_atomic(self.root / "Studio/images/x.png", b"image x")
        self.store.to_commit(room, "Studio/images/x.png")
        await self.link("")
        self.assertEqual(self.sent("image x"), set())
        card = {"type": "file", "file": "Studio/images/x.png", "pos": [0, 0], "size": [9, 9], "ord": 2}
        self.write(room, lambda nodes: nodes.update({"x": c.Map(card)}))
        await self.link("")
        self.assertEqual(self.in_git(), ["Studio/V.canvas", "Studio/images/x.png"])

    async def test_a_project_comes_back_from_its_own_repository_to_the_one_of_all(self):
        self.push({"V.canvas": canvas(note("a", "A")), "images/x.png": b"x"})
        await self.shared_canvas("Shop/Plan.canvas")
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        everything = self.other_team({})
        report = await self.link("", url=everything)
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Shop/Plan.canvas", "Studio/V.canvas"]))
        self.assertEqual(self.in_git(team=everything), ["Shop/Plan.canvas", "Studio/V.canvas"])
        # The image that no canvas shows stays here, and so does the history of the previous repository.
        self.assertEqual((self.root / "Studio/images/x.png").read_bytes(), b"x")
        aside = next((self.state / "repositories/removed").iterdir())
        self.assertIn("from the laptop", self.git("--git-dir", str(aside), "log", "--all", "--format=%s"))
        self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        await self.link("", url=everything)
        self.assertIn("A live", self.in_git("Studio/V.canvas", team=everything))

    async def test_all_the_notes_of_a_project_go_to_the_repository_of_all(self):
        self.push({"Theirs.md": "one\n", "Edited.md": "two\n", "table.csv": "a,b\n"})
        await self.link()
        Page(self.store.room("Studio/Edited.md")).type("from Odoo: ")
        await self.link()
        await self.links.follow([])
        everything = self.other_team({"README.md": "all\n"})
        self.assertIsNone((await self.link("", url=everything))["problem"])
        self.assertEqual(self.in_git(team=everything), ["README.md", "Studio/Edited.md", "Studio/Theirs.md"])
        self.assertEqual(self.note("Theirs.md"), "one\n")

    async def test_from_all_projects_to_one_and_back_without_a_restart(self):
        self.push({"Shop/P.canvas": canvas(note("p", "P")), "Studio/V.canvas": canvas(note("a", "A"))})
        everything, studio = self.team, self.other_team({})
        await self.link("")
        await self.links.follow([])
        await self.link(url=studio)
        self.assertEqual(self.in_git(team=studio), ["V.canvas"])
        await self.links.follow([])
        room = self.store.room("Studio/V.canvas")
        self.write(room, lambda nodes: nodes["a"]["text"].insert(1, " live"))
        report = await self.link("")
        self.assertEqual((report["problem"], self.in_git()), (None, ["Shop/P.canvas", "Studio/V.canvas"]))
        await self.shared_canvas("Studio/New.canvas")
        self.write(room, lambda nodes: nodes["a"]["text"].insert(0, "still "))
        await self.link("")
        self.assertEqual(self.in_git(), ["Shop/P.canvas", "Studio/New.canvas", "Studio/V.canvas"])
        self.assertIn("still A live", self.in_git("Studio/V.canvas"))
        # And once more to its own.
        await self.links.follow([])
        self.write(room, lambda nodes: nodes["a"]["text"].insert(0, "is "))
        report = await self.link(url=studio)
        self.assertEqual((report["problem"], self.in_git(team=studio)), (None, ["New.canvas", "V.canvas"]))
        self.assertIn("is still A live", self.in_git("V.canvas", team=studio))
        self.assertNotIn("is still", self.in_git("Studio/V.canvas", team=everything))

    async def both(self, studio, **more):
        """The repository of all projects, and the one that `Studio` has beside it."""
        links = [{"folder": folder, "url": str(url), "branch": "main", **more} for folder, url in (("", self.team), ("Studio", studio))]
        reports = await self.links.follow(links)
        self.assertEqual([reports[folder]["problem"] for folder in ("", "Studio")], [None, None])
        return reports

    async def test_a_project_has_its_own_repository_beside_the_one_of_all(self):
        self.push({"Shop/P.canvas": canvas(note("p", "P"))})
        await self.link("")
        studio = self.other_team({"V.canvas": canvas(note("a", "private")), "Idea.md": "private\n", "images/x.png": b"x"})
        reports = await self.both(studio)
        self.assertEqual({folder: report["canvases"] for folder, report in reports.items()}, {"": ["Shop/P.canvas"], "Studio": ["Studio/V.canvas"]})
        # What people write goes to the repository of its project only, also after a restart.
        for _start in range(2):
            Page(self.store.room("Studio/Idea.md")).type("our ")
            self.write(self.store.room("Studio/V.canvas"), lambda nodes: nodes["a"]["text"].insert(0, "our "))
            await self.shared_canvas("Studio/New.canvas")
            await self.shared_canvas("Shop/New.canvas")
            await self.both(studio)
            self.assertEqual(self.in_git(), ["Shop/New.canvas", "Shop/P.canvas"])
            self.assertEqual(self.in_git(team=studio), ["Idea.md", "New.canvas", "V.canvas", "images/x.png"])
            await self.restart()
        self.assertEqual(self.in_git("Idea.md", team=studio), "our our private\n")
        self.assertNotIn("private", self.git("log", "--all", "-p", at=self.team))

    async def test_the_notes_of_a_project_leave_the_repository_of_all_for_its_own(self):
        self.push({"Studio/V.canvas": canvas(note("a", "A")), "Studio/Idea.md": "1", "Shop/P.canvas": canvas(note("p", "P"))})
        await self.link("")
        # Also when the other side goes on meanwhile.
        self.push({"Shop/More.md": "more"})
        studio = self.other_team({})
        await self.both(studio)
        await self.both(studio)
        self.assertEqual((self.in_git(), self.in_git(team=studio)), (["Shop/More.md", "Shop/P.canvas"], ["Idea.md", "V.canvas"]))
        self.assertEqual(self.note(), "1")

    async def test_what_somebody_puts_in_the_wrong_repository_changes_nothing(self):
        self.push({"Shop/Plan.md": "1"})
        await self.link("")
        studio = self.other_team({"V.canvas": canvas(note("a", "A")), "Idea.md": "secret\n"})
        await self.both(studio)
        self.pull()
        wrong = {"Studio/V.canvas": canvas(note("b", "wrong")), "Studio/Idea.md": "wrong\n", "Studio/Other.md": "wrong\n"}
        for change in ("2", "3"):
            self.push({**wrong, "Shop/Plan.md": change})
            await self.shared_canvas(f"Shop/{change}.canvas")
            await self.both(studio)
            await self.restart()
            await self.both(studio)
            self.assertEqual((self.note(), self.texts(self.root / "Studio/V.canvas")), ("secret\n", {"a": "A"}))
            self.assertFalse((self.root / "Studio/Other.md").exists())
            self.assertEqual(self.in_git("Studio/Idea.md"), "wrong\n")
            self.assertEqual(self.in_git(team=studio), ["Idea.md", "V.canvas"])
            self.pull()
        # Its removal there takes nothing away here.
        self.push({name: None for name in wrong})
        await self.both(studio)
        self.assertEqual((self.note(), self.in_git("Idea.md", team=studio)), ("secret\n", "secret\n"))

    async def test_a_project_is_apart_before_its_repository_is_ready(self):
        await self.link("")
        studio, prepare = self.other_team({}), self.links._prepare

        async def failing(folder):
            if folder:
                raise RuntimeError("no space left")
            await prepare(folder)

        self.links._prepare = failing
        links = [{"folder": folder, "url": str(url), "branch": "main"} for folder, url in (("", self.team), ("Studio", studio))]
        self.assertEqual((await self.links.follow(links))["Studio"]["problem"], "other")
        await self.shared_canvas("Studio/V.canvas")
        await self.shared_canvas("Shop/P.canvas")
        await self.links.follow(links)
        self.assertEqual(self.in_git(), ["Shop/P.canvas"])
        self.assertNotIn("Studio", self.git("log", "--all", "-p", at=self.team))
        self.links._prepare = prepare
        await self.both(studio)
        self.assertEqual((self.in_git(), self.in_git(team=studio)), (["Shop/P.canvas"], ["V.canvas"]))

    async def test_the_repository_of_all_deletes_nothing_of_a_project_that_stays_apart(self):
        self.push({"Shop/Plan.md": "1", "Shop/P.canvas": canvas(note("p", "P"))})
        await self.link("")
        await self.both(self.other_team({"V.canvas": canvas(note("a", "private"))}))
        for change in ("2", "3"):
            self.pull()
            self.push({"Shop/Plan.md": change})
            self.assertIsNone((await self.link("", deleted=["Studio/V.canvas", "Shop/P.canvas"]))["problem"])
        self.assertTrue((self.root / "Studio/V.canvas").exists())
        self.assertEqual(self.in_git(), ["Shop/Plan.md"])

    async def test_a_list_that_waits_keeps_what_a_merge_settles_meanwhile(self):
        await self.link(deleted=["Studio/V.canvas"])
        async with self.store.git_lock:
            waiting = asyncio.create_task(self.link(deleted=["Studio/V.canvas"]))
            await asyncio.sleep(0.05)
            self.links.links["Studio"]["done"] = ["Studio/V.canvas"]
        await waiting
        self.assertEqual(self.links.links["Studio"]["done"], ["Studio/V.canvas"])

    async def test_what_the_repository_of_all_did_not_get_yet_never_goes_there(self):
        self.push({"Shop/Plan.md": "1"})
        await self.link("")
        hook = self.team / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        await self.shared_canvas("Studio/Salaries.canvas")
        self.assertIsNotNone((await self.link(""))["problem"])
        hook.unlink()
        studio = self.other_team({})
        await self.both(studio)
        await self.shared_canvas("Shop/P.canvas")
        await self.both(studio)
        self.assertEqual((self.in_git(), self.in_git(team=studio)), (["Shop/P.canvas", "Shop/Plan.md"], ["Salaries.canvas"]))
        self.assertNotIn("Salaries", self.git("log", "--all", "-p", at=self.team))

    async def test_a_note_moves_out_of_the_repository_of_all(self):
        self.push({"Shop/Idea.md": "mine\n", "Shop/Plan.md": "1"})
        await self.link("")
        studio = self.other_team({"README.md": "Studio"})
        await self.both(studio)
        await self.store.move("Shop/Idea.md", "Studio/Idea.md", [])
        await self.both(studio)
        self.assertEqual((self.in_git(), self.in_git(team=studio)), (["Shop/Plan.md"], ["Idea.md", "README.md"]))

    async def test_the_repository_of_all_never_takes_a_project_whose_own_one_is_removed(self):
        self.push({"Shop/Plan.md": "1"})
        await self.link("")
        studio = self.other_team({"Idea.md": "secret\n"})
        await self.both(studio)
        for _start in range(2):
            await self.link("")
            Page(self.store.room("Studio/Idea.md")).type("our ")
            self.store.room("Studio/Idea.md").save()
            await self.shared_canvas("Shop/P.canvas")
            await self.link("")
            await self.restart()
        self.assertEqual((self.in_git(), self.in_git("Idea.md", team=studio)), (["Shop/P.canvas", "Shop/Plan.md"], "secret\n"))
        # The shared one is removed and added again, as after a new identity of its Git server.
        await self.links.follow([])
        await self.link("")
        self.assertEqual(self.in_git(), ["Shop/P.canvas", "Shop/Plan.md"])
        # Added again, it goes on.
        await self.both(studio)
        self.assertEqual(self.in_git("Idea.md", team=studio), "our our secret\n")

    async def test_the_repository_of_all_projects_removed_after_a_stop_is_complete(self):
        self.push({"Studio/V.canvas": canvas(note("a", "A"))})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link("")
        await self.links.follow([])
        self.assertEqual(self.texts(self.root / "Studio/V.canvas"), {"a": "A"})
        await self.shared_canvas("Shop/Plan.canvas")
        self.assertIn("Shop/Plan.canvas", await self.store.git("ls-files"))
        self.assertNotIn("Shop/Plan.canvas", self.in_git())

    # -- notes --------------------------------------------------------------

    def note(self, name="Idea.md"):
        return (self.root / "Studio" / name).read_bytes().decode()

    async def test_a_note_changed_here_and_in_git_keeps_both_changes(self):
        self.push({"Idea.md": "one\r\n\r\ntwo\r\n\r\nthree\r\n", "Other.md": "other\n"})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        page.type(" from Odoo", "one")
        # Nobody has this one open.
        (self.root / "Studio/Other.md").write_text("other, on the disk\n")
        self.push({"Idea.md": "one\r\n\r\ntwo from Obsidian\r\n\r\nthree\r\n", "Other.md": "first\n\nother\n"})
        self.assertIsNone((await self.link())["problem"])
        both = "one from Odoo\r\n\r\ntwo from Obsidian\r\n\r\nthree\r\n"
        self.assertEqual(self.note(), both)
        self.assertEqual(self.sent_as("Idea.md"), both)
        self.assertEqual(str(page), both.replace("\r\n", "\n"))
        self.assertEqual(self.note("Other.md"), "first\n\nother, on the disk\n")
        self.assertEqual(self.sent_as("Other.md"), "first\n\nother, on the disk\n")

    def sent_as(self, name):
        return subprocess.run(["git", "-C", self.team, "show", f"main:{name}"], check=True, capture_output=True).stdout.decode()

    async def test_a_paragraph_changed_on_both_sides_has_what_both_wrote(self):
        self.push({"Idea.md": "The boat leaves at noon.\n\nend\n"})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        page.type(" with Ada", "leaves")
        self.push({"Idea.md": "The boat leaves at midnight.\n\nend\n"})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.note(), "The boat leaves with Ada at midnight.\n\nend\n")
        self.pull()
        page.type("Ada sails alone. ")
        self.push({"Idea.md": "Nobody goes out in this weather.\n\nend\n"})
        await self.link()
        for said in ("Ada sails alone.", "Nobody goes out in this weather."):
            self.assertEqual((self.note().count(said), self.sent_as("Idea.md").count(said), str(page).count(said)), (1, 1, 1))
        for sign in ("<<<<", "====", ">>>>"):
            self.assertNotIn(sign, self.note())
        # What it said before is still a version.
        versions = (await self.store.versions("Studio/Idea.md"))["versions"]
        texts = [(await self.store.version("Studio/Idea.md", version["id"]))["text"] for version in versions]
        self.assertIn("The boat leaves with Ada at midnight.\n\nend\n", texts)

    async def test_a_note_changed_only_in_git_is_the_same_byte_for_byte(self):
        self.push({"Idea.md": "one\ntwo\n", "Closed.md": "one\n"})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        new = b"\xef\xbb\xbfone\r\ntwo\nthree\rfour"
        for name in ("Idea.md", "Closed.md"):
            (self.laptop / name).write_bytes(new)
        self.git("commit", "-qam", "other line breaks")
        self.git("push", "-q", "origin", "HEAD:main")
        head = self.git("rev-parse", "main", at=self.team)
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual([(self.root / "Studio" / name).read_bytes() for name in ("Idea.md", "Closed.md")], [new, new])
        self.assertEqual(str(page), "one\ntwo\nthree\nfour")
        # Nothing to add to what Git has, and no room for a note that nobody has open.
        self.assertEqual(self.git("rev-parse", "main", at=self.team), head)
        self.assertNotIn("Studio/Closed.md", self.store.rooms)

    async def test_a_note_deleted_in_git_goes_unless_somebody_changed_it_here(self):
        self.push({"Folder/Idea.md": "one\n", "Edited.md": "two\n", "Open.md": "three\n", "Empty.md": "four\n"})
        await self.link()
        page, reader = Page(self.store.room("Studio/Edited.md")), Page(self.store.room("Studio/Open.md"))
        page.type(" from Odoo", "two")
        self.push({"Folder/Idea.md": None, "Edited.md": None, "Open.md": None, "Empty.md": ""})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Edited.md", "Empty.md"])
        self.assertFalse((self.root / "Studio/Folder").exists() or (self.root / "Studio/Open.md").exists())
        self.assertEqual((self.note("Edited.md"), self.note("Empty.md")), ("two from Odoo\n", ""))
        self.assertEqual((page.problem(), reader.problem(), str(reader)), (None, "deleted", "three\n"))
        # The page left open brings it back once somebody writes in it.
        await self.link()
        self.assertEqual(self.in_git(), ["Edited.md", "Empty.md"])
        reader.type(" again", "three")
        await self.link()
        self.assertEqual(self.sent_as("Open.md"), "three again\n")
        self.assertIsNone(reader.problem())

    async def test_a_note_written_while_its_deletion_arrives_stays(self):
        self.push({"Idea.md": "one\n"})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        self.push({"Idea.md": None})
        run = self.store.git

        async def slow(*arguments, **options):
            if arguments[:2] == ("update-ref", "HEAD"):
                page.type(" at the last moment", "one")
            return await run(*arguments, **options)

        with patch.object(self.store, "git", slow):
            await self.link()
        self.assertEqual((self.note(), page.problem()), ("one at the last moment\n", None))
        await self.link()
        self.assertEqual(self.sent_as("Idea.md"), "one at the last moment\n")

    async def test_a_note_written_while_its_change_in_git_arrives_has_both(self):
        self.push({"Idea.md": "one\n\ntwo\n"})
        await self.link()
        self.push({"Idea.md": "one\n\ntwo in Git\n"})
        run, pages = self.store.git, []

        async def slow(*arguments, **options):
            if arguments[:2] == ("update-ref", "HEAD"):
                pages.append(Page(self.store.room("Studio/Idea.md")))
                pages[0].type(" at the last moment", "one")
            return await run(*arguments, **options)

        with patch.object(self.store, "git", slow):
            await self.link()
        self.assertEqual((self.note(), str(pages[0])), ("one at the last moment\n\ntwo in Git\n",) * 2)

    async def test_a_note_renamed_in_git_and_changed_here_has_both(self):
        self.push({"Idea.md": "one\n\ntwo\n", "Quiet.md": "quiet\n", "Gone.md": "gone\n"})
        await self.link()
        page, still = Page(self.store.room("Studio/Idea.md")), Page(self.store.room("Studio/Gone.md"))
        page.type(" from Odoo", "one")
        self.push({"Idea.md": None, "Deep/Thought.md": "one\n\ntwo\n", "Quiet.md": None, "Silent.md": "quiet\n", "Gone.md": None})
        renamed = []
        self.store.renamed = renamed.append
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Deep/Thought.md", "Silent.md"])
        self.assertEqual((self.note("Deep/Thought.md"), self.sent_as("Deep/Thought.md")), ("one from Odoo\n\ntwo\n",) * 2)
        # The same document, with what this person wrote: the page asks for the new place.
        self.assertEqual((str(self.store.rooms["Studio/Deep/Thought.md"].doc["text"]), still.problem()), ("one from Odoo\n\ntwo\n", "deleted"))
        self.assertNotIn("Studio/Idea.md", self.store.rooms)
        # Nobody had this one open: it has no history here to move, and Odoo learns its new name too.
        self.assertEqual((renamed, self.store.moved_to("Studio/Quiet.md")), ([{"Studio/Quiet.md": "Studio/Silent.md"}], None))
        self.assertEqual((self.store.moved_to("Studio/Idea.md"), self.store.names_before("Studio/Deep/Thought.md")), ("Studio/Deep/Thought.md", ["Studio/Idea.md"]))
        await self.link()
        self.assertEqual(self.in_git(), ["Deep/Thought.md", "Silent.md"])

    async def test_a_note_renamed_and_changed_in_git_while_it_is_open(self):
        text = "".join(f"line {number}\n" for number in range(20))
        self.push({"Idea.md": text})
        await self.link()
        Page(self.store.room("Studio/Idea.md")).type(" from Odoo", "line 3")
        self.push({"Idea.md": None, "Thought.md": text.replace("line 9\n", "line 9 in Git\n")})
        # A stop just after the move: the next synchronisation does the rest.
        with self.failing("merge-base"):
            self.assertEqual((await self.link())["problem"], "other")
        self.assertEqual(self.note("Thought.md"), text.replace("line 3\n", "line 3 from Odoo\n"))
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Thought.md"])
        self.assertEqual(self.sent_as("Thought.md"), text.replace("line 3\n", "line 3 from Odoo\n").replace("line 9\n", "line 9 in Git\n"))

    async def test_notes_that_take_the_names_of_each_other_in_one_push(self):
        plan, draft = ("".join(f"{word}, line {number} of this note\n" for number in range(20)) for word in ("plan", "draft"))
        remote = self.links.remote

        async def refusing(folder, *arguments):
            if arguments[0] == "push":
                raise RuntimeError("away")
            return await remote(folder, *arguments)

        self.push({"README.md": "hello\n"})
        for case, opened, refused in ((1, True, False), (2, True, True), (3, False, False)):
            with self.subTest(opened=opened, refused=refused):
                self.pull()
                first, second, old = names = [f"{name}{case}.md" for name in ("Plan", "Draft", "Old")]
                self.push({first: plan, second: draft})
                await self.link()
                pages = [Page(self.store.room(f"Studio/{name}")) for name in (first, second)] if opened else []
                for page in pages:
                    page.type(" from Odoo", "line 3")
                self.push({first: draft.replace("line 9 ", "line 9 in Git "), second: None, old: plan})
                if refused:
                    # The next synchronisation finds them with their new names.
                    with patch.object(self.links, "remote", refusing):
                        self.assertTrue((await self.link())["problem"])
                self.assertIsNone((await self.link())["problem"])
                self.assertEqual({*names} & {*self.in_git()}, {first, old})
                after = " from Odoo" if opened else ""
                self.assertEqual(self.sent_as(old), plan.replace("line 3", f"line 3{after}"))
                self.assertEqual(self.sent_as(first), draft.replace("line 3", f"line 3{after}").replace("line 9 ", "line 9 in Git "))
                # That is how Odoo keeps the comments and the versions of each with its text.
                self.assertEqual(self.store.names_before(f"Studio/{old}"), [f"Studio/{first}"])
                self.assertEqual(self.store.names_before(f"Studio/{first}")[:1], [f"Studio/{second}"])
                # Odoo gives a pass for this name to people who had the former note open: it is for that one until Odoo knows.
                self.assertTrue(self.store.left(f"Studio/{first}", time.time() + 60))
                for name in (old, first):
                    self.store.told(f"Studio/{name}", self.store.names_before(f"Studio/{name}"))
                self.assertEqual([self.store.left(f"Studio/{first}", time.time() + late) for late in (-1, 1)], [True, False])

    async def test_a_note_copied_then_rewritten_keeps_its_name(self):
        """As somebody archives the note of a week. Git says the same of one renamed before a new one took its name."""
        week, new = ("".join(f"{word}, line {number} of this note\n" for number in range(20)) for word in ("week", "new"))
        board = canvas({**picture("card"), "file": "Studio/Week.md"})
        self.push({"Week.md": week, "Board.canvas": board})
        await self.link()
        for opened in (False, True):
            with self.subTest(opened=opened):
                page = opened and Page(self.store.room("Studio/Week.md"))
                if page:
                    page.type(" from Odoo", "line 19 of this note")
                    page.room.save()
                self.pull()
                self.push({"Week.md": week if opened else new, f"Archive {opened}.md": self.sent_as("Week.md")})
                self.assertIsNone((await self.link())["problem"])
                self.assertEqual((self.store.moves, self.sent_as("Board.canvas")), ([], board))
                self.assertEqual(self.note(f"Archive {opened}.md"), new if opened else week)
                self.assertEqual(self.sent_as("Week.md").replace(" from Odoo", ""), week if opened else new)
        self.assertEqual(self.sent_as("Week.md").count(" from Odoo"), 1)

    async def test_a_note_whose_name_goes_to_a_copy_of_another_one(self):
        """One keeps its name, the other moves out of the way of the copy."""
        plan, draft, new = ("".join(f"{word}, line {number} of this note\n" for number in range(20)) for word in ("plan", "draft", "new"))
        self.push({"Plan.md": plan, "Draft.md": draft})
        await self.link()
        Page(self.store.room("Studio/Draft.md")).type(" from Odoo", "line 3")
        self.push({"Plan.md": new, "Draft.md": plan, "Later.md": draft})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual([self.sent_as(f"{name}.md") for name in ("Plan", "Draft", "Later")], [new, plan, draft.replace("line 3", "line 3 from Odoo")])
        self.assertEqual([(move["from"], move["to"]) for move in self.store.moves], [("Studio/Draft.md", "Studio/Later.md")])

    async def test_two_notes_that_swap_their_names_in_one_push(self):
        """Git does not say which one was free first: each name then has the text that it has in Git."""
        one, two = ("".join(f"{word}, line {number} of this note\n" for number in range(20)) for word in ("one", "two"))
        self.push({"One.md": one, "Two.md": two})
        await self.link()
        Page(self.store.room("Studio/One.md"))
        self.push({"One.md": two, "Two.md": one})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual((self.sent_as("One.md"), self.sent_as("Two.md"), self.store.moves), (two, one, []))

    async def test_a_note_made_here_goes_to_git_and_one_made_on_both_sides_has_both(self):
        self.push({"README.md": "hello\n"})
        await self.link()
        Page(self.store.room("Studio/Made.md")).type("new")
        Page(self.store.room("Studio/Twice.md")).type("from Odoo\n")
        self.push({"Twice.md": "from Git\n"})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Made.md", "README.md", "Twice.md"])
        self.assertEqual({*self.sent_as("Twice.md").splitlines()}, {"from Odoo", "from Git"})

    async def test_a_deleted_note_made_again_in_git_is_a_new_one(self):
        self.push({"Idea.md": "old words\n"})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        self.push({"Idea.md": None})
        await self.link()
        self.push({"Idea.md": "something else\n"})
        await self.link()
        self.assertEqual((self.note(), str(page), page.problem()), ("something else\n", "something else\n", None))

    async def test_a_note_of_git_that_is_not_text_stays_as_it_is(self):
        self.push({"Idea.md": "café\n", "Edited.md": "café\n"})
        await self.link()
        page, writer = Page(self.store.room("Studio/Idea.md")), Page(self.store.room("Studio/Edited.md"))
        writer.type("in Odoo, ")
        for name in ("Idea.md", "Edited.md"):
            (self.laptop / name).write_bytes(b"caf\xe9\n")
        self.git("commit", "-qam", "another encoding")
        self.git("push", "-q", "origin", "HEAD:main")
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link()
            page.room.read_outside_edits()
        self.assertEqual((report["problem"], report["detail"]), (None, ""))
        self.assertEqual((self.root / "Studio/Idea.md").read_bytes(), b"caf\xe9\n")
        self.assertEqual((page.problem(), str(page)), ("unreadable", "café\n"))
        self.assertEqual(self.sent_as("Edited.md"), "in Odoo, café\n")

    async def test_the_hidden_folders_of_a_vault_stay_as_git_has_them(self):
        self.push({".obsidian/templates/Day.md": "<% 1 %>\n", ".trash/Old.md": "old\n", "Idea.md": "one\n"})
        await self.link()
        for name in (".obsidian/templates/Day.md", ".trash/Old.md"):
            (self.root / "Studio" / name).write_text("changed here\n")
        self.push({".obsidian/templates/Day.md": "<% 2 %>\n", ".trash/Old.md": None})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.note(".obsidian/templates/Day.md"), "<% 2 %>\n")
        self.assertFalse((self.root / "Studio/.trash").exists())
        self.assertEqual(self.in_git(), [".obsidian/templates/Day.md", "Idea.md"])

    async def test_a_note_deleted_in_odoo_leaves_git(self):
        self.push({"Idea.md": "one\n", "Changed.md": "two\n"})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        deleted = ["Studio/Idea.md", "Studio/Changed.md"]
        self.push({"Changed.md": "two, since then\n"})
        self.assertIsNone((await self.link(deleted=deleted))["problem"])
        # The page that somebody has open says so, and keeps its text.
        self.assertEqual((self.in_git(), page.problem(), str(page)), (["Changed.md"], "deleted", "one\n"))
        self.assertFalse((self.root / "Studio/Idea.md").exists())
        self.assertFalse(self.links.leaving("Studio/Idea.md"))

    async def test_what_somebody_writes_while_a_note_leaves_is_not_lost(self):
        self.push({"Idea.md": "one\n"})
        await self.link()
        page, since = Page(self.store.room("Studio/Idea.md")), {"Studio/Idea.md": time.time()}
        run = self.store.git

        async def slow(*arguments, **options):
            if arguments[:2] == ("update-ref", "HEAD"):
                page.type(" at the last moment", "one")
            return await run(*arguments, **options)

        with patch.object(self.store, "git", slow):
            await self.link(deleted=[*since], since=since)
        self.assertIsNone(page.problem())
        page.cut()
        await self.link(deleted=[*since], since=since)
        self.assertEqual((self.note(), self.sent_as("Idea.md")), ("one at the last moment\n",) * 2)

    async def test_what_somebody_writes_in_a_note_deleted_in_odoo_is_not_lost(self):
        self.push({"Before.md": "one\n", "Between.md": "one\n", "After.md": "one\n"})
        await self.link()
        before, between, after = [Page(self.store.room(f"Studio/{name}.md")) for name in ("Before", "Between", "After")]
        before.type("typed, then deleted ")
        time.sleep(0.02)
        since = dict.fromkeys(["Studio/Before.md", "Studio/Between.md", "Studio/After.md"], time.time())
        between.type("still writing ")
        self.assertIsNone((await self.link(deleted=[*since], since=since))["problem"])
        self.assertEqual(self.in_git(), ["Between.md"])
        self.assertEqual((before.problem(), between.problem(), after.problem()), ("deleted", None, "deleted"))
        # Written in the page that says that the note is gone, then closed.
        after.type("after all ")
        for page in (between, after):
            page.cut()
        self.store.room("Studio/After.md").save()
        await self.restart()
        self.assertIsNone((await self.link(deleted=[*since], since=since))["problem"])
        self.assertEqual((self.in_git("Between.md"), self.in_git("After.md")), ("still writing one\n", "after all one\n"))
        self.assertEqual([self.links.leaving(path) for path in since], [False, False, False])
        self.assertIsNone((await self.link(deleted=[*since], since=since))["problem"])
        self.assertEqual(self.in_git(), ["After.md", "Between.md"])

    async def test_a_note_that_came_back_can_be_deleted_again(self):
        self.push({"Idea.md": "one\n"})
        await self.link()
        page, since = Page(self.store.room("Studio/Idea.md")), {"Studio/Idea.md": time.time() - 60}
        self.assertIsNone((await self.link(deleted=[*since], since=since))["problem"])
        page.type("after all ")
        self.assertIsNone((await self.link(deleted=[*since], since=since))["problem"])
        self.assertEqual(self.in_git(), ["Idea.md"])
        # Odoo sent no list while the note was back.
        time.sleep(0.02)
        self.assertIsNone((await self.link(deleted=[*since], since={"Studio/Idea.md": time.time()}))["problem"])
        self.assertEqual((self.in_git(), page.problem(), (self.root / "Studio/Idea.md").exists()), ([], "deleted", False))

    async def test_a_note_changed_in_git_before_its_deletion_and_sent_after_it(self):
        self.push({"Idea.md": "one\n"})
        await self.link()
        since = {"Studio/Idea.md": time.time()}
        self.push({"Idea.md": "one, from the train\n"})
        self.assertIsNone(self.links.stays("Studio/Idea.md"))
        await self.link(deleted=[*since], since=since)
        self.assertEqual((self.in_git(), self.note()), (["Idea.md"], "one, from the train\n"))
        # Odoo learns it from here: the time of the change is no answer.
        self.assertEqual((self.links.stays("Studio/Idea.md"), self.links.leaving("Studio/Idea.md")), (since["Studio/Idea.md"], False))

    async def test_odoo_hears_once_that_a_note_is_gone(self):
        self.push({"Idea.md": "one\n", "Other.md": "two\n"})
        await self.link()
        since, told = {"Studio/Idea.md": time.time() + 60}, []
        with patch.object(self.store, "wrote", told.append):
            for text in ("two\n\nthree\n", "two\n\nfour\n"):
                await self.link(deleted=[*since], since=since)
                self.pull()
                self.push({"Other.md": text})
                await self.link(deleted=[*since], since=since)
        self.assertEqual((told.count("Studio/Idea.md"), self.in_git()), (1, ["Other.md"]))

    async def test_only_the_notes_written_here_go_to_another_address(self):
        self.push({"Theirs.md": "secret\n", "Edited.md": "one\n"})
        await self.link()
        Page(self.store.room("Studio/Edited.md")).type("from Odoo: ")
        Page(self.store.room("Studio/Made.md")).type("new")
        await self.link()
        # The address was wrong: it is somebody else's repository.
        right = self.other_team({"README.md": "right\n", "Made.md": "there\n"})
        self.assertIsNone((await self.link(url=right))["problem"])
        self.assertEqual(self.in_git(team=right), ["Edited.md", "Made.md", "README.md"])
        self.assertFalse((self.root / "Studio/Theirs.md").exists())
        self.assertEqual({*self.note("Made.md").split()}, {"new", "there"})

    async def test_what_a_note_no_longer_says_never_comes_back_from_a_rewritten_history(self):
        self.push({"Idea.md": "one\n"})
        clean = self.git("rev-parse", "HEAD").strip()
        self.push({"Idea.md": "one\n\nhunter2\n"})
        await self.link()
        Page(self.store.room("Studio/Idea.md"))
        self.git("reset", "-q", "--hard", clean)
        self.git("commit", "-q", "--allow-empty", "-m", "without the password")
        self.git("push", "-qf", "origin", "HEAD:main")
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual((self.note(), self.sent_as("Idea.md")), ("one\n", "one\n"))
        self.assertEqual(self.git("log", "--format=%s", "-S", "hunter2", "main", at=self.team), "")

    async def test_a_git_server_that_forgets_deletes_no_note_written_here(self):
        self.push({"Theirs.md": "one\n"})
        await self.link()
        Page(self.store.room("Studio/Mine.md")).type("written in Odoo")
        await self.link()
        self.assertEqual(self.in_git(), ["Mine.md", "Theirs.md"])
        # A laptop that did not have it yet sends its own history instead.
        self.git("commit", "-q", "--allow-empty", "-m", "of the laptop")
        self.git("push", "-qf", "origin", "HEAD:main")
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Mine.md", "Theirs.md"])
        # Or somebody makes the repository again, empty.
        self.git("update-ref", "-d", "refs/heads/main", at=self.team)
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Mine.md", "Theirs.md"])
        self.assertEqual((self.note("Mine.md"), self.note("Theirs.md")), ("written in Odoo", "one\n"))

    async def test_a_large_change_in_git_opens_no_room(self):
        self.push({f"Notes/{number}.md": f"note {number}\n" for number in range(300)})
        await self.link()
        self.push({f"Notes/{number}.md": f"note {number}, formatted\n" for number in range(300)})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.note("Notes/299.md"), "note 299, formatted\n")
        self.assertFalse(self.store.rooms)

    async def test_a_merge_of_notes_that_was_cut_is_finished_after_a_restart(self):
        self.push({"Idea.md": "one\n", "Gone.md": "gone\n", "Kept.md": "kept\n"})
        await self.link()
        self.push({"Idea.md": "one in Git\n", "Gone.md": None, "Kept.md": None})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            with patch.object(self.links, "_remove", side_effect=OSError("stopped")):
                await self.link()
        await self.restart()
        (self.root / "Studio/Kept.md").write_text("kept, and changed since\n")
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual((self.note(), self.note("Kept.md")), ("one in Git\n", "kept, and changed since\n"))
        self.assertFalse((self.root / "Studio/Gone.md").exists())
        await self.link()
        self.assertEqual(self.in_git(), ["Idea.md", "Kept.md"])

    async def test_a_note_moved_here_has_its_new_name_in_git(self):
        self.push({"Idea.md": "one\n\ntwo\n", "Other.md": "[[Idea]]\n"})
        await self.link()
        edits = [{"path": "Studio/Other.md", "old": "[[Idea]]", "new": "[[Thought]]"}]
        await self.store.move("Studio/Idea.md", "Studio/Deep/Thought.md", edits)
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Deep/Thought.md", "Other.md"])
        self.assertEqual(self.git("log", "-1", "--format=%s", "main", at=self.team).strip(), "docs: move Studio/Idea.md to Studio/Deep/Thought.md")
        self.assertEqual(self.sent_as("Other.md"), "[[Thought]]\n")
        # Made again in Git later, the first name is another note.
        self.pull()
        self.push({"Idea.md": "another\n"})
        await self.link()
        self.assertEqual(self.in_git(), ["Deep/Thought.md", "Idea.md", "Other.md"])

    async def test_a_note_moved_here_and_changed_in_git_at_once_has_the_change(self):
        self.push({"Idea.md": "one\n\ntwo\n", "Quiet.md": "quiet\n", "V.canvas": canvas(note("a", "A"))})
        await self.link()
        page = Page(self.store.room("Studio/Idea.md"))
        page.type(" from Odoo", "one")
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        await self.store.move("Studio/Thought.md", "Studio/Last.md", [])
        await self.store.move("Studio/Quiet.md", "Studio/Silent.md", [])
        await self.store.move("Studio/V.canvas", "Studio/W.canvas", [])
        self.push({"Idea.md": "one\n\ntwo in Git\n", "V.canvas": canvas(note("a", "A in Git"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Last.md", "Silent.md", "W.canvas"])
        self.assertEqual(self.sent_as("Last.md"), "one from Odoo\n\ntwo in Git\n")
        self.assertEqual(self.texts(self.root / "Studio/W.canvas"), {"a": "A in Git"})
        self.assertEqual(sorted(file.name for file in (self.root / "Studio").glob("*.*") if not file.name.startswith(".")), ["Last.md", "Silent.md", "W.canvas"])

    async def test_a_note_with_the_former_name_of_another_one_is_not_that_one(self):
        """Deleted in Odoo, and somebody goes on writing in it in Obsidian."""
        self.push({"Inbox.md": "january\n\ncalm\n"})
        await self.link()
        await self.store.move("Studio/Inbox.md", "Studio/January.md", [])
        await self.link()
        self.pull()
        self.push({"Inbox.md": "february\n\ncalm\n"})
        await self.link()
        # Odoo was told of it.
        self.store.used_again("Studio/Inbox.md")
        since = {"Studio/Inbox.md": time.time() + 1}
        with self.failing("push"), self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertTrue((await self.link(deleted=[*since], since=since))["problem"])
        self.pull()
        self.push({"Inbox.md": "february\n\ncalm\n\nwritten in Obsidian\n"})
        self.assertIsNone((await self.link(deleted=[*since], since=since))["problem"])
        self.assertEqual(self.in_git("January.md"), "january\n\ncalm\n")
        self.assertEqual(self.in_git("Inbox.md"), "february\n\ncalm\n\nwritten in Obsidian\n")

    async def test_a_note_moves_to_a_project_with_its_own_repository(self):
        self.push({"README.md": "hello\n"})
        await self.link()
        page = Page(self.store.room("Shop/Idea.md"))
        page.type("one\n")
        await self.store.move("Shop/Idea.md", "Studio/Idea.md", [])
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.in_git(), ["Idea.md", "README.md"])
        self.assertNotIn("Idea.md", await self.store.git("ls-files"))
        self.assertEqual([(await self.store.version("Studio/Idea.md", version["id"]))["text"] for version in (await self.store.versions("Studio/Idea.md"))["versions"]], [])
        page.cut()
        page.open(self.store.room("Studio/Idea.md"))
        self.assertEqual(str(page), "one\n")

    async def test_a_move_waits_for_a_synchronisation_that_was_cut(self):
        self.push({"Idea.md": "one\n"})
        await self.link()
        self.push({"New.md": "new\n"})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        with self.assertRaises(RuntimeError):
            await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        await self.link()
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        await self.link()
        self.assertEqual(self.in_git(), ["New.md", "Thought.md"])


if __name__ == "__main__":
    unittest.main()
