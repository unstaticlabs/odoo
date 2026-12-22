import asyncio
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from pycrdt import Doc, create_update_message

import canvas_doc as c
import history
import rooms
from test_canvas_doc import SAMPLE

ANNA = {"name": "Anna", "login": "anna@example.com"}
BOB = {"name": "Bob", "login": "bob@example.com"}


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
        change(c.roots(doc)[0])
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
            self.edit(room, anna, lambda nodes: nodes["n2"].update({c.GONE: "1"}))

        self.edit(room, bob, lambda nodes: nodes["n2"]["text"].insert(0, "Bob: "))
        delete(cards["n2"])
        after = {node["id"]: node for node in c.export(room.doc)["nodes"]}
        self.assertEqual(after["n2"], {**cards["n2"], "text": "Bob: Été 👋 plan"})
        self.edit(room, bob, lambda nodes: nodes["n2"].update({"pos": [5, 5]}))
        delete(after["n2"])
        self.assertNotIn("n2", {node["id"] for node in c.export(room.doc)["nodes"]})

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

    async def test_stage_change_waits_for_the_person_holding_the_card(self):
        room = self.store.room("V.canvas")
        room.awareness.states[42] = {"drag": {"n1": [0, 0]}}
        task = asyncio.create_task(self.store.follow("V.canvas", "project.task", 7, "stage_id", 2))
        await asyncio.sleep(0.3)
        self.assertFalse(task.done())
        room.awareness.states[42] = {"drag": None}
        self.assertEqual(await task, ["n1"])

    def test_paths_stay_inside_the_checkout(self):
        for path in ("../x.canvas", "/etc/x.canvas", ".git/x.canvas", "a/../../x.canvas", "note.md"):
            with self.assertRaises(ValueError):
                self.store.resolve(path)


if __name__ == "__main__":
    unittest.main()
