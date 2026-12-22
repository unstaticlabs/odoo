import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from pycrdt import Doc, create_update_message

import canvas_doc as c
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

    async def test_unreadable_file_is_never_overwritten(self):
        room = self.store.room("V.canvas")
        (self.root / "V.canvas").write_text("<<<<<<< conflict", "utf-8")
        client = rooms.Client(None, ANNA, can_write=True)
        self.edit(room, client, lambda nodes: nodes["n2"].update({"color": "3"}))
        self.assertFalse(room.save())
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
