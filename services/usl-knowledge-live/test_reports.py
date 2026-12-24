"""Odoo learns what each file says, however it changed, and nobody waits for Odoo."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import canvas_doc
import reports
import rooms
from test_rooms import Page


class ReportsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        change = patch.dict("os.environ", {"HOME": folder.name, "GIT_COMMITTER_NAME": "Service", "GIT_COMMITTER_EMAIL": "service@example.com"})
        change.start()
        self.addCleanup(change.stop)
        self.root, self.state = Path(folder.name, "files"), Path(folder.name, "state")
        self.calls, self.answer = [], {"known": True, "later": []}
        await self.start()

    async def start(self):
        self.store = rooms.Store(self.root, self.state)
        await self.store.prepare()
        self.reports = reports.Reports(self.store, self.call, lambda path: "Deleted" in path)
        self.reports.load()

    def call(self, key, notes):
        self.calls.append((key, notes))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(notes) if callable(self.answer) else self.answer

    def write(self, path, raw):
        rooms.write_atomic(self.root / path, raw if isinstance(raw, bytes) else raw.encode())

    async def told(self, *, after=0.0, look=True):
        """What Odoo is told, `after` some seconds."""
        self.calls.clear()
        if look:
            self.reports.looked = min(self.reports.looked, time.monotonic() - reports.LOOK)
        now = time.monotonic
        with patch.object(reports.time, "monotonic", lambda: now() + after):
            for _ in range(20):
                await self.reports.step()
        return {note["path"]: note["text"] for _key, notes in self.calls for note in notes}

    async def test_odoo_learns_everything_once_then_what_changes(self):
        self.write("Studio/Idea.md", "\ufeff# Idea\r\ntext\x00\n")
        self.write("Studio/Old.md", b"caf\xe9\n")
        self.write("Studio/.obsidian/Hidden.md", "no")
        self.write("Studio/Deleted.canvas", "{}")
        self.write("Studio/Broken.canvas", "<<<<")
        nodes = [
            {"id": "z", "type": "group", "label": "Zone"}, {"id": "t", "type": "text", "text": "words\nof a card"},
            {"id": "f", "type": "file", "file": "Studio/Idea.md"}, {"id": "i", "type": "file", "file": "Studio/images/x.png"},
            {"id": "e", "type": "text", "text": ""}, {"id": "o", "type": "link", "url": "https://example.com"},
        ]
        self.write("Studio/Board.canvas", canvas_doc.serialize({"nodes": nodes, "edges": []}))
        # Nothing without a key.
        self.assertEqual(await self.told(), {})
        self.reports.renew("key 1")
        everything = {
            "Studio/Idea.md": "# Idea\ntext\n", "Studio/Old.md": "caf\ufffd\n",
            "Studio/Board.canvas": "Zone\n\nwords\nof a card\n\n[[Studio/Idea.md]]",
        }
        self.assertEqual(await self.told(), everything)
        self.assertEqual({key for key, _notes in self.calls}, {"key 1"})
        self.assertEqual(await self.told(after=20), {})
        # A page: once nobody writes any more.
        page = Page(self.store.room("Studio/Idea.md"))
        page.type("more ")
        page.room.save()
        self.assertEqual(await self.told(after=1, look=False), {})
        self.assertEqual(await self.told(after=4, look=False), {"Studio/Idea.md": "more # Idea\ntext\n"})
        # Another program.
        self.write("Studio/New.md", "new")
        (self.root / "Studio/Old.md").unlink()
        (self.root / "Studio/Board.canvas").unlink()
        self.assertEqual(await self.told(), {"Studio/New.md": "new", "Studio/Old.md": None})
        # A note deleted by Git.
        self.store.remove("Studio/New.md")
        self.assertEqual(await self.told(after=4, look=False), {"Studio/New.md": None})

    async def test_a_note_that_someone_writes_in_for_long_still_goes(self):
        self.write("Studio/Idea.md", "")
        self.reports.renew("key")
        await self.told()
        now = time.monotonic()
        self.reports.waiting["Studio/Idea.md"] = (now - 14, now)
        self.assertEqual(await self.told(look=False), {})
        self.reports.waiting["Studio/Idea.md"] = (now - 16, time.monotonic())
        self.assertEqual(await self.told(look=False), {"Studio/Idea.md": ""})

    async def test_what_odoo_did_not_take_goes_again(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        for wrong in (OSError("away"), None, {"error": "x"}):
            self.answer = wrong
            with self.assertLogs("usl.knowledge.live", "WARNING"):
                self.reports.pause = self.reports.retry_at = 0
                self.assertEqual(await self.told(after=100), {"Studio/Idea.md": "one"})
            self.assertEqual(len(self.calls), 1)
        for _ in range(10):
            self.reports._wait()
        self.assertEqual(self.reports.pause, 60)
        self.answer = {"known": True, "later": []}
        self.assertEqual(await self.told(), {})
        self.assertEqual(await self.told(after=61), {"Studio/Idea.md": "one"})
        self.assertEqual(await self.told(after=200), {})

    async def test_a_file_that_odoo_does_not_take_stops_no_other(self):
        for number in range(30):
            self.write(f"Studio/{number}.md", f"note {number}")

        def answer(notes):
            return None if any(note["path"] == "Studio/7.md" for note in notes) else {"known": True}

        self.answer = answer
        self.reports.renew("key")
        with self.assertLogs("usl.knowledge.live", "WARNING"):
            for hour in range(1, 40):
                await self.told(after=3600 * hour, look=False)
        self.assertEqual([*self.reports.waiting], ["Studio/7.md"])

    async def test_a_key_that_is_too_old_waits_for_the_next_one(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("old")
        self.answer = {"known": False}
        await self.told()
        self.assertEqual(len(self.calls), 1)
        self.answer = {"known": True}
        self.assertEqual(await self.told(after=500), {})
        self.reports.renew(None)
        self.assertEqual(await self.told(after=500), {})
        self.reports.renew("new")
        self.assertEqual(await self.told(), {"Studio/Idea.md": "one"})

    async def test_a_folder_without_a_project_waits_for_the_next_list(self):
        self.write("Studio/Idea.md", "one")
        self.write("Nobody/Idea.md", "two")
        self.reports.renew("key")
        self.answer = {"known": True, "later": ["Nobody/Idea.md"]}
        self.assertEqual(len(await self.told()), 2)
        self.assertEqual(await self.told(after=500), {})
        self.reports.renew("key")
        self.assertEqual(await self.told(), {"Nobody/Idea.md": "two"})

    async def test_after_a_restart(self):
        for name in ("Stays", "Goes", "Moves"):
            self.write(f"Studio/{name}.md", name)
        self.reports.renew("key")
        await self.told()
        (self.root / "Studio/Goes.md").unlink()
        await self.store.move("Studio/Moves.md", "Studio/Moved.md", [])
        await self.start()
        # The key is still here, and the old name of a note that moved is not a note that is gone.
        self.assertEqual(await self.told(), {"Studio/Stays.md": "Stays", "Studio/Goes.md": None, "Studio/Moved.md": "Moves"})

    async def test_a_note_that_odoo_renames_while_it_hears_of_it(self):
        self.answer = lambda notes: {"known": True, "new": [note["path"] for note in notes if not note.get("new")]}
        self.write("Studio/Idea.md", "one")
        self.write("Studio/Other.md", "two")
        self.reports.renew("key")
        self.reports.looked = float("-inf")
        await self.reports.step()
        self.assertEqual([(note["path"], note.get("new")) for note in self.calls[0][1]], [("Studio/Idea.md", None), ("Studio/Other.md", None)])
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        # Odoo has the new name, and makes nothing for the old one.
        self.answer = {"known": True}
        self.assertEqual(await self.told(after=4), {"Studio/Other.md": "two", "Studio/Thought.md": "one"})
        self.assertEqual({note["path"]: note.get("new") for _key, notes in self.calls for note in notes}, {"Studio/Other.md": True, "Studio/Thought.md": None})
        self.assertEqual((self.reports.new, self.reports.waiting), (set(), {}))

    async def test_a_move_that_odoo_did_not_wait_for(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        await self.told()
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        self.store.not_told("Studio/Idea.md", "Studio/Thought.md")
        self.assertEqual(await self.told(after=4), {"Studio/Idea.md": None, "Studio/Thought.md": "one"})
        # Both in one call: that is how Odoo knows that it is the same note.
        self.assertEqual(len(self.calls), 1)
        self.assertEqual({note["path"]: note.get("was") for note in self.calls[0][1]}, {"Studio/Idea.md": None, "Studio/Thought.md": ["Studio/Idea.md"]})
        # Once is enough.
        self.assertFalse(self.store.is_untold("Studio/Idea.md"))
        # Stopped in the middle.
        with patch.object(self.store, "_showing", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            await self.store.move("Studio/Thought.md", "Studio/Last.md", [])
        self.store = rooms.Store(self.root, self.state)
        self.reports = reports.Reports(self.store, self.call)
        self.reports.load()
        await self.store.prepare()
        self.assertEqual(await self.told(after=4), {"Studio/Thought.md": None, "Studio/Last.md": "one"})

    async def test_moves_in_git_that_odoo_does_not_know_go_together(self):
        for name in ("Plan", "Draft", "Other"):
            self.write(f"Studio/{name}.md", name)
        self.reports.renew("key")
        await self.told()
        self.answer = OSError("away")
        await self.store.take_name("Studio/Plan.md", "Studio/Year.md")
        await self.store.take_name("Studio/Draft.md", "Studio/Plan.md")
        page = Page(self.store.room("Studio/Year.md"))
        with self.assertLogs(reports._logger, "WARNING"):
            await self.told(after=4)
        # Odoo is back. One of them changes all the time, and only one file goes at a time.
        self.answer = {"known": True}
        self.write("Studio/Other.md", "more")
        page.type("still writing ")
        page.room.save()
        self.reports.size, self.reports.retry_at = 1, float("-inf")
        self.reports.waiting = {"Studio/Plan.md": (float("-inf"),) * 2, "Studio/Year.md": (time.monotonic(),) * 2}
        await self.told(look=False)
        self.assertEqual({note["path"]: note.get("was") for note in self.calls[0][1]}, {
            "Studio/Draft.md": None, "Studio/Plan.md": ["Studio/Draft.md"], "Studio/Year.md": ["Studio/Plan.md"],
        })
        self.assertFalse(self.store.untold())

    async def test_a_note_that_leaves_after_a_move_that_odoo_does_not_know(self):
        """Its former name is free again, and a note that has its first name again may leave too."""
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        await self.told()
        await self.store.take_name("Studio/Idea.md", "Studio/Thought.md")
        (self.root / "Studio/Thought.md").unlink()
        self.reports = reports.Reports(self.store, self.call)
        self.reports.load()
        self.assertEqual(await self.told(), {"Studio/Idea.md": None, "Studio/Thought.md": None})
        self.assertFalse(self.store.untold())
        for rename in (self.store.take_name, lambda source, target: self.store.move(source, target, [])):
            self.write("Studio/Sea.md", "two")
            await self.told()
            await rename("Studio/Sea.md", "Studio/Lake.md")
            await rename("Studio/Lake.md", "Studio/Sea.md")
            await self.told(after=4)
            self.assertFalse(self.store.untold())
            (self.root / "Studio/Sea.md").unlink()
            self.assertEqual(await self.told(), {"Studio/Sea.md": None})

    async def test_another_note_with_the_former_name_of_one_that_moved(self):
        self.write("Studio/Inbox.md", "january")
        self.reports.renew("key")
        await self.told()
        await self.store.move("Studio/Inbox.md", "Studio/January.md", [])
        self.assertEqual(await self.told(after=4), {"Studio/January.md": "january"})
        self.write("Studio/Inbox.md", "february")
        self.assertEqual(await self.told(), {"Studio/Inbox.md": "february"})
        (self.root / "Studio/Inbox.md").rename(self.root / "Studio/February.md")
        self.assertEqual(await self.told(), {"Studio/Inbox.md": None, "Studio/February.md": "february"})

    async def test_a_note_that_leaves_just_after_its_move(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        await self.told()
        await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        (self.root / "Studio/Thought.md").unlink()
        await self.start()
        self.assertEqual(await self.told(), {"Studio/Thought.md": None})

    async def test_a_note_moves_on_a_full_disk(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        await self.told()
        with patch.object(reports, "write_atomic", side_effect=OSError(28, "No space left")), self.assertLogs(reports._logger, "ERROR"):
            await self.store.move("Studio/Idea.md", "Studio/Thought.md", [])
        await self.start()
        self.assertEqual(await self.told(), {"Studio/Thought.md": "one"})

    async def test_odoo_renames_a_note_and_never_said_that_it_knew_its_name(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        await self.told()
        await self.store.take_name("Studio/Idea.md", "Studio/Thought.md")
        # It took this, and its answer was lost.
        self.answer = OSError("cut")
        with self.assertLogs(reports._logger, "WARNING"):
            await self.told(after=4)
        await self.store.move("Studio/Thought.md", "Studio/Last.md", [])
        self.answer = {"known": True}
        self.assertEqual(await self.told(after=500), {"Studio/Last.md": "one"})
        self.assertFalse(self.store.untold())
        # A later note with its first name opens.
        self.write("Studio/Idea.md", "two")
        self.assertEqual(await self.told(after=1000), {"Studio/Idea.md": "two"})
        self.assertFalse(self.store.left("Studio/Idea.md", time.time() + rooms.MOVING + 1))

    async def test_odoo_renames_a_note_whose_name_another_one_has_just_taken(self):
        for name in ("Plan", "Draft"):
            self.write(f"Studio/{name}.md", name)
        self.reports.renew("key")
        await self.told()
        await self.store.take_name("Studio/Plan.md", "Studio/Old.md")
        await self.store.take_name("Studio/Draft.md", "Studio/Plan.md")
        # Odoo means the note that is now Old.
        with self.assertRaises(rooms.Conflict):
            await self.store.move("Studio/Plan.md", "Studio/Goals.md", [])
        self.assertEqual(await self.told(after=4), {"Studio/Draft.md": None, "Studio/Old.md": "Plan", "Studio/Plan.md": "Draft"})
        # It knows both names now.
        await self.store.move("Studio/Plan.md", "Studio/Goals.md", [])
        self.assertEqual((self.root / "Studio/Goals.md").read_text(), "Draft")

    async def test_notes_renamed_in_git_while_odoo_is_away(self):
        for name in ("Ash", "Bay", "Cob"):
            self.write(f"Studio/{name}.md", name)
        self.reports.renew("key")
        await self.told()
        self.answer = OSError("away")
        for source, target in (("Ash", "Yew"), ("Bay", "Oak"), ("Oak", "Zinnia"), ("Cob", "Pine"), ("Pine", "Cob")):
            (self.root / f"Studio/{source}.md").rename(self.root / f"Studio/{target}.md")
            self.reports.renamed({f"Studio/{source}.md": f"Studio/{target}.md"})
        # Another note has the name that one of them left.
        self.write("Studio/Ash.md", "new")
        with self.assertLogs(reports._logger, "WARNING"):
            await self.told()
        # The service stops. Odoo is back, and takes one file at a time.
        await self.start()
        self.answer, self.reports.size = {"known": True}, 1
        with patch.object(reports, "FILES", 1):
            await self.told()
        said = [(note["path"].split("/")[1], note["text"], note.get("was")) for _key, notes in self.calls for note in notes]
        self.assertEqual({len(notes) for _key, notes in self.calls}, {1})
        self.assertCountEqual(said, [
            ("Yew.md", "Ash", ["Studio/Ash.md"]), ("Ash.md", "new", None), ("Zinnia.md", "Bay", ["Studio/Oak.md", "Studio/Bay.md"]),
            ("Bay.md", None, None), ("Cob.md", "Cob", ["Studio/Pine.md"]),
        ])
        # Odoo would give the note the text of the one that has its former name now.
        names = [name for name, _text, _was in said]
        self.assertLess(names.index("Yew.md"), names.index("Ash.md"))
        # It is told once, also after another stop.
        self.assertFalse(self.reports.names)
        await self.start()
        self.assertFalse(self.reports.names)

    async def test_a_former_name_is_of_the_first_note_that_left_it(self):
        def rename(source, target):
            (self.root / f"Studio/{source}.md").rename(self.root / f"Studio/{target}.md")
            self.reports.renamed({f"Studio/{source}.md": f"Studio/{target}.md"})

        for name in ("Plan", "Draft", "Inbox", "Ash", "Elm"):
            self.write(f"Studio/{name}.md", name)
        self.reports.renew("key")
        await self.told()
        # One takes the name that another one leaves.
        rename("Plan", "Older")
        rename("Draft", "Plan")
        # Odoo never hears of the second Inbox by that name.
        rename("Inbox", "March")
        self.write("Studio/Inbox.md", "second")
        rename("Inbox", "April")
        # The first move of this one was with its page open.
        await self.store.take_name("Studio/Ash.md", "Studio/Bay.md")
        rename("Bay", "Cob")
        # Odoo took this one, its answer was lost, and it gave another name since.
        rename("Elm", "Fir")
        self.reports.moved("Studio/Fir.md", "Studio/Oak.md")
        (self.root / "Studio/Fir.md").rename(self.root / "Studio/Oak.md")
        self.reports.size = 1
        with patch.object(reports, "FILES", 1):
            await self.told()
        calls = [{Path(note["path"]).stem: [Path(name).stem for name in note.get("was", ())] for note in notes if note["text"]} for _key, notes in self.calls]
        said = {name: was for call in calls for name, was in call.items()}
        self.assertEqual(said, {"Older": ["Plan"], "Plan": ["Draft"], "March": ["Inbox"], "April": [], "Cob": ["Bay", "Ash"], "Oak": []})
        # Those that are linked go in one call.
        self.assertTrue(any({"Older", "Plan"} <= call.keys() for call in calls))
        self.assertFalse(self.reports.names or self.store.untold())

    async def test_odoo_is_told_once_of_names_it_never_knew(self):
        self.write("Studio/Draft.md", "Draft")
        self.reports.renew("key")
        await self.told()
        # A new note has a name for a moment. One that Odoo knows takes it.
        self.write("Studio/Plan.md", "Plan")
        for source, target in (("Plan", "Old"), ("Draft", "Plan")):
            (self.root / f"Studio/{source}.md").rename(self.root / f"Studio/{target}.md")
            self.reports.renamed({f"Studio/{source}.md": f"Studio/{target}.md"})
        # And one has, with its page open, a name that the first note left.
        self.write("Studio/Inbox.md", "Inbox")
        (self.root / "Studio/Inbox.md").rename(self.root / "Studio/March.md")
        self.reports.renamed({"Studio/Inbox.md": "Studio/March.md"})
        self.write("Studio/Inbox.md", "second")
        await self.store.take_name("Studio/Inbox.md", "Studio/April.md")
        unknown = {"Studio/Old.md", "Studio/March.md"}
        self.answer = lambda notes: {"known": True, "new": [note["path"] for note in notes if note["path"] in unknown and not note.get("new")]}
        await self.told()
        said = [(Path(note["path"]).stem, note.get("was"), note.get("new")) for _key, notes in self.calls for note in notes if note["text"]]
        self.assertCountEqual(said, [
            ("Old", ["Studio/Plan.md"], None), ("Old", None, True), ("Plan", ["Studio/Draft.md"], None),
            ("March", ["Studio/Inbox.md"], None), ("March", None, True), ("April", None, None),
        ])
        # Another note may have that name in Odoo from now on.
        self.assertFalse(self.reports.names or self.store.untold())

    async def test_a_large_folder_renamed_in_git(self):
        for number in range(300):
            self.write(f"Studio/Old/{number}.md", f"note {number}")
        self.reports.renew("key")
        await self.told()
        (self.root / "Studio/Old").rename(self.root / "Studio/New")
        self.assertEqual(len(await self.told()), 600)
        for _key, notes in self.calls:
            names = [Path(note["path"]).name for note in notes]
            self.assertEqual({names.count(name) for name in names}, {2})

    async def test_a_folder_that_cannot_be_read_deletes_nothing(self):
        self.write("Studio/Idea.md", "one")
        self.reports.renew("key")
        await self.told()
        (self.root / "Studio").chmod(0)
        self.addCleanup((self.root / "Studio").chmod, 0o700)
        with self.assertRaises(PermissionError):
            await self.told()
        self.assertEqual(self.calls, [])

    async def test_a_call_has_a_size(self):
        for number in range(450):
            self.write(f"Studio/{number}.md", "x")
        self.reports.renew("key")
        self.assertEqual(len(await self.told()), 450)
        self.assertEqual([len(notes) for _key, notes in self.calls], [200, 200, 50])
        for name in ("a", "b", "c"):
            self.write(f"Studio/{name}.md", "\u00e9" * 500_000)
        self.write("Studio/huge.md", "x" * 3_000_000)
        said = await self.told()
        self.assertEqual(len(said["Studio/huge.md"]), reports.BYTES)
        for _key, notes in self.calls:
            self.assertLessEqual(sum(len(note["text"].encode()) for note in notes), reports.BYTES)

    async def test_when_each_file_changed(self):
        self.write("Studio/Idea.md", "one")
        self.write("Studio/Other.md", "one")
        await self.store.prepare()
        with patch.dict("os.environ", {"GIT_AUTHOR_DATE": "2026-01-02T03:04:05Z"}):
            await self.store.commit("")
        self.reports.renew("key")
        await self.told()
        self.assertEqual({note["at"] for note in self.calls[0][1]}, {1767323045})
        page = Page(self.store.room("Studio/Idea.md"))
        page.type("more ")
        page.room.save()
        await self.told(after=4, look=False)
        [note] = self.calls[0][1]
        self.assertAlmostEqual(note["at"], time.time(), delta=5)
        await self.store.commit("Studio/Idea.md")
        self.write("Studio/Other.md", "two")
        await self.store.prepare()
        with patch.dict("os.environ", {"GIT_AUTHOR_DATE": "2026-02-02T03:04:05Z"}):
            await self.store.commit("")
        await self.told()
        self.assertEqual([(note["path"], note["at"]) for note in self.calls[0][1]], [("Studio/Other.md", 1770001445)])


if __name__ == "__main__":
    unittest.main()
