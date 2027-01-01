import asyncio
import errno
import json
import os
import resource
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from pycrdt import Doc, Map, Text, YMessageType, create_sync_message, create_update_message, handle_sync_message

import canvas_doc as c
import history
import rooms
from test_canvas_doc import SAMPLE
from test_note_doc import CORPUS

ANNA = {"name": "Anna", "login": "anna@example.com"}
BOB = {"name": "Bob", "login": "bob@example.com"}


def live(nodes):
    nodes["live"] = Map({"type": "text", "text": Text("live"), "pos": [0, 0], "size": [9, 9], "ord": 9})


class Page:
    """A note open in a browser. What is typed while `room` is None waits on the device."""

    def __init__(self, room, user=ANNA):
        self.doc, self.user, self.room = Doc(), user, None
        self.text = self.doc.get("text", type=Text)
        self.said = []
        self.open(room)

    def open(self, room, *, can_write=True):
        self.room, self.client = room, rooms.Client(None, self.user, can_write=can_write)
        room.join(self.client)
        self.read()
        room.receive(self.client, create_sync_message(self.doc))
        self.read()

    def cut(self):
        self.room.leave(self.client)
        self.room = None

    def read(self):
        while not self.client.queue.empty():
            message = self.client.queue.get_nowait()
            if isinstance(message, int):
                self.code = message
            elif message[:1] == bytes([rooms.MESSAGE_JSON]):
                self.said.append(json.loads(message[1:]))
            elif message[:1] == bytes([YMessageType.SYNC]) and (reply := handle_sync_message(message[1:], self.doc)):
                self.room.receive(self.client, reply)

    def type(self, wrote, after=""):
        """Write something after some words that are there, or at the start."""
        before, said = self.doc.get_state(), str(self.text)
        self.text.insert(len(said[: said.index(after) + len(after)].encode()), wrote)
        if self.room:
            self.room.receive(self.client, create_update_message(self.doc.get_update(before)))

    def closed(self):
        self.read()
        return self.code

    def problem(self):
        self.read()
        return [said["problem"] for said in self.said if said["type"] == "status"][-1]

    def __str__(self):
        self.read()
        return str(self.text)


class RoomTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.state = Path(folder.name, "vault"), Path(folder.name, "state")
        self.root.mkdir()
        environment = {"HOME": folder.name, "PATH": os.environ["PATH"]}
        for args in (["init", "-q"], ["config", "user.name", "Service"], ["config", "user.email", "service@example.com"]):
            subprocess.run(["git", "-C", self.root, *args], check=True, env=environment)
        (self.root / "V.canvas").write_text(SAMPLE, "utf-8")
        self.store = rooms.Store(self.root, self.state)

    def replica(self, room):
        doc = Doc()
        doc.apply_update(room.doc.get_update())
        return doc

    def edit(self, room, client, change):
        doc = self.replica(room)
        before = doc.get_state()
        change(*c.roots(doc)[: change.__code__.co_argcount - len(change.__defaults__ or ())])
        room.receive(client, create_update_message(doc.get_update(before)))

    def file(self):
        return {n["id"]: n for n in json.loads((self.root / "V.canvas").read_text("utf-8"))["nodes"]}

    async def test_two_people_then_one_commit_naming_both(self):
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        room.join(anna)
        room.join(bob)
        self.edit(room, anna, lambda nodes: nodes["n2"]["text"].insert(0, "A "))
        self.edit(room, bob, lambda nodes: nodes["n2"].update({"color": "3"}))
        room.save()
        self.assertEqual((self.file()["n2"]["text"], self.file()["n2"]["color"]), ("A Été 👋 plan", "3"))
        await self.store.commit("V.canvas")
        log = await self.store.git("log", "--format=%an|%b")
        self.assertIn("Anna|", log)
        self.assertIn("Co-authored-by: Bob", log)

    async def test_every_version_of_the_file_reaches_git(self):
        def committed(name="V.canvas"):
            return self.store.git("show", f"HEAD:{name}")

        room = self.store.room("V.canvas")
        outside = json.loads(SAMPLE)
        outside["nodes"][3]["text"] = "written in Obsidian"
        (self.root / "V.canvas").write_text(json.dumps(outside), "utf-8")
        room.read_outside_edits()
        await self.store.commit("V.canvas")
        self.assertIn("written in Obsidian", await committed())

        self.edit(room, rooms.Client(None, ANNA, can_write=True), lambda nodes: nodes["n2"]["text"].insert(0, "just before a crash "))
        room.save()
        for name, content in {"Été/images/new.png": b"png", "Été/images/staged.png": b"png", "Été/private.txt": b"mine"}.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(content)
        await self.store.git("add", "Été/images/staged.png")
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        await self.store.commit("")
        self.assertIn("just before a crash", await committed())
        self.assertEqual([await committed(f"Été/images/{name}.png") for name in ("new", "staged")], ["png", "png"])
        self.assertIn("Été/private.txt", await self.store.git("ls-files", "-z", "--others"))
        await self.store.prepare()
        self.assertFalse(self.store.pending)

    async def test_the_earlier_versions_of_a_canvas(self):
        await self.store.prepare()
        await self.store.commit("")
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        self.assertEqual(await self.store.versions("V.canvas"), {"versions": [], "more": False}, "it only says what it says now")
        self.edit(room, anna, lambda nodes: nodes["n2"]["text"].insert(0, "first "))
        room.receive(bob, rooms.create_update_message(self.replica(room).get_update()))
        await self.store.versions("V.canvas")
        self.edit(room, bob, lambda nodes: nodes["n2"]["text"].insert(0, "second "))
        self.edit(room, anna, lambda nodes: nodes["n2"].update({"color": "3"}))
        await self.store.versions("V.canvas")
        self.edit(room, anna, lambda nodes: nodes["n2"]["text"].insert(0, "third, not saved yet "))
        found = (await self.store.versions("V.canvas"))["versions"]
        with patch.object(rooms, "VERSIONS", 1):
            pages = [await self.store.versions("V.canvas", skip) for skip in range(3)]
        self.assertEqual([version for page in pages for version in page["versions"]], found)
        self.assertEqual([page["more"] for page in pages], [True, True, False])
        self.assertEqual([version["by"] for version in found], [["Bob", "Anna"], ["Anna"], []])
        texts = []
        for version in found:
            said = await self.store.version("V.canvas", version["id"])
            texts.append(next(node["text"] for node in said["nodes"] if node["id"] == "n2"))
        self.assertEqual(texts, ["second first Été 👋 plan", "first Été 👋 plan", "Été 👋 plan"])
        self.assertAlmostEqual(found[0]["at"], time.time(), delta=60)
        for path, version in (("W.canvas", found[0]["id"]), ("V.canvas", "HEAD"), ("V.canvas", "0" * 40)):
            with self.assertRaises(ValueError):
                await self.store.version(path, version)

    async def test_what_a_restored_version_replaces_is_a_version_too(self):
        await self.store.prepare()
        await self.store.commit("")
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        self.edit(room, bob, lambda nodes: nodes["n2"]["text"].insert(0, "Bob wrote this a moment ago. "))
        async with self.store.git_lock:
            # A commit takes its time meanwhile, and people go on.
            room.receive(anna, rooms.json_message({"type": "replacing"}))
            self.edit(room, anna, lambda nodes: nodes["n2"]["text"].clear())
            self.assertFalse(room.save())
            self.assertIn("a moment ago", room.file.read_text("utf-8"))
            self.assertIsNotNone(room.dirty_since, "nothing is confirmed before it is on the disk")
        [version, _] = (await self.store.versions("V.canvas"))["versions"]
        self.assertEqual(version["by"], ["Bob"])
        self.assertIn("a moment ago", json.dumps(await self.store.version("V.canvas", version["id"])))
        self.assertNotIn("a moment ago", room.file.read_text("utf-8"))

    async def test_what_a_restored_version_replaces_survives_a_failure_of_git(self):
        await self.store.prepare()
        await self.store.commit("")
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        self.edit(room, bob, lambda nodes: nodes["n2"]["text"].insert(0, "Bob wrote this a moment ago. "))
        git, fails = self.store.git, [True]

        async def failing(*arguments, **options):
            if arguments[0] == "commit" and fails.pop(0):
                fails.append(False)
                raise rooms.GitError(128, "no space left")
            return await git(*arguments, **options)

        with patch.object(self.store, "git", failing), self.assertLogs("usl.knowledge.live"):
            room.receive(anna, rooms.json_message({"type": "replacing"}))
            self.edit(room, anna, lambda nodes: nodes["n2"]["text"].clear())
            await room.keeping
        self.assertTrue(room.save())
        [version, _] = (await self.store.versions("V.canvas"))["versions"]
        self.assertIn("a moment ago", json.dumps(await self.store.version("V.canvas", version["id"])))

    async def test_reader_cannot_write(self):
        room = self.store.room("V.canvas")
        self.edit(room, rooms.Client(None, BOB, can_write=False), lambda nodes: nodes["n2"].update({"color": "3"}))
        self.assertNotEqual(c.export(room.doc)["nodes"][3]["color"], "3")

    async def test_edit_in_obsidian_while_the_canvas_is_open(self):
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "live "))
        outside = json.loads(SAMPLE)
        outside["nodes"][3]["text"] += " obsidian"
        outside["nodes"][3]["x"] = -999
        (self.root / "V.canvas").write_text(c.serialize(outside), "utf-8")
        room.read_outside_edits()
        self.assertEqual(self.file()["n2"]["text"], "live Été 👋 plan obsidian")
        self.assertEqual(self.file()["n2"]["x"], -999)
        outside = json.loads((self.root / "V.canvas").read_text("utf-8"))
        outside["nodes"][3]["text"] += " again"
        (self.root / "V.canvas").write_text(c.serialize(outside), "utf-8")
        room.read_outside_edits()
        self.assertEqual(self.file()["n2"]["text"], "live Été 👋 plan obsidian again")

    async def test_edit_in_obsidian_while_the_service_was_down(self):
        room = self.store.room("V.canvas")
        room.save()
        epoch = room.epoch
        outside = json.loads(SAMPLE)
        del outside["nodes"][4]
        (self.root / "V.canvas").write_text(c.serialize(outside), "utf-8")
        restarted = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertEqual(restarted.epoch, epoch)
        self.assertNotIn("n3", {n["id"] for n in c.export(restarted.doc)["nodes"]})

    def disk(self):
        """Every file of the canvases and of their state, journals included."""
        return {str(file): file.read_bytes() for top in (self.root, self.state) for file in sorted(top.rglob("*")) if file.is_file() and ".git" not in file.parts}

    def opened(self, path="V.canvas"):
        """What the next visit shows, from what is on the disk: a service that starts again."""
        room = rooms.Store(self.root, self.state).room(path)
        return c.export(room.doc, room.base)

    async def test_a_reading_finds_what_the_next_visit_opens_and_changes_nothing(self):
        before = self.disk()
        read, problem = self.store.peek("V.canvas")
        self.assertEqual((self.disk(), self.store.rooms, problem), (before, {}, None))
        self.assertEqual(read, self.opened())
        # People write, and nothing is saved yet.
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        self.edit(room, client, lambda nodes: (nodes["n2"]["text"].insert(0, "one "), live(nodes)))
        before, state = self.disk(), room.doc.get_update()
        read, _problem = self.store.peek("V.canvas")
        self.assertEqual((self.disk(), room.doc.get_update()), (before, state))
        self.assertEqual(({n["id"]: n.get("text") for n in read["nodes"]}["live"], len(read["nodes"])), ("live", 6))
        # The service stops before it saves, with a change cut in two. Obsidian moves a card meanwhile.
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "two "))
        with room.journal.path.open("ab") as file:
            file.write(b"cut by the crash")
        outside = json.loads(SAMPLE)
        outside["nodes"][4]["x"] = -999
        (self.root / "V.canvas").write_text(c.serialize(outside), "utf-8")
        restarted = rooms.Store(self.root, self.state)
        before = self.disk()
        read, _problem = restarted.peek("V.canvas")
        self.assertEqual((self.disk(), restarted.rooms), (before, {}))
        cards = {n["id"]: n for n in read["nodes"]}
        self.assertEqual((cards["n2"]["text"], cards["n3"]["x"], cards["live"]["text"]), ("two one Été 👋 plan", -999, "live"))
        self.assertEqual(read, self.opened())

    async def test_a_reading_of_a_canvas_that_is_new_or_unreadable(self):
        self.assertEqual(self.store.peek("Studio/New.canvas"), ({"nodes": [], "edges": []}, None))
        self.assertFalse((self.root / "Studio").exists())
        # Its document says what people wrote on it before: that is what they see, with the notice.
        (self.root / "Odd.canvas").write_text(SAMPLE, "utf-8")
        self.store.room("Odd.canvas").save()
        self.store.rooms.clear()
        (self.root / "Odd.canvas").write_text('{"nodes": "none"}', "utf-8")
        before = self.disk()
        read, problem = self.store.peek("Odd.canvas")
        self.assertEqual((len(read["nodes"]), problem), (5, "unreadable"))
        self.assertEqual(self.disk(), before)
        for path in ("../V.canvas", ".trash/V.canvas", "V.png"):
            with self.assertRaises(ValueError):
                self.store.peek(path)

    async def test_a_file_that_no_canvas_can_show_reads_as_its_pages_are_told(self):
        (self.root / "Odd.canvas").write_text('{"nodes": "none"}', "utf-8")
        empty = ({"nodes": [], "edges": []}, "unreadable")
        # Before any visit.
        before = self.disk()
        self.assertEqual(self.store.peek("Odd.canvas"), empty)
        self.assertEqual(self.disk(), before)
        # A page has it open, and is told that its file cannot be read.
        room = self.store.room("Odd.canvas")
        page = rooms.Client(None, ANNA, can_write=True)
        room.join(page)
        told = [json.loads(message[1:]) for message in page.queue._queue if message[:1] == bytes([rooms.MESSAGE_JSON])]
        self.assertEqual([said["problem"] for said in told if said["type"] == "status"], ["unreadable"])
        self.assertEqual(self.store.peek("Odd.canvas"), empty)
        # The page left, and the document was closed.
        room.leave(page)
        self.store.rooms.clear()
        before = self.disk()
        self.assertEqual(self.store.peek("Odd.canvas"), empty)
        self.assertEqual(self.disk(), before)
        # Once the file is repaired, nothing is said of it any more.
        (self.root / "Odd.canvas").write_text(SAMPLE, "utf-8")
        read, problem = self.store.peek("Odd.canvas")
        self.assertEqual((len(read["nodes"]), problem), (5, None))

    async def test_offline_work_finds_the_same_history_before_any_edit(self):
        epoch = self.store.room("V.canvas").epoch
        self.assertEqual(rooms.Store(self.root, self.state).room("V.canvas").epoch, epoch)
        epoch = self.store.room("New.canvas").epoch
        self.assertEqual(rooms.Store(self.root, self.state).room("New.canvas").epoch, epoch)

    async def test_a_failed_commit_waits_then_succeeds(self):
        room = self.store.room("V.canvas")
        self.edit(room, rooms.Client(None, ANNA, can_write=True), lambda nodes: nodes["n2"].update({"color": "3"}))
        room.save()
        self.store.pending["V.canvas"]["since"] -= rooms.COMMIT_MAX
        lock = self.root / ".git/index.lock"
        lock.touch()
        before = time.monotonic()
        with self.assertLogs("usl.knowledge.live", "ERROR"):
            await self.store.commit("V.canvas")
        entry = self.store.pending["V.canvas"]
        self.assertGreaterEqual(min(entry["since"], entry["last"]), before)
        os.utime(lock, (0, 0))
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            await self.store.commit("V.canvas")
        self.assertIn("Anna", await self.store.git("log", "--format=%an"))
        self.assertFalse(self.store.pending)

    def said(self, client):
        """What the service told this editor, as JSON."""
        found = []
        while not client.queue.empty():
            message = client.queue.get_nowait()
            if message[:1] == bytes([rooms.MESSAGE_JSON]):
                found.append(json.loads(message[1:]))
        return found

    async def test_a_change_is_confirmed_only_once_it_is_on_the_disk(self):
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        room.join(anna)
        room.join(bob)
        self.said(anna), self.said(bob)
        for color in "34":
            self.edit(room, anna, lambda nodes, color=color: nodes["n2"].update({"color": color}))
        self.assertFalse([said for said in self.said(anna) if said["type"] == "status"])
        room.save()
        self.assertEqual(self.file()["n2"]["color"], "4")
        self.assertEqual([said["got"] for said in (*self.said(anna), *self.said(bob))], [2, 0])
        # Sent again after a reconnection: nothing changes, and it is confirmed.
        room.receive(anna, create_update_message(room.doc.get_update()))
        self.assertEqual([said["got"] for said in self.said(anna)], [3])

    async def test_a_crash_loses_nothing_that_was_received(self):
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "one "))
        room.save()
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "two "))
        with room.journal.path.open("ab") as file:
            file.write(b"cut by the crash")
        restarted = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertEqual(self.file()["n2"]["text"], "two one Été 👋 plan")
        self.edit(restarted, client, lambda nodes: nodes["n2"]["text"].insert(0, "three "))
        again = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertEqual((again.epoch, self.file()["n2"]["text"]), (room.epoch, "three two one Été 👋 plan"))

    def full_disk(self, room=0):
        """Refuse files that grow beyond this size, as a full disk does."""
        previous = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        limits = resource.getrlimit(resource.RLIMIT_FSIZE)

        def free():
            resource.setrlimit(resource.RLIMIT_FSIZE, limits)
            signal.signal(signal.SIGXFSZ, previous)

        resource.setrlimit(resource.RLIMIT_FSIZE, (room, limits[1]))
        return free

    async def test_a_full_disk_loses_nothing_and_locks_no_canvas(self):
        room = self.store.room("V.canvas")
        anna = rooms.Client(None, ANNA, can_write=True)
        room.join(anna)
        self.edit(room, anna, lambda nodes: nodes["n2"]["text"].insert(0, "one "))
        room.save()
        self.said(anna)
        size = room.journal.size()
        free = self.full_disk(size + 40)
        try:
            self.edit(room, anna, lambda nodes: nodes["n2"]["text"].insert(0, "two " * 100))
            self.assertEqual(room.journal.size(), size)
            saving = asyncio.create_task(self.store.run())
            with self.assertLogs("usl.knowledge.live", "ERROR") as logs:
                await asyncio.sleep(2.5)
            saving.cancel()
            self.assertEqual(len(logs.output), 1, "tries again and again")
            self.assertFalse([file.name for file in (*self.root.glob(".V*"), *self.state.glob(".V*"))])
            self.assertFalse(self.said(anna), "confirmed a change that is not on the disk")
            with self.assertLogs("usl.knowledge.live", "ERROR"):
                opened = rooms.Store(self.root, self.state).room("V.canvas")
            self.assertIn("one Été", str(c.roots(opened.doc)[0]["n2"]["text"]))
        finally:
            free()
        moment = time.time()
        self.edit(room, anna, lambda nodes: nodes["n2"].update({"color": "3"}))
        room.save()
        self.assertEqual([said["got"] for said in self.said(anna)], [3])
        self.assertTrue(self.file()["n2"]["text"].startswith("two two"))
        self.assertGreater(time.time(), moment)
        self.assertEqual(history.at(self.state, "V.canvas", time.time()), c.export(room.doc))
        self.assertEqual(c.export(rooms.Store(self.root, self.state).room("V.canvas").doc), c.export(room.doc))

    async def test_an_unreadable_file_on_a_full_disk_confirms_nothing(self):
        room = self.store.room("V.canvas")
        anna = rooms.Client(None, ANNA, can_write=True)
        room.join(anna)
        room.save()
        self.said(anna)
        (self.root / "V.canvas").write_text("<<<<<<< conflict", "utf-8")
        free = self.full_disk(room.journal.size())
        try:
            self.edit(room, anna, lambda nodes: nodes["n2"]["text"].insert(0, "kept "))
            for _attempt in range(2):
                with self.assertRaises(OSError):
                    room.save()
            self.assertFalse(self.said(anna), "confirmed a change that is not on the disk")
        finally:
            free()
        room.save()
        self.assertEqual([said["got"] for said in self.said(anna)], [1])
        again = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertIn("kept ", str(c.roots(again.doc)[0]["n2"]["text"]))

    async def test_a_damaged_journal_is_set_aside(self):
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "one "))
        room.save()
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "two "))
        room.journal.add(b"\xff" * 30)
        room.journal.add(b"\xff" * 30)
        with self.assertLogs("usl.knowledge.live", "ERROR"):
            again = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertEqual((again.epoch, self.file()["n2"]["text"]), (room.epoch, "two one Été 👋 plan"))
        self.assertEqual(len(list((self.state / "journal").glob("*.unreadable-*"))), 1)
        self.assertEqual(history.at(self.state, "V.canvas", time.time()), c.export(again.doc))

    async def test_changes_of_a_new_month_are_replayed(self):
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        room.save()
        room.journal.path = room.journal.path.with_name("V.canvas.9998-01")
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "one "))
        rooms.Store(self.root, self.state).room("V.canvas")
        self.assertEqual(self.file()["n2"]["text"], "one Été 👋 plan")

    async def test_two_canvases_never_share_a_state(self):
        for folder in ("Ops", "Ops_"):
            (self.root / folder).mkdir()
        private = self.store.room("Ops/_Plan.canvas")
        c.fill(private.doc, json.loads(SAMPLE))
        private.save()
        self.assertFalse(c.export(self.store.room("Ops_/Plan.canvas").doc)["nodes"])

    async def test_a_damaged_state_starts_again_from_the_file(self):
        epoch = self.store.room("V.canvas").epoch
        state = self.state / "V.canvas.state"
        state.write_bytes(state.read_bytes()[:-40])
        with self.assertLogs("usl.knowledge.live", "ERROR"):
            room = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertNotEqual(room.epoch, epoch)
        self.assertEqual(c.export(room.doc), json.loads(SAMPLE))
        self.assertTrue(list(self.state.glob("V.canvas.state.unreadable-*")))

    async def test_a_missing_or_empty_file_deletes_no_card(self):
        room = self.store.room("V.canvas")
        for damage in (lambda file: file.unlink(), lambda file: file.write_text("")):
            damage(self.root / "V.canvas")
            with self.assertLogs("usl.knowledge.live", "WARNING"):
                room.read_outside_edits()
            self.assertTrue(room.save_due())
            room.save()
            self.assertEqual(json.loads((self.root / "V.canvas").read_text("utf-8")), json.loads(SAMPLE))
            damage(self.root / "V.canvas")
            with self.assertLogs("usl.knowledge.live", "WARNING"):
                self.store = rooms.Store(self.root, self.state)
                room = self.store.room("V.canvas")
            self.assertEqual(json.loads((self.root / "V.canvas").read_text("utf-8")), json.loads(SAMPLE))

    async def test_a_card_deleted_while_someone_changes_it_comes_back(self):
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        cards = {node["id"]: node for node in c.export(room.doc)["nodes"]}

        def delete(seen):
            deleting = {"type": "deleting", "cards": {"n2": [seen]}}
            room.receive(anna, rooms.json_message(deleting))
            self.edit(room, anna, lambda nodes, edges: (nodes["n2"].update({c.GONE: "1"}), edges["e1"].update({c.GONE: "1"})))

        self.edit(room, bob, lambda nodes: nodes["n2"]["text"].insert(0, "Bob: "))
        delete(cards["n2"])
        after = {node["id"]: node for node in c.export(room.doc)["nodes"]}
        self.assertEqual(after["n2"], {**cards["n2"], "text": "Bob: Été 👋 plan"})
        self.edit(room, bob, lambda nodes: nodes["n2"].update({"pos": [5, 5]}))
        delete(after["n2"])
        self.assertNotIn("n2", {node["id"] for node in c.export(room.doc)["nodes"]})
        # An arrow this person never received holds its card.
        self.edit(room, bob, lambda nodes: nodes["n2"].pop(c.GONE))
        self.edit(room, bob, lambda _nodes, edges: edges.update({"new": Map({"fromNode": "n1", "toNode": "n2"})}))
        delete(after["n2"])
        self.assertIn("new", {edge["id"] for edge in c.export(room.doc)["edges"]})

    async def test_an_arrow_deleted_while_someone_ties_it_to_another_card_stays(self):
        room = self.store.room("V.canvas")
        anna, bob = rooms.Client(None, ANNA, can_write=True), rooms.Client(None, BOB, can_write=True)
        read = {"fromNode": "n2", "toNode": "n1"}
        for seen, toward, stays in ((read, "n1", False), (read, "n3", True), ({}, "n3", False)):
            self.edit(room, bob, lambda _nodes, edges, toward=toward: edges.update({"e1": Map({"fromNode": "n2", "toNode": toward})}))
            room.receive(anna, rooms.json_message({"type": "deleting", "cards": {"e1": [seen]}}))
            self.edit(room, anna, lambda _nodes, edges: edges["e1"].update({c.GONE: "1"}))
            self.assertEqual("e1" in {edge["id"] for edge in c.export(room.doc)["edges"]}, stays, seen)
        for cards in ({"e1": [5]}, {"e1": 5}, [1]):
            with self.assertRaises((AttributeError, TypeError)):
                room.receive(anna, rooms.json_message({"type": "deleting", "cards": cards}))
            self.assertEqual(anna.deleting, {})

    async def test_an_arrow_deleted_in_a_file_and_labelled_live_stays(self):
        arrow = json.loads(SAMPLE)["edges"][0]
        both = (arrow["id"], arrow["toNode"])
        for number, (lost, label) in enumerate([(both[:1], "because"), (both[1:], "because"), (both, "because"), (both[1:], None)]):
            name = f"A{number}.canvas"
            (self.root / name).write_text(SAMPLE, "utf-8")
            room = self.store.room(name)
            room.save()
            if label:
                c.roots(room.doc)[1][arrow["id"]]["label"] = label
            outside = json.loads(SAMPLE)
            for kind in ("nodes", "edges"):
                outside[kind] = [item for item in outside[kind] if item["id"] not in lost]
            (self.root / name).write_text(c.serialize(outside), "utf-8")
            room.read_outside_edits()
            after = json.loads((self.root / name).read_text("utf-8"))
            # A file that lost a card and forgot its arrow did delete the card.
            self.assertEqual([edge["label"] for edge in after["edges"]], [label] if label else [], lost)

    async def test_a_card_deleted_in_a_file_and_changed_live_stays(self):
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "live "))
        outside = json.loads(SAMPLE)
        outside["nodes"] = [node for node in outside["nodes"] if node["id"] != "n2"]
        (self.root / "V.canvas").write_text(c.serialize(outside), "utf-8")
        room.read_outside_edits()
        self.assertEqual(self.file()["n2"]["text"], "live Été 👋 plan")
        # The other way round: deleted live, changed in the file.
        outside = json.loads((self.root / "V.canvas").read_text("utf-8"))
        self.edit(room, client, lambda nodes: nodes["n2"].update({c.GONE: "1"}))
        next(node for node in outside["nodes"] if node["id"] == "n2")["text"] += " file"
        (self.root / "V.canvas").write_text(c.serialize(outside), "utf-8")
        room.read_outside_edits()
        self.assertEqual(self.file()["n2"]["text"], "live Été 👋 plan file")

    async def test_the_journal_shows_the_canvas_at_any_moment(self):
        room = self.store.room("V.canvas")
        client = rooms.Client(None, ANNA, can_write=True)
        self.edit(room, client, lambda nodes: nodes["n2"]["text"].insert(0, "gone in a second "))
        moment = time.time()
        self.edit(room, client, lambda nodes: nodes["n2"].update({c.GONE: "1"}))
        room.save()
        (self.root / "V.canvas").write_text(c.serialize(json.loads(SAMPLE)), "utf-8")
        self.store = rooms.Store(self.root, self.state)
        self.edit(self.store.room("V.canvas"), client, lambda nodes: nodes["n2"].update({"color": "3"}))
        then = {node["id"]: node for node in history.at(self.state, "V.canvas", moment)["nodes"]}
        self.assertEqual(then["n2"]["text"], "gone in a second Été 👋 plan")
        self.assertEqual(history.at(self.state, "V.canvas", time.time()), c.export(self.store.room("V.canvas").doc))

    async def test_a_canvas_that_was_never_written_needs_no_commit(self):
        room = self.store.room("New.canvas")
        self.store.to_commit(room)
        with self.assertNoLogs("usl.knowledge.live"):
            await self.store.commit("New.canvas")
        self.assertFalse(self.store.pending)

    async def test_a_visit_alone_makes_no_file_and_no_commit(self):
        """Odoo makes the plan of a project as soon as somebody opens it."""
        for _visit in range(2):
            room = self.store.room("Studio/Plan.canvas")
            client = rooms.Client(None, ANNA, can_write=True)
            room.join(client)
            room.receive(client, create_sync_message(self.replica(room)))
            self.assertFalse(room.save_due())
            room.leave(client)
            room.save()
            self.store.to_commit(room)
            await self.store.commit("Studio/Plan.canvas")
            # The service starts again in between.
            self.store = rooms.Store(self.root, self.state)
        self.assertEqual({file.name for file in self.root.iterdir()}, {".git", "V.canvas"})
        self.assertFalse(await self.store.git("log", "--all", "--format=%s"))

    async def test_unreadable_file_is_never_overwritten(self):
        room = self.store.room("V.canvas")
        (self.root / "V.canvas").write_text("<<<<<<< conflict", "utf-8")
        client = rooms.Client(None, ANNA, can_write=True)
        self.edit(room, client, lambda nodes: nodes["n2"].update({"color": "3"}))
        self.assertFalse(room.save())
        self.assertEqual((self.root / "V.canvas").read_text("utf-8"), "<<<<<<< conflict")
        # The edit is safe all the same, and a restart does not need the file.
        room = rooms.Store(self.root, self.state).room("V.canvas")
        self.assertTrue(room.problem)
        self.assertEqual((self.root / "V.canvas").read_text("utf-8"), "<<<<<<< conflict")
        (self.root / "V.canvas").write_text(SAMPLE, "utf-8")
        room.save()
        self.assertEqual(self.file()["n2"]["color"], "3")

    async def test_a_file_with_one_odd_value_is_never_overwritten(self):
        room = self.store.room("V.canvas")
        room.save()
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        before = c.export(room.doc)
        for odd in ({"text": 5}, {"x": "left"}, {"width": None}, {"y": float("nan")}):
            with self.subTest(odd=odd):
                outside = json.loads(SAMPLE)
                outside["nodes"].append({"id": "o", "type": "text", "text": "o", "x": 0, "y": 0, "width": 9, "height": 9, **odd})
                outside["nodes"][0]["label"] = "written elsewhere"
                (self.root / "V.canvas").write_text(json.dumps(outside))
                with self.assertLogs("usl.knowledge.live"):
                    room.read_outside_edits()
                self.edit(room, client, live)
                self.assertFalse(room.save())
                self.assertIn("written elsewhere", (self.root / "V.canvas").read_text("utf-8"))
                self.assertNotIn("o", {node["id"] for node in c.export(room.doc)["nodes"]})
        # Repaired: both sides are there.
        outside["nodes"][-1].update(text="o", x=0, y=0, width=9)
        (self.root / "V.canvas").write_text(json.dumps(outside))
        room.save()
        self.assertEqual(self.file().keys(), {node["id"] for node in before["nodes"]} | {"o", "live"})
        self.assertIn("written elsewhere", [node.get("label") for node in self.file().values()])

    async def test_a_file_saved_elsewhere_during_a_write_is_merged(self):
        room = self.store.room("V.canvas")
        room.save()
        client = rooms.Client(None, ANNA, can_write=True)
        room.join(client)
        self.edit(room, client, live)
        fsync, done = os.fsync, []

        def slow(descriptor):
            if not done:
                done.append(outside := json.loads((self.root / "V.canvas").read_text("utf-8")))
                outside["nodes"].append({"id": "o", "type": "text", "text": "elsewhere", "x": 0, "y": 0, "width": 9, "height": 9})
                (self.root / "V.canvas").write_text(json.dumps(outside))
            return fsync(descriptor)

        with patch.object(rooms.os, "fsync", slow):
            room.save()
        self.assertLessEqual({"o", "live"}, self.file().keys())
        self.assertIsNone(room.dirty_since)

    async def test_a_damaged_git_index_stops_nobody(self):
        await self.store.git("add", ".")
        whole = (self.root / ".git" / "index").read_bytes()
        for damaged in (b"", whole[:40], whole[:-1]):
            with self.subTest(size=len(damaged)):
                (self.root / ".git" / "index").write_bytes(damaged)
                (self.root / ".git" / "index.lock").touch()
                (self.root / "V.canvas").write_text(f"{SAMPLE}{' ' * len(damaged)}", "utf-8")
                store = rooms.Store(self.root, self.store.state_root)
                await store.prepare()
                await store.commit("")
                self.assertEqual(await store.git("show", "HEAD:V.canvas"), (self.root / "V.canvas").read_text("utf-8"))
        # Without Git at all, people still open their canvases.
        with patch.object(rooms.Store, "git", side_effect=RuntimeError), self.assertLogs("usl.knowledge.live"):
            await rooms.Store(self.root, self.store.state_root).prepare()

    async def test_a_card_dropped_here_stays_when_an_older_change_waits(self):
        room = self.store.room("V.canvas")
        room.awareness.states[42] = {"drag": {"n1": [0, 0]}}
        older = asyncio.create_task(self.store.follow("V.canvas", "project.task", 7, "stage_id", 2, 10))
        await asyncio.sleep(0.05)
        before = c.export(room.doc)
        # A new title says nothing about the stage; the drop does.
        await self.store.follow("V.canvas", "project.task", 7, None, None)
        self.assertEqual(len(room.notices), 1)
        await self.store.follow("V.canvas", "project.task", 7, "stage_id", 1, 11, still=True)
        room.awareness.states[42] = {"drag": None}
        self.assertEqual(await older, [])
        self.assertEqual(c.export(room.doc), before)

    async def test_stage_change_waits_for_the_person_holding_the_card(self):
        room = self.store.room("V.canvas")
        room.awareness.states[42] = {"drag": {"n1": [0, 0]}}
        task = asyncio.create_task(self.store.follow("V.canvas", "project.task", 7, "stage_id", 2))
        await asyncio.sleep(0.3)
        self.assertFalse(task.done())
        room.awareness.states[42] = {"drag": None}
        self.assertEqual(await task, ["n1"])

    async def test_a_card_dropped_in_another_zone_stays_before_odoo_answers(self):
        room = self.store.room("V.canvas")
        zones = c.record_zones(room.doc, "project.task", 7, "stage_id")
        room.awareness.states[42] = {"drag": {"n1": [0, 0]}}
        older = asyncio.create_task(self.store.follow("V.canvas", "project.task", 7, "stage_id", 2, 10))
        await asyncio.sleep(0.05)
        c.follow_record(room.doc, "project.task", 7, "stage_id", 2)
        dropped = c.export(room.doc)
        self.assertNotEqual(c.record_zones(room.doc, "project.task", 7, "stage_id"), zones)
        # The older change says the first stage; Odoo has not said yet that the drop is saved.
        room.awareness.states[42] = {"drag": None}
        self.assertEqual(await older, [])
        self.assertEqual(c.export(room.doc), dropped)

    async def test_the_last_stage_wins_when_two_changes_wait(self):
        room = self.store.room("V.canvas")
        room.awareness.states[42] = {"drag": {"n1": [0, 0]}}
        older = asyncio.create_task(self.store.follow("V.canvas", "project.task", 7, "stage_id", 2, 10))
        await asyncio.sleep(0.05)
        newer = asyncio.create_task(self.store.follow("V.canvas", "project.task", 7, "stage_id", 1, 11))
        await asyncio.sleep(0.05)
        room.awareness.states[42] = {"drag": None}
        before = c.export(room.doc)
        self.assertEqual(await asyncio.gather(older, newer), [[], []])
        self.assertEqual(c.export(room.doc), before)

    async def test_an_older_change_that_arrives_last_moves_nothing(self):
        room = self.store.room("V.canvas")
        self.assertEqual(await self.store.follow("V.canvas", "project.task", 7, "stage_id", 2, 11), ["n1"])
        after = c.export(room.doc)
        self.assertEqual(await self.store.follow("V.canvas", "project.task", 7, "stage_id", 1, 10), [])
        self.assertEqual(c.export(room.doc), after)
        self.assertEqual(await self.store.follow("V.canvas", "project.task", 7, "stage_id", 1, 12), ["n1"])

    async def test_two_changes_of_one_task_both_move_its_card(self):
        room = self.store.room("V.canvas")
        nodes = c.roots(room.doc)[0]
        for index, (milestone, top) in enumerate(((8, 300), (9, 0))):
            row = {"id": f"m{milestone}", "type": "group", "x": 0, "y": top, "width": 1300, "height": 280, "x-odoo-zone": {"model": "project.task", "field": "milestone_id", "value": milestone}}
            c._add(nodes, row, 20 + index, node=True)
        # The milestone, changed last, arrives first.
        self.assertEqual(await self.store.follow("V.canvas", "project.task", 7, "milestone_id", 8, 11), ["n1"])
        self.assertEqual(await self.store.follow("V.canvas", "project.task", 7, "stage_id", 2, 10), ["n1"])
        self.assertEqual([c.record_zones(room.doc, "project.task", 7, field)["n1"] for field in ("stage_id", "milestone_id")], ["z2", "m8"])

    def note(self, raw, path="Studio/Idea.md"):
        rooms.write_atomic(self.root / path, raw.encode())
        return self.store.room(path)

    def raw(self, path="Studio/Idea.md"):
        return (self.root / path).read_bytes().decode()

    async def test_a_note_is_never_rewritten_by_a_visit(self):
        for name, raw in CORPUS.items():
            with self.subTest(name):
                path = f"Studio/{name}.md"
                room = self.note(raw, path)
                stamp = room.stamp
                page = Page(room)
                self.assertIsNone(page.problem())
                room.save()
                self.store.rooms.clear()
                self.assertEqual(self.store.room(path).stamp, stamp)
                self.assertEqual(self.raw(path), raw)
        self.assertFalse(self.store.pending)

    async def test_two_people_write_at_the_same_place(self):
        room = self.note("Boats: \r\nend\r\n")
        anna, bob = Page(room), Page(room, BOB)
        # Neither has the words of the other yet.
        anna.type("sail", "Boats: ")
        bob.type("oar", "Boats: ")
        self.assertEqual(str(anna), str(bob))
        self.assertIn(str(anna), ("Boats: sailoar\nend\n", "Boats: oarsail\nend\n"))
        room.save()
        self.assertEqual(self.raw(), str(anna).replace("\n", "\r\n"))
        await self.store.commit("Studio/Idea.md")
        said = await self.store.git("log", "-1", "--format=%an %b", "--", "Studio/Idea.md")
        self.assertEqual({name for name in ("Anna", "Bob") if name in said}, {"Anna", "Bob"})
        versions = await self.store.versions("Studio/Idea.md")
        self.assertEqual(versions, {"versions": [], "more": False})
        anna.type("later ")
        [before] = (await self.store.versions("Studio/Idea.md"))["versions"]
        self.assertEqual(await self.store.version("Studio/Idea.md", before["id"]), {"text": str(bob).removeprefix("later ")})

    async def test_what_was_written_offline_arrives_after_a_cut(self):
        room = self.note("one\n\ntwo\n")
        anna, bob = Page(room), Page(room, BOB)
        anna.cut()
        anna.type(" written on the train", "one")
        bob.type(" at the office", "one")
        room.save()
        self.store.rooms.clear()
        room = self.store.room("Studio/Idea.md")
        anna.open(room)
        room.save()
        self.assertIn(" written on the train", self.raw())
        self.assertIn(" at the office", self.raw())
        self.assertEqual(anna.said[-1]["type"], "status")
        self.assertEqual((anna.client.received, anna.problem()), (1, None))

    async def test_a_new_history_takes_what_a_page_wrote_on_the_old_one(self):
        room = self.note("the tide is high\n")
        page = Page(room, BOB)
        said = rooms.json_message({"type": "merge", "was": "the tide is high\n", "now": "the tide is low\n\nseen from the pier\n"})
        for _again in range(2):
            room.receive(page.client, said)
        # Each counts as a change, after the answer of the page when it was opened.
        self.assertEqual((page.client.received, str(page)), (3, "the tide is low\n\nseen from the pier\n"))
        self.assertEqual(room.authors.keys(), {BOB["login"]})
        self.assertEqual(page.said[-1]["got"], 1)
        room.save()
        page.read()
        self.assertEqual(page.said[-1], {"type": "status", "got": 3, "problem": None})
        # The confirmation was lost, and the service started again.
        self.store.rooms.clear()
        room = self.store.room("Studio/Idea.md")
        page.open(room)
        page.type("Early: ")
        room.receive(page.client, said)
        self.assertEqual(str(page), "Early: the tide is low\n\nseen from the pier\n")
        # Nobody without the right to write, and no canvas.
        reader = rooms.Client(None, ANNA, can_write=False)
        canvas = self.store.room("V.canvas")
        writer = rooms.Client(None, ANNA, can_write=True)
        more = rooms.json_message({"type": "merge", "was": "", "now": "more"})
        room.receive(reader, more)
        canvas.receive(writer, more)
        self.assertNotIn("more", str(page))
        self.assertEqual((reader.received, writer.received), (0, 0))

    async def test_a_note_survives_a_kill_between_its_file_and_its_commit(self):
        room = self.note("one\n")
        page = Page(room)
        page.type(" saved", "one")
        room.save()
        page.type(" and not saved yet", "saved")
        # Killed: a new process finds the file, the journal and nothing committed.
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        room = self.store.room("Studio/Idea.md")
        self.assertEqual(self.raw(), "one saved and not saved yet\n")
        page.open(room)
        self.assertEqual(str(page), "one saved and not saved yet\n")
        await self.store.commit("")
        await self.store.commit("Studio/Idea.md")
        self.assertEqual(await self.store.git("show", "HEAD:Studio/Idea.md"), "one saved and not saved yet\n")

    async def test_a_note_changed_on_the_disk_while_someone_writes(self):
        room = self.note("one\r\n\r\ntwo\r\n")
        page = Page(room)
        page.type(" live", "one")
        (self.root / "Studio/Idea.md").write_bytes(b"one\r\n\r\ntwo in Obsidian\r\nthree\r\n")
        room.read_outside_edits()
        self.assertEqual(str(page), "one live\n\ntwo in Obsidian\nthree\n")
        self.assertEqual(self.raw(), str(page).replace("\n", "\r\n"))
        # Only its line breaks change.
        (self.root / "Studio/Idea.md").write_bytes(str(page).encode())
        room.read_outside_edits()
        page.type("0 ")
        room.save()
        self.assertEqual(self.raw(), str(page))

    async def test_a_note_that_leaves_the_disk_while_someone_writes_comes_back(self):
        room = self.note("one\n")
        page = Page(room)
        page.type(" live", "one")
        # Renamed by another program: the new name is another note.
        (self.root / "Studio/Idea.md").rename(self.root / "Studio/Thought.md")
        room.save()
        self.assertEqual((self.raw(), self.raw("Studio/Thought.md")), ("one live\n", "one\n"))
        (self.root / "Studio/Idea.md").write_bytes(b"")
        room.read_outside_edits()
        room.save()
        self.assertEqual(self.raw(), "one live\n")

    async def test_a_deleted_note_comes_back_only_when_someone_writes(self):
        path = "Studio/Idea.md"
        page = Page(self.note("one\n"))
        self.store.remove(path)
        self.assertEqual(page.problem(), "deleted")
        for _start in range(2):
            page.room.save()
            page.room.read_outside_edits()
            page.cut()
            self.store.rooms.clear()
            page.open(self.store.room(path))
            self.assertEqual((page.problem(), str(page)), ("deleted", "one\n"))
            self.assertFalse((self.root / path).exists())
        page.type(" more", "one")
        page.room.save()
        self.assertEqual((self.raw(), page.problem()), ("one more\n", None))
        # Made again by another program, it is another note.
        self.store.remove(path)
        self.store.rooms.clear()
        self.assertEqual(str(Page(self.note("new\n"))), "new\n")

    async def test_a_note_made_in_odoo_has_its_file_at_once(self):
        page = Page(self.store.room("Studio/New idea.md"))
        self.assertEqual(self.raw("Studio/New idea.md"), "")
        page.type("first words")
        page.room.save()
        self.assertEqual(self.raw("Studio/New idea.md"), "first words")

    async def test_a_note_that_is_not_text_is_left_as_it_is(self):
        (self.root / "Old.md").write_bytes(b"caf\xe9\n")
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            page = Page(self.store.room("Old.md"))
        self.assertEqual((page.problem(), str(page)), ("unreadable", ""))
        page.room.save()
        self.assertEqual((self.root / "Old.md").read_bytes(), b"caf\xe9\n")
        (self.root / "Old.md").write_text("café\n", "utf-8")
        page.room.read_outside_edits()
        self.assertEqual((page.problem(), str(page)), (None, "café\n"))

    async def test_an_image_is_sent_with_the_note_that_shows_it(self):
        self.store.leaves = lambda folder: True
        self.note("![[sea.png]] ![](images/my%20boat.png)\n")
        for name in ("sea", "my boat", "unused"):
            rooms.write_atomic(self.root / f"Studio/images/{name}.png", b"png")
        await self.store.prepare()
        await self.store.commit("")
        sent = (await self.store.git("ls-files", "-z")).split("\0")
        self.assertEqual(sorted(sent)[1:], ["Studio/Idea.md", "Studio/images/my boat.png", "Studio/images/sea.png", "V.canvas"])

    async def test_the_journal_shows_a_note_at_any_moment(self):
        page = Page(self.note("one\n"))
        then = time.time()
        time.sleep(0.01)
        page.type("later ")
        self.assertEqual(history.at(self.state, "Studio/Idea.md", then), {"raw": "one\n"})
        self.assertEqual(history.at(self.state, "Studio/Idea.md", time.time()), {"raw": "later one\n"})

    # -- moves --------------------------------------------------------------

    def card(self, identifier, file):
        return {"id": identifier, "type": "file", "file": file, "x": 0, "y": 0, "width": 9, "height": 9}

    def canvas(self, *nodes, path="Studio/Board.canvas"):
        rooms.write_atomic(self.root / path, c.serialize({"nodes": list(nodes), "edges": []}).encode())

    def nodes(self, path="Studio/Board.canvas"):
        return {node["id"]: node for node in json.loads(self.raw(path))["nodes"]}

    async def test_a_note_moves_with_its_history_and_the_links_to_it(self):
        source, target = "Studio/Idea.md", "Studio/Archive/Thought.md"
        room = self.note("one\r\n")
        self.note("See [[Idea]] and [[Idea]].\r\n[[Ideal]]\n", "Studio/Open.md")
        self.note("[text](Idea.md)\n", "Shop/Closed.md")
        self.canvas(
            self.card("same", source), self.card("deeper", f"Vault/Projects/{source}"), self.card("other", "Studio/Other Idea.md"),
            {"id": "text", "type": "text", "text": "read [[Idea]]", "x": 0, "y": 0, "width": 9, "height": 9},
        )
        await self.store.prepare()
        await self.store.commit("")
        page, reader = Page(room), Page(self.store.room("Studio/Open.md"), BOB)
        epoch = room.epoch
        page.type(" two", "one")
        before = await self.store.git("rev-parse", "HEAD")
        await self.store.move(source, target, [
            {"path": "Studio/Open.md", "old": "[[Idea]]", "new": "[[Thought]]"},
            {"path": "Shop/Closed.md", "old": "(Idea.md)", "new": "(../Studio/Archive/Thought.md)"},
            {"path": "Studio/Board.canvas", "old": "[[Idea]]", "new": "[[Thought]]"},
            {"path": target, "old": "two", "new": "three"},
            {"path": "Studio/Open.md", "old": "[[Not there]]", "new": "x"},
            {"path": "Studio/Missing.md", "old": "x", "new": "y"},
            {"path": "../out.md", "old": "x", "new": "y"},
        ])
        self.assertEqual((self.raw(target), (self.root / source).exists()), ("one three\r\n", False))
        self.assertEqual(str(reader), "See [[Thought]] and [[Thought]].\n[[Ideal]]\n")
        self.assertEqual(self.raw("Studio/Open.md"), "See [[Thought]] and [[Thought]].\r\n[[Ideal]]\n")
        self.assertEqual(self.raw("Shop/Closed.md"), "[text](../Studio/Archive/Thought.md)\n")
        nodes = self.nodes()
        self.assertEqual([nodes[i]["file"] for i in ("same", "deeper", "other")], [target, f"Vault/Projects/{target}", "Studio/Other Idea.md"])
        self.assertEqual(nodes["text"]["text"], "read [[Thought]]")
        # What was written before is a version of its own; all the rest is one commit.
        said = await self.store.git("log", "--format=%s", f"{before.strip()}..HEAD")
        self.assertEqual(said.splitlines(), [f"docs: move {source} to {target}", f"docs: update {source}"])
        self.assertEqual(await self.store.git("status", "--porcelain"), "")
        self.assertFalse(self.store.pending)
        # The page is sent away, and finds the same document at the new place.
        self.assertEqual(page.closed(), 4401)
        page.cut()
        page.type(" offline", "one")
        page.open(self.store.room(target))
        self.assertEqual({said["epoch"] for said in page.said if said["type"] == "hello"}, {epoch})
        page.room.save()
        self.assertEqual(self.raw(target), str(page).replace("\n", "\r\n"))
        self.assertIn(" offline", str(page))
        await self.store.commit(target)
        # So do its versions and its journal, also after a restart.
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        self.assertEqual(self.store.room(target).epoch, epoch)
        versions = (await self.store.versions(target))["versions"]
        texts = [(await self.store.version(target, version["id"]))["text"] for version in versions]
        self.assertEqual(texts, ["one three\n", "one two\n", "one\n"])
        self.assertEqual(history.at(self.state, target, time.time())["raw"], str(page))
        self.assertFalse([file for file in self.state.rglob("*") if "Idea.md" in file.name])

    async def test_a_note_that_moves_shows_the_same_images(self):
        for name in ("Studio/Rooms/images/a b.png", "Studio/images/a b.png", "Studio/Rooms/kiln.png", "Studio/kiln.png", "Studio/deep/images/alone.png", "Studio/Rooms/plan.pdf"):
            rooms.write_atomic(self.root / name, name.encode())
        said = (
            "![[images/a b.png|300]] ![[kiln.png]] ![[alone.png]] ![[missing.png]] [[Lamp]] [[../Lamp.md]]\n"
            "![Kiln](images/a%20b.png \"Big\") ![](<images/a b.png>) [plan](plan.pdf#page=2) ![](https://example.com/kiln.png)\n"
            "`![[kiln.png]]`\n"
        )
        room = self.note(said, "Studio/Rooms/Shelf.md")
        page = Page(room)
        await self.store.prepare()
        names = ("images/a b.png", "kiln.png", "alone.png")
        shown = [self.store.find_file("Studio/Rooms/Shelf.md", name) for name in names]
        await self.store.move("Studio/Rooms/Shelf.md", "Studio/Shelf.md", [])
        self.assertEqual(self.raw("Studio/Shelf.md"), (
            "![[Rooms/images/a b.png|300]] ![[Rooms/kiln.png]] ![[alone.png]] ![[missing.png]] [[Lamp]] [[../Lamp.md]]\n"
            "![Kiln](Rooms/images/a%20b.png \"Big\") ![](<Rooms/images/a b.png>) [plan](plan.pdf#page=2) ![](https://example.com/kiln.png)\n"
            "`![[kiln.png]]`\n"
        ))
        self.assertEqual([self.store.find_file("Studio/Shelf.md", name) for name in ("Rooms/images/a b.png", "Rooms/kiln.png", "alone.png")], shown)
        page.read()
        await self.store.move("Studio/Shelf.md", "Studio/deep/Shelf.md", [])
        self.assertEqual([self.store.find_file("Studio/deep/Shelf.md", name) for name in ("../Rooms/images/a b.png", "../Rooms/kiln.png", "alone.png")], shown)
        self.assertTrue(self.raw("Studio/deep/Shelf.md").startswith("![[../Rooms/images/a b.png|300]] ![[../Rooms/kiln.png]] ![[alone.png]]"))
        # The new link of one is what another one was.
        self.note("![[../images/a b.png]] ![[images/a b.png]]\n", "Studio/Rooms/Two.md")
        await self.store.move("Studio/Rooms/Two.md", "Studio/Two.md", [])
        self.assertEqual(self.raw("Studio/Two.md"), "![[images/a b.png]] ![[Rooms/images/a b.png]]\n")
        # Another name in the same folder changes nothing in it.
        before = self.raw("Studio/deep/Shelf.md")
        await self.store.move("Studio/deep/Shelf.md", "Studio/deep/Bench.md", [])
        self.assertEqual(self.raw("Studio/deep/Bench.md"), before)

    async def test_what_a_page_did_not_send_before_a_move_arrives(self):
        room = self.note("one\n")
        page = Page(room)
        await self.store.prepare()
        page.cut()
        page.type(" written on the train", "one")
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        page.open(self.store.room("Studio/Thought.md"))
        page.room.save()
        self.assertEqual(self.raw("Studio/Thought.md"), "one written on the train\n")
        self.assertEqual((page.problem(), page.said[-1]["got"]), (None, 1))

    async def test_a_move_asked_twice_is_done_once(self):
        self.note("[[Idea]]\n", "Studio/Other.md")
        self.note("one\n")
        await self.store.prepare()
        asked = ("Studio/Idea.md", "Studio/Idea 2.md", [{"path": "Studio/Other.md", "old": "Idea", "new": "Idea 2"}, {"path": "Studio/Idea 2.md", "old": "no", "new": "x"}])
        for start in range(3):
            await self.store.move(*asked)
            self.assertEqual(self.raw("Studio/Other.md"), "[[Idea 2]]\n")
            if start == 1:
                self.store = rooms.Store(self.root, self.state)
                await self.store.prepare()
        self.assertEqual((await self.store.git("log", "--format=%s")).splitlines()[0], "docs: move Studio/Idea.md to Studio/Idea 2.md")
        self.assertEqual(len([line for line in (await self.store.git("log", "--format=%s")).splitlines() if "move" in line]), 1)

    async def test_a_move_that_was_stopped_is_finished_at_the_next_start(self):
        self.note("[[Idea]]\n", "Studio/Other.md")
        page = Page(self.note("one\n"))
        page.type(" two", "one")
        await self.store.prepare()
        await self.store.commit("")
        for stop in ("_showing", "_commit_moves"):
            source, target = ("Studio/Idea.md", "Studio/Thought.md") if stop == "_showing" else ("Studio/Thought.md", "Studio/Last.md")
            old, new = (PurePosixPath(path).stem for path in (source, target))
            with patch.object(self.store, stop, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                await self.store.move(source, target, [{"path": "Studio/Other.md", "old": f"[[{old}]]", "new": f"[[{new}]]"}])
            self.store = rooms.Store(self.root, self.state)
            await self.store.prepare()
            self.assertEqual((self.raw(target), self.raw("Studio/Other.md")), ("one two\n", f"[[{new}]]\n"))
            self.assertFalse((self.root / source).exists())
            await self.store.commit_folder("")
            self.assertEqual(await self.store.git("status", "--porcelain"), "")
            self.assertEqual((await self.store.git("log", "-1", "--format=%s")).strip(), f"docs: move {source} to {target}")
            self.assertEqual(str(Page(self.store.room(target))), "one two\n")

    async def test_a_move_that_only_changes_capitals(self):
        page = Page(self.note("one\n", "Studio/vision.md"))
        self.canvas(self.card("card", "Studio/vision.md"))
        await self.store.prepare()
        await self.store.commit("")
        await self.store.move("Studio/vision.md", "Studio/Vision.md", [])
        self.assertEqual(sorted(os.listdir(self.root / "Studio")), ["Board.canvas", "Vision.md"])
        self.assertEqual(self.nodes()["card"]["file"], "Studio/Vision.md")
        self.assertEqual((await self.store.git("ls-files")).splitlines(), ["Studio/Board.canvas", "Studio/Vision.md", "V.canvas"])
        page.cut()
        page.open(self.store.room("Studio/Vision.md"))
        page.type("more ")
        page.room.save()
        self.store.rooms.clear()
        self.assertEqual(str(Page(self.store.room("Studio/Vision.md"))), "more one\n")

    async def test_a_canvas_moves_too(self):
        self.canvas({"id": "a", "type": "text", "text": "A", "x": 0, "y": 0, "width": 9, "height": 9})
        self.canvas(self.card("card", "Studio/Board.canvas"), path="Studio/Index.canvas")
        await self.store.prepare()
        room = self.store.room("Studio/Board.canvas")
        await self.store.move("Studio/Board.canvas", "Shop/Plan.canvas", [])
        self.assertIs(self.store.room("Shop/Plan.canvas"), room)
        self.assertEqual(self.nodes("Shop/Plan.canvas")["a"]["text"], "A")
        self.assertEqual(self.nodes("Studio/Index.canvas")["card"]["file"], "Shop/Plan.canvas")

    async def test_a_reading_that_a_move_crosses_gives_what_is_there_after_it(self):
        self.canvas({"id": "a", "type": "text", "text": "A", "x": 0, "y": 0, "width": 9, "height": 9})
        await self.store.prepare()
        self.store.room("Studio/Board.canvas").save()
        self.store.rooms.clear()
        stored, loop, moved = self.store.stored, asyncio.get_running_loop(), []

        def read_then_move(path):
            found = stored(path)
            # The thread read the new place before the canvas came, and the move ends before the thread does.
            if not moved:
                moved.append(path)
                asyncio.run_coroutine_threadsafe(self.store.move("Studio/Board.canvas", "Shop/Plan.canvas", []), loop).result(20)
            return found

        with patch.object(self.store, "stored", side_effect=read_then_move):
            read, problem = await self.store.look("Shop/Plan.canvas")
        self.assertEqual(moved, ["Shop/Plan.canvas"])
        self.assertEqual(([node["text"] for node in read["nodes"]], problem), (["A"], None))

    async def test_a_move_that_the_readers_of_another_folder_may_not_know(self):
        self.note("one\n", "Closed/Plan.md")
        for path in ("Closed/Board.canvas", "Open/Board.canvas", "Open/Shown.canvas"):
            self.canvas(self.card("card", "Closed/Plan.md"), path=path)
        await self.store.prepare()
        self.store.room("Open/Shown.canvas")
        await self.store.move("Closed/Plan.md", "Closed/The end of the shop.md", [], apart=["Open"])
        said = {path: self.nodes(path)["card"]["file"] for path in ("Closed/Board.canvas", "Open/Board.canvas", "Open/Shown.canvas")}
        self.assertEqual([*said.values()], ["Closed/The end of the shop.md", "Closed/Plan.md", "Closed/Plan.md"])

    async def test_a_note_that_nobody_opened_yet_moves(self):
        await self.store.prepare()
        await self.store.move("Studio/New.md", "Studio/Later/Newer.md", [], new=True)
        page = Page(self.store.room("Studio/Later/Newer.md"))
        page.type("hello")
        page.room.save()
        self.assertEqual(self.raw("Studio/Later/Newer.md"), "hello")
        self.assertEqual(self.store.moved_to("Studio/New.md"), "Studio/Later/Newer.md")

    async def test_a_move_that_cannot_be(self):
        self.note("one\n")
        self.note("other\n", "Studio/Other.md")
        await self.store.prepare()
        for source, target, said in (
            ("Studio/Idea.md", "Studio/Other.md", "exists"),
            ("Studio/Idea.md", "Studio/OTHER.md", "exists"),
            ("Studio/Idea.md", "Studio/Other.md/Deeper.md", "exists"),
            ("Studio/None.md", "Studio/New.md", "unknown"),
            ("Studio/Idea.md", "Studio/Idea.canvas", "name"),
            ("Studio/Idea.md", f"Studio/{'long' * 60}.md", "name"),
        ):
            with self.assertRaisesRegex(rooms.Conflict, said):
                await self.store.move(source, target, [])
        for target in ("../Idea.md", "Studio/.trash/Idea.md", "Studio/Idea.txt"):
            with self.assertRaises(ValueError):
                await self.store.move("Studio/Idea.md", target, [])
        self.assertEqual((self.raw(), self.raw("Studio/Other.md")), ("one\n", "other\n"))
        self.assertFalse(self.store.moves)

    async def test_a_full_disk_moves_nothing_or_all(self):
        page = Page(self.note("one\n"))
        self.note("[[Idea]]\n", "Studio/Other.md")
        await self.store.prepare()
        asked = ("Studio/Idea.md", "Studio/New/Thought.md", [{"path": "Studio/Other.md", "old": "[[Idea]]", "new": "[[Thought]]"}])
        full = OSError(errno.ENOSPC, "full")
        with patch.object(rooms.os, "rename", side_effect=full), self.assertRaises(OSError):
            await self.store.move(*asked)
        self.assertEqual((self.store.moves, self.store.moved_to("Studio/Idea.md")), ([], None))
        page.type(" two", "one")
        page.room.save()
        self.assertEqual(self.raw(), "one two\n")
        page.type(" three", "two")
        write, target = rooms.write_atomic, self.root / "Studio/New/Thought.md"

        def fills(file, *rest, **more):
            if file.name != "moves.json" and (target.exists() or not moves):
                raise full
            return write(file, *rest, **more)

        with patch.object(rooms, "write_atomic", fills):
            # Before the file has its new name, then after.
            moves = False
            with self.assertRaises(OSError):
                await self.store.move(*asked)
            self.assertTrue((self.root / "Studio/Idea.md").exists())
        page.room.save()
        with patch.object(rooms, "write_atomic", fills), self.assertLogs("usl.knowledge.live"):
            moves = True
            await self.store.move(*asked)
        for room in self.store.rooms.values():
            room.save()
        self.assertEqual((self.raw("Studio/New/Thought.md"), self.raw("Studio/Other.md")), ("one two three\n", "[[Thought]]\n"))

    async def test_a_move_does_not_wait_for_a_long_synchronisation(self):
        self.note("one\n")
        await self.store.prepare()
        async with self.store.git_lock:
            with patch.object(rooms, "LOCKED", 0.05), self.assertRaises(TimeoutError):
                await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        self.assertEqual(self.raw(), "one\n")
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])

    async def test_a_page_that_was_sent_away_writes_in_no_other_note(self):
        await self.store.prepare()
        stale = Page(self.note("deleted\n", "Studio/Thought.md"))
        self.store.remove("Studio/Thought.md")
        self.note("one\n")
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        # The page does not know it yet.
        stale.type("late ")
        self.store.room("Studio/Thought.md").save()
        self.store.rooms.clear()
        self.assertEqual((self.raw("Studio/Thought.md"), str(Page(self.store.room("Studio/Thought.md")))), ("one\n", "one\n"))

    async def test_the_images_of_a_canvas_that_moves_are_kept_in_git(self):
        self.canvas(self.card("card", "Studio/images/plan.png"))
        await self.store.prepare()
        await self.store.commit("")
        room = self.store.room("Studio/Board.canvas")
        rooms.write_atomic(self.root / "Studio/images/plan.png", b"png")
        self.store.to_commit(room, "Studio/images/plan.png")
        with patch.object(self.store, "_commit_pending", side_effect=rooms.GitError(1, "no")), self.assertLogs("usl.knowledge.live"):
            await self.store.move("Studio/Board.canvas", "Studio/Plan.canvas", [])
        self.assertEqual(await self.store.git("status", "--porcelain"), "")
        self.assertIn("Studio/images/plan.png", (await self.store.git("ls-files")).splitlines())

    async def test_a_name_used_again_is_another_note(self):
        first = self.note("first\n")
        await self.store.prepare()
        # A page was left open on a deleted note, whose name the next one takes.
        stale = Page(self.note("deleted\n", "Studio/Thought.md"))
        self.store.remove("Studio/Thought.md")
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        self.assertEqual(stale.closed(), 4401)
        self.assertIs(self.store.room("Studio/Thought.md"), first)
        second = Page(self.store.room("Studio/Idea.md"))
        self.assertEqual((str(second), self.raw()), ("", ""))
        second.type("second")
        second.room.save()
        # Git counts in seconds.
        await asyncio.sleep(1.1)
        await self.store.commit("Studio/Idea.md")
        self.store.rooms.clear()
        self.assertEqual(str(Page(self.store.room("Studio/Thought.md"))), "first\n")
        self.assertEqual(str(Page(self.store.room("Studio/Idea.md"))), "second")
        for path in ("Studio/Idea.md", "Studio/Thought.md"):
            self.assertEqual((await self.store.versions(path))["versions"], [])

    async def test_an_old_pass_never_makes_the_old_file_again(self):
        self.note("one\n")
        await self.store.prepare()
        now = time.time()
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        left = self.store.left
        self.assertEqual([left("Studio/Idea.md", now + wait) for wait in (-600, 0, 5, 60)], [True, True, True, False])
        self.assertEqual([left("Studio/Thought.md", now + wait) for wait in (-600, 0, 5)], [True, False, False])
        self.assertFalse(left("Studio/Other.md", now - 600))
        # Back again, at once.
        await self.store.move("Studio/Thought.md", "Studio/Idea.md", [])
        self.assertEqual([left("Studio/Idea.md", now + wait) for wait in (-600, 5)], [True, False])
        # Renamed in Git: Odoo gives passes for the former name until it knows.
        await self.store.take_name("Studio/Idea.md", "Studio/Thought.md")
        self.assertTrue(left("Studio/Idea.md", now + 3600))
        self.store.told("Studio/Thought.md", ["Studio/Idea.md"])
        self.assertEqual([left("Studio/Idea.md", now + wait) for wait in (5, 60)], [True, False])
        self.assertEqual(self.store.names_before("Studio/Thought.md"), [])

    def test_paths_stay_inside_the_checkout(self):
        for path in ("../x.canvas", "/etc/x.canvas", ".git/x.canvas", "a/../../x.canvas", ".obsidian/x.md", "note.txt"):
            with self.assertRaises(ValueError):
                self.store.resolve(path)


if __name__ == "__main__":
    unittest.main()
