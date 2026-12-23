import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pycrdt import create_update_message

import canvas_doc as c
import rooms
from repositories import Repositories, problem_of

ANNA = {"name": "Anna", "login": "anna@example.com"}


def note(identifier, text, x=0, **more):
    return {"id": identifier, "type": "text", "text": text, "x": x, "y": 0, "width": 200, "height": 100, **more}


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
        bob = ("-c", "user.name=Bob", "-c", "user.email=bob@example.com")
        return subprocess.run(["git", "-C", at or self.laptop, *bob, *arguments], check=True, capture_output=True, text=True).stdout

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

    async def link(self, folder="Yoshi", url=None, branch="main", deleted=()):
        return (await self.links.follow([{"folder": folder, "url": str(url or self.team), "branch": branch, "deleted": list(deleted)}]))[folder]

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

    async def test_a_new_repository_receives_what_the_project_already_has(self):
        self.store.room("Yoshi/Vision.canvas")
        (self.root / "Yoshi").mkdir()
        (self.root / "Yoshi/Vision.canvas").write_text(canvas(note("a", "A")))
        self.store.to_commit(self.store.room("Yoshi/Vision.canvas"))
        await self.store.commit("Yoshi/Vision.canvas")
        (self.root / "Other.canvas").write_text(canvas())
        report = await self.link()
        self.assertIsNone(report["problem"], report)
        self.assertRegex(report["key"], "^ssh-ed25519 ")
        self.assertEqual(report["canvases"], ["Yoshi/Vision.canvas"])
        self.pull()
        self.assertEqual(self.texts(self.laptop / "Vision.canvas"), {"a": "A"})
        # The shared folder no longer follows it, and keeps its past.
        self.assertEqual(self.git("ls-files", at=self.root), "")
        self.assertIn("update Yoshi/Vision.canvas", self.git("log", "--format=%s", at=self.root))
        await self.store.prepare()
        await self.store.commit("")
        self.assertEqual(self.git("ls-files", at=self.root), "Other.canvas\n")

    async def test_a_repository_with_content_brings_its_notes_and_canvases(self):
        self.push({"Vision.canvas": canvas(note("a", "A")), "Notes/Idea.md": "# Idea", "images/x.png": b"\x89PNG"})
        report = await self.link()
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Yoshi/Vision.canvas"]))
        self.assertEqual((self.root / "Yoshi/Notes/Idea.md").read_text(), "# Idea")
        self.assertEqual(self.store.room("Yoshi/Vision.canvas").base["nodes"][0]["text"], "A")

    async def test_two_sides_that_never_met_are_put_together(self):
        (self.root / "Yoshi").mkdir()
        (self.root / "Yoshi/Vision.canvas").write_text(canvas(note("a", "Odoo"), note("same", "Here")))
        self.push({"Vision.canvas": canvas(note("b", "Obsidian"), note("same", "There")), "Idea.md": "x"})
        self.assertIsNone((await self.link())["problem"])
        found = self.texts(self.root / "Yoshi/Vision.canvas")
        self.assertEqual((found["a"], found["b"]), ("Odoo", "Obsidian"))
        self.assertTrue("Here" in found["same"] and "There" in found["same"], found)
        self.assertEqual((self.root / "Yoshi/Idea.md").read_text(), "x")
        self.pull()
        self.assertEqual(self.texts(self.laptop / "Vision.canvas"), found)

    async def test_a_canvas_changed_on_both_sides_merges_card_by_card_and_live(self):
        self.push({"Vision.canvas": canvas(note("a", "one two"), note("b", "B"), note("c", "C")), "Idea.md": "1"})
        await self.link()
        room = self.store.room("Yoshi/Vision.canvas")
        self.push({"Vision.canvas": canvas(note("a", "one two three", color="4"), note("b", "B"), note("d", "D")), "Idea.md": "2"})
        self.write(room, lambda nodes: (nodes["a"]["text"].insert(0, "zero "), nodes["b"].update({"pos": [50, 60]})))
        seen = next(iter(room.clients))
        while not seen.queue.empty():
            seen.queue.get_nowait()
        self.assertIsNone((await self.link())["problem"])
        self.assertFalse(seen.queue.empty(), "the person on the canvas is told")
        self.assertEqual(self.texts(self.root / "Yoshi/Vision.canvas"), {"a": "zero one two three", "b": "B", "d": "D"})
        self.pull()
        there = {node["id"]: node for node in json.loads((self.laptop / "Vision.canvas").read_text())["nodes"]}
        self.assertEqual((there["a"]["text"], there["a"]["color"], there["b"]["x"]), ("zero one two three", "4", 50))
        self.assertEqual((self.root / "Yoshi/Idea.md").read_text(), "2")
        # Nothing left to do on either side.
        head = self.git("rev-parse", "main", at=self.team)
        await self.link()
        self.assertEqual(self.git("rev-parse", "main", at=self.team), head)

    async def test_the_same_change_on_both_sides_is_not_doubled(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "A same"))})
        self.write(self.store.room("Yoshi/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " same"))
        await self.link()
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A same"})

    async def test_a_canvas_or_an_image_deleted_in_git_stays_and_a_note_goes(self):
        self.push({"V.canvas": canvas(note("a", "A")), "images/x.png": b"x", "Idea.md": "x"})
        await self.link()
        self.push({"V.canvas": None, "images/x.png": None, "Idea.md": None})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A"})
        self.assertTrue((self.root / "Yoshi/images/x.png").exists())
        self.assertFalse((self.root / "Yoshi/Idea.md").exists())

    async def test_a_version_git_broke_never_replaces_the_canvas(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        for broken in ("<<<<<<< HEAD\n", "", '{"nodes": 3}', b"\xff"):
            self.push({"V.canvas": broken, "Idea.md": str(broken)})
            with self.assertLogs("usl.knowledge.live", "WARNING"):
                report = await self.link()
            self.assertEqual((report["problem"], report["detail"]), ("canvas", "V.canvas"))
            self.pull()
            self.assertEqual(self.texts(self.laptop / "V.canvas"), {"a": "A"})
            self.assertEqual((self.root / "Yoshi/Idea.md").read_text(), str(broken))
        # Until a version that can be read.
        self.push({"V.canvas": canvas(note("a", "A repaired"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A repaired"})

    async def test_work_goes_on_while_the_git_server_is_away(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        away = self.team.with_name("away.git")
        self.team.rename(away)
        self.write(self.store.room("Yoshi/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " offline"))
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
        self.write(self.store.room("Yoshi/V.canvas"), lambda nodes: nodes["a"]["text"].insert(0, "live "))
        run = self.store.git

        async def killed(*arguments, **options):
            if arguments[0] == "write-tree":
                raise asyncio.CancelledError
            return await run(*arguments, **options)

        with patch.object(self.store, "git", killed), self.assertRaises(asyncio.CancelledError):
            await self.links.sync("Yoshi")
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
                folder = f"Yoshi {step}"
                (self.root / folder / "images").mkdir(parents=True)
                (self.root / folder / "images/photo.png").write_bytes(b"photo")
                (self.root / folder / "V.canvas").write_text(canvas(note("a", "Odoo")))
                (self.root / folder / "Plan.canvas").write_text(canvas(note("p", "Plan")))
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
        room = self.store.room("Yoshi/V.canvas")
        self.write(room, lambda nodes: nodes["a"]["text"].insert(1, " live"))
        lock = self.root / "Yoshi/.git/index.lock"
        lock.write_text("")
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link())["problem"], "other")
        os.utime(lock, (0, 0))
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertIsNone((await self.link())["problem"])
        self.assertIn("A live", self.in_git("V.canvas"))

    async def test_an_image_the_repository_ignores_still_leaves(self):
        self.push({".gitignore": "*.png\n", "V.canvas": canvas(note("a", "A"))})
        await self.link()
        room = self.store.room("Yoshi/V.canvas")
        rooms.write_atomic(self.root / "Yoshi/images/x.png", b"x")
        self.store.to_commit(room, "Yoshi/images/x.png")
        self.write(room, lambda nodes: nodes["a"]["text"].insert(1, " live"))
        self.assertIsNone((await self.link())["problem"])
        self.assertIn("images/x.png", self.in_git())
        self.assertIn("A live", self.in_git("V.canvas"))

    async def test_a_canvas_nobody_can_open_blocks_nothing_and_can_be_repaired(self):
        odd = {".trash/Old.canvas": canvas(note("a", "1")), "Folder/" * 10 + "e" * 170 + ".canvas": canvas(note("a", "1"))}
        self.push({"V.canvas": "<<<<<<< HEAD\n", "Fine.canvas": canvas(note("f", "F")), **odd})
        report = await self.link()
        self.assertEqual((report["problem"], report["detail"]), ("canvas", "V.canvas"))
        self.assertEqual(report["canvases"], ["Yoshi/Fine.canvas", "Yoshi/V.canvas"])
        # Somebody opens it in Odoo and writes a card on it.
        room = self.store.room("Yoshi/V.canvas")
        self.assertTrue(room.problem)
        self.write(room, lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("Odoo"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
        self.write(self.store.room("Yoshi/Fine.canvas"), lambda nodes: nodes["f"]["text"].insert(1, " live"))
        self.push({"Idea.md": "2", **{name: canvas(note("a", "2")) for name in odd}})
        self.assertEqual((await self.link())["problem"], "canvas")
        self.assertIn("F live", self.in_git("Fine.canvas"))
        self.assertEqual((self.root / "Yoshi/Idea.md").read_text(), "2")
        # A new service knows it too.
        self.links = Repositories(self.store)
        self.assertEqual((await self.link())["detail"], "V.canvas")
        self.pull()
        self.push({"V.canvas": canvas(note("a", "repaired"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "repaired", "o": "Odoo"})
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
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A", "b": "repaired"})

    async def test_a_note_is_always_what_git_says(self):
        self.push({"Idea.md": "zero"})
        self.push({"Idea.md": "first", "V.canvas": canvas(note("a", "A"))})
        await self.link()
        (self.laptop / "Idea.md").write_text("better")
        self.git("commit", "-qa", "--amend", "-m", "amended")
        self.git("push", "-qf", "origin", "HEAD:main")
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual((self.in_git("Idea.md"), (self.root / "Yoshi/Idea.md").read_text()), ("better", "better"))
        # Also after a branch that had it otherwise.
        self.pull()
        self.git("checkout", "-qb", "team")
        (self.laptop / "Idea.md").write_text("of the team")
        self.git("commit", "-qam", "team")
        self.git("push", "-q", "origin", "team")
        await self.link(branch="team")
        self.assertEqual((self.root / "Yoshi/Idea.md").read_text(), "of the team")
        await self.link()
        self.assertEqual((self.in_git("Idea.md"), (self.root / "Yoshi/Idea.md").read_text()), ("better", "better"))

    async def test_a_new_address_gets_the_canvases_and_nothing_else_of_the_old_one(self):
        self.push({"README.md": "wrong", "Secret/s.md": "secret", "V.canvas": canvas(note("a", "A")), "images/x.png": b"x"})
        await self.link()
        right = self.other_team({"README.md": "right"})
        self.assertIsNone((await self.link(url=right))["problem"])
        self.assertEqual(self.in_git(team=right), ["README.md", "V.canvas", "images/x.png"])
        self.assertEqual(self.in_git("README.md", right), "right")
        self.assertNotIn("Secret", self.git("log", "--name-only", "main", at=right))
        self.assertFalse((self.root / "Yoshi/Secret").exists())
        # The first history is still on this server.
        self.assertIn("Secret", self.git("log", "--all", "--name-only", at=self.root / "Yoshi"))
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
        room = self.store.room("Yoshi/V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        await self.link(deleted=["Yoshi/V.canvas"])
        self.assertIn("V.canvas", self.in_git(), "somebody still has it open")
        self.assertEqual((await self.links.report("Yoshi"))["canvases"], ["Yoshi/W.canvas"])
        room.leave(client)
        report = await self.link(deleted=["Yoshi/V.canvas"])
        self.assertEqual((report["problem"], report["canvases"]), (None, ["Yoshi/W.canvas"]))
        self.assertEqual(self.in_git(), ["W.canvas", "images/x.png"])
        # Somebody makes one with the same name in Obsidian: it is a new one, for a new service too.
        self.pull()
        self.push({"V.canvas": canvas(note("b", "B"))})
        for _again in range(2):
            self.links = Repositories(self.store)
            self.links.load()
            report = await self.link(deleted=["Yoshi/V.canvas"])
            self.assertEqual(report["canvases"], ["Yoshi/V.canvas", "Yoshi/W.canvas"])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"b": "B"})
        self.assertEqual({node["id"] for node in c.export(self.store.room("Yoshi/V.canvas").doc)["nodes"]}, {"b"})
        # Odoo shows it again, then deletes it again.
        await self.link()
        self.store.rooms.clear()
        await self.link(deleted=["Yoshi/V.canvas"])
        self.assertEqual(self.in_git(), ["W.canvas", "images/x.png"])

    async def test_a_canvas_deleted_in_odoo_and_changed_in_git_stays(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "A in Obsidian"))})
        for _again in range(2):
            self.assertEqual((await self.link(deleted=["Yoshi/V.canvas"]))["canvases"], ["Yoshi/V.canvas"])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A in Obsidian"})
        self.assertEqual(self.in_git(), ["V.canvas"])

    async def test_a_canvas_made_here_while_the_same_name_comes_from_git(self):
        self.push({"Idea.md": "1"})
        await self.link()
        self.push({"V.canvas": canvas(note("a", "Obsidian"))})
        run = self.store.git

        async def meanwhile(*arguments, **options):
            if arguments[0] == "checkout-index":
                room = self.store.room("Yoshi/V.canvas")
                self.write(room, lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("Odoo"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
                room.save()
            return await run(*arguments, **options)

        with patch.object(self.store, "git", meanwhile):
            await self.link()
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "Obsidian", "o": "Odoo"})
        self.assertIsNone((await self.link())["problem"])
        self.assertIn("Odoo", self.in_git("V.canvas"))

    async def test_an_image_follows_the_side_that_changed_it(self):
        self.push({"images/x.png": b"1", "images/y.png": b"1", "images/z.png": b"1"})
        await self.link()
        self.push({"images/x.png": b"2 Git", "images/y.png": b"2 Git", "images/z.png": None})
        rooms.write_atomic(self.root / "Yoshi/images/y.png", b"2 Odoo")
        self.assertIsNone((await self.link())["problem"])
        for name, content in {"x": "2 Git", "y": "2 Odoo", "z": "1"}.items():
            self.assertEqual((self.in_git(f"images/{name}.png"), (self.root / f"Yoshi/images/{name}.png").read_text()), (content, content))

    async def test_a_stop_before_the_files_are_in_place(self):
        self.push({"V.canvas": canvas(note("a", "A")), "Idea.md": "1"})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        self.assertFalse((self.root / "Yoshi/V.canvas").exists())
        self.links = Repositories(self.store)
        self.push({"V.canvas": canvas(note("a", "A and more"))})
        self.assertIsNone((await self.link())["problem"])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A and more"})
        self.assertEqual((self.root / "Yoshi/Idea.md").read_text(), "1")
        self.assertEqual(self.in_git(), ["Idea.md", "V.canvas"])

    async def test_a_repository_removed_after_a_stop_is_complete(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        with self.failing("checkout-index"), self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.link()
        await self.links.follow([])
        self.assertEqual(self.texts(self.root / "Yoshi/V.canvas"), {"a": "A"})
        self.write(self.store.room("Yoshi/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
        self.store.room("Yoshi/V.canvas").save()
        await self.store.commit("Yoshi/V.canvas")
        self.assertIn("A live", await self.store.git("show", "HEAD:V.canvas", at="Yoshi"))

    async def test_a_canvas_made_here_after_a_stop_keeps_what_came_from_git(self):
        for number, command in enumerate(("checkout-index", "config")):
            name = f"V{number}.canvas"
            number and self.pull()
            self.push({name: canvas(note("a", "Git"))})
            with self.failing(command), self.assertLogs("usl.knowledge.live", "WARNING"):
                await self.link()
            room = self.store.room(f"Yoshi/{name}")
            self.write(room, lambda nodes: nodes.update({"o": c.Map({"type": "text", "text": c.Text("Odoo"), "pos": [0, 0], "size": [9, 9], "ord": 1})}))
            room.save()
            await self.store.commit(f"Yoshi/{name}")
            self.assertIsNone((await self.link())["problem"])
            self.assertEqual(self.texts(self.root / f"Yoshi/{name}"), {"a": "Git", "o": "Odoo"}, command)
            self.assertIn("Odoo", self.in_git(name))

    async def test_a_push_in_between_is_taken_in_at_once(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        self.write(self.store.room("Yoshi/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " live"))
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
        first = self.links.start("Yoshi")
        self.assertIs(self.links.start("Yoshi"), first)
        self.assertEqual(self.links.next["Yoshi"], 0, "once more after it")
        await first
        self.assertIsNot(self.links.start("Yoshi"), first)
        await self.links.running["Yoshi"]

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
        self.assertFalse((self.root / "Yoshi/V.canvas").is_symlink())

    async def test_what_a_person_must_settle_has_its_own_name(self):
        self.push({"V.canvas": canvas()})
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            self.assertEqual((await self.link(branch="other"))["problem"], "branch")
        for folder in ("../out", ".git", "a/b", ""):
            with self.assertRaises(ValueError):
                await self.link(folder)
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            report = await self.link(url="ext::sh -c touch% /tmp/no")
        self.assertEqual((report["problem"], report["detail"]), ("other", "fatal: transport 'ext' not allowed"))
        changed = "@@@@\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n@@@@\nHost key verification failed.\n"
        self.assertEqual(problem_of(RuntimeError(changed)), "host")

    async def test_the_list_is_kept_and_what_is_written_leaves_by_itself(self):
        self.push({"V.canvas": canvas(note("a", "A"))})
        await self.link()
        again = Repositories(self.store)
        again.load()
        self.assertEqual(again.links, self.links.links)
        again.next = {folder: float("inf") for folder in again.links}
        self.write(self.store.room("Yoshi/V.canvas"), lambda nodes: nodes["a"]["text"].insert(1, " new"))
        self.store.rooms["Yoshi/V.canvas"].save()
        await self.store.commit("Yoshi/V.canvas")
        self.assertEqual(again.next["Yoshi"], 0)
        await again.start("Yoshi")
        self.pull()
        self.assertEqual(self.texts(self.laptop / "V.canvas"), {"a": "A new"})
        self.assertIn("Anna", self.git("log", "--format=%an"))


if __name__ == "__main__":
    unittest.main()
