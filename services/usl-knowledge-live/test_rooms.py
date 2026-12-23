import asyncio
import json
import os
import resource
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from pycrdt import Doc, Map, Text, create_update_message

import canvas_doc as c
import history
import rooms
from test_canvas_doc import SAMPLE

ANNA = {"name": "Anna", "login": "anna@example.com"}
BOB = {"name": "Bob", "login": "bob@example.com"}


def live(nodes):
    nodes["live"] = Map({"type": "text", "text": Text("live"), "pos": [0, 0], "size": [9, 9], "ord": 9})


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
        for name, content in {"Été/images/new.png": b"png", "Été/images/staged.png": b"png", "Été/private.md": b"mine"}.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(content)
        await self.store.git("add", "Été/images/staged.png")
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        await self.store.commit("")
        self.assertIn("just before a crash", await committed())
        self.assertEqual([await committed(f"Été/images/{name}.png") for name in ("new", "staged")], ["png", "png"])
        self.assertIn("Été/private.md", await self.store.git("ls-files", "-z", "--others"))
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

    def test_paths_stay_inside_the_checkout(self):
        for path in ("../x.canvas", "/etc/x.canvas", ".git/x.canvas", "a/../../x.canvas", "note.md"):
            with self.assertRaises(ValueError):
                self.store.resolve(path)


if __name__ == "__main__":
    unittest.main()
