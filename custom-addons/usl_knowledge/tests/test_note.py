import json
import time
from unittest.mock import patch

import requests

from odoo.exceptions import AccessError, MissingError, UserError
from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.usl_knowledge.models import live_service
from odoo.addons.usl_knowledge.models.knowledge_note import links, plain

from .test_canvas import CanvasCase


class NoteCase(CanvasCase):
    """The same two projects, with a few notes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Files = cls.env["usl.knowledge.canvas"]
        cls.kiln = cls.note("Kiln", "# Kiln\n\nIt heats to 1240 degrees.")
        cls.week = cls.note("Week", "See [[Kiln]] first.\n\nThen [the kiln](Kiln.md#Heat) again.")
        cls.secret = cls.note("Secret", "Only for us: [[Kiln]].", project=cls.private)

    @classmethod
    def note(cls, name, text="", place="", project=None):
        note = cls.Files.create({"name": name, "kind": "note", "place": place, "project_id": (project or cls.project).id})
        note.text = text
        return note

    def setUp(self):
        super().setUp()
        self.moved, self.said = [], []

        def move(env, old, path, edits, **said):
            self.moved.append((old, path, edits))
            self.said.append(said)

        mover = patch.object(live_service, "move", move)
        mover.start()
        self.addCleanup(mover.stop)

    def report(self, at=1798000000, **files):
        said = [{"path": path, "text": text, "at": at} for path, text in files.items()]
        answer = self.Files._take_report(said)
        # As the live service does.
        self.Files._take_report([{**file, "new": True} for file in said if file["path"] in answer["new"]])
        return answer["later"]


@tagged("post_install", "-at_install")
class TestNote(NoteCase):
    def test_a_note_has_the_name_of_its_file(self):
        self.assertEqual((self.kiln.path, self.kiln.kind, self.kiln.place), ("Demo studio/Kiln.md", "note", ""))
        self.assertEqual((self.canvas.kind, self.canvas.path), ("canvas", "Demo studio/Vision.canvas"))
        note = self.note("Budget: 50% / 100%?", place=" Meetings / 20:27/../")
        self.assertEqual((note.path, note.name, note.place), ("Demo studio/Meetings/20 27/Budget 50 100.md", "Budget 50 100", "Meetings/20 27"))
        self.assertEqual(self.note("kiln").name, "kiln 2")
        self.assertEqual(self.note("Vision").path, "Demo studio/Vision.md", "a note next to a canvas of the same name")
        self.assertEqual(self.note("").with_context(lang="en_US").name, "Untitled")

    def test_only_who_opens_the_project_sees_a_note(self):
        Files = self.Files.with_user(self.outsider)
        self.assertEqual(Files.search([("kind", "=", "note")]), self.kiln | self.week)
        self.assertFalse(Files.search([("search_text", "ilike", "Only for us")]))
        for method in ("open_info", "open_session", "read_mentions"):
            with self.assertRaises(AccessError):
                getattr(self.secret.with_user(self.outsider), method)()
        with self.assertRaises(AccessError):
            self.secret.with_user(self.outsider).name = "Known"
        kiln = self.kiln.with_user(self.outsider)
        self.assertEqual([one["name"] for one in kiln.read_mentions()], ["Week"])
        self.assertEqual(kiln.resolve(["Secret", "Nowhere"]), [False, False])
        # Its projects are those of whoever asks.
        self.private.message_subscribe(self.member.partner_id.ids)
        self.assertEqual({one["name"] for one in self.kiln.with_user(self.member).read_mentions()}, {"Week", "Secret"})

    def test_links_of_a_note(self):
        text = "\n".join([
            "[[One]] ![[Two#Part|two]] [[Three\\|in a table]] [[#Here]]",
            "[four](Four.md) [five](<With space/Five.md#x>) [six](six%20(b).md \"Title\") [web](https://example.com/a.md) [odoo](/odoo/1)",
            "[Console](http://[server]:9000/) [Intranet](https://[votre-domaine]/page)",
            "`[[Not this]]` ``[[nor`this]]``",
            "```", "[[Nor this]]", "```",
            "[[Seven|`code`]]", "", "```x``` [[Nine]]", "", "``[[Eight]]`", "", "Press ` first", "", "[[Ten]]", "", "` again",
        ])
        found = list(links(text))
        self.assertEqual([link.target for link in found], ["One", "Two", "Three", "Seven", "Nine", "Eight", "Ten", "Four.md", "With space/Five.md", "six (b).md"])
        self.assertEqual(
            [link.rename("New/Name") for link in found],
            ["[[New/Name]]", "[[New/Name#Part|two]]", "[[New/Name\\|in a table]]", "[[New/Name|`code`]]", "[[New/Name]]", "[[New/Name]]", "[[New/Name]]", "](New/Name)", "](<New/Name#x>)", "](New/Name \"Title\")"],
        )
        self.assertTrue(all(link.markup in text for link in found))

    def test_a_link_leads_where_obsidian_goes(self):
        near = self.note("Kiln", place="Rooms")
        beside = self.note("Shelf", place="Rooms")
        other = self.note("Kiln", project=self.env["project.project"].create({"name": "Other"}))
        cases = {
            (self.week, "Kiln"): self.kiln,
            (self.week, "kiln.md"): self.kiln,
            (beside, "Kiln"): near,
            (beside, "../Kiln.md"): self.kiln,
            (self.week, "Rooms/Kiln"): near,
            (self.week, "Demo studio/Rooms/Kiln"): near,
            (self.week, "vault/shared/Demo studio/Kiln"): self.kiln,
            (self.week, "Other/Kiln"): other,
            (self.week, "Vision.canvas"): self.canvas,
            (self.week, "Vision"): self.Files,
            (self.week, "Elsewhere/Kiln"): self.Files,
        }
        for (note, target), wanted in cases.items():
            self.assertEqual(self.Files._find([target], note.path)[target], wanted, f"{note.path}: {target}")
        # Accents written in one letter or in two are the same name.
        summer = self.note("Été")
        self.assertEqual(self.week.resolve(["E\u0301te\u0301"])[0]["id"], summer.id)
        inside = self.note("Kiln", place="Été")
        inside.path = "Demo studio/E\u0301te\u0301/Kiln.md"
        for target in ("Kiln", "./Kiln.md"):
            self.assertEqual(self.Files._find([target], "Demo studio/E\u0301te\u0301/Shelf.md")[target], inside)

    def test_links_follow_a_new_name(self):
        secret = self.secret.with_user(self.member)
        # The one of a closed project keeps its former name in the links of the others.
        self.private.message_subscribe(self.member.partner_id.ids)
        shown = self.note("Shown", "[[Secret]]")
        secret.name = "The end of the shop"
        self.assertEqual((shown.text, self.moved.pop()[2], self.said.pop()["apart"]), ("[[Secret]]", [], ["Demo studio"]))
        secret.name = "Secret"
        self.moved.clear()
        self.private.message_unsubscribe(self.member.partner_id.ids)
        self.kiln.with_user(self.member).name = "Big kiln (blue)"
        self.assertEqual((self.kiln.path, self.kiln.name), ("Demo studio/Big kiln (blue).md", "Big kiln (blue)"))
        [(old, new, edits)] = self.moved
        self.assertEqual((old, new), ("Demo studio/Kiln.md", self.kiln.path))
        self.assertCountEqual(edits, [
            {"path": self.week.path, "old": "[[Kiln]]", "new": "[[Big kiln (blue)]]"},
            {"path": self.week.path, "old": "](Kiln.md#Heat)", "new": "](Big%20kiln%20%28blue%29.md#Heat)"},
            # Also for those who can open it: the person who renames does not know.
            {"path": self.secret.path, "old": "[[Kiln]]", "new": "[[Big kiln (blue)]]"},
        ])
        with self.assertRaises(AccessError):
            secret.read(["name"])
        self.assertEqual(self.week.text, "See [[Big kiln (blue)]] first.\n\nThen [the kiln](Big%20kiln%20%28blue%29.md#Heat) again.")
        self.assertEqual(self.week.resolve(["Big kiln (blue)"])[0]["id"], self.kiln.id)
        # Accents as people and Obsidian write them.
        self.week.text = "[one](Plan%20général.md) [two](Plan%20g%C3%A9n%C3%A9ral.md)"
        plan = self.note("Plan général")
        self.assertEqual([one["name"] for one in plan.read_mentions()], ["Week"])
        plan.name = "Été (2)"
        self.assertEqual(self.week.text, "[one](Été%20%282%29.md) [two](Été%20%282%29.md)")

    def test_links_follow_to_another_folder(self):
        shelf = self.note("Shelf", "[up](../Kiln.md) [[Kiln]] [[Demo studio/Kiln]] [near](Lamp.md)", place="Rooms")
        self.note("Lamp", place="Rooms")
        self.kiln.place = "Heat/Big"
        self.assertEqual(self.kiln.path, "Demo studio/Heat/Big/Kiln.md")
        self.assertEqual(shelf.text, "[up](../Heat/Big/Kiln.md) [[Kiln]] [[Demo studio/Heat/Big/Kiln]] [near](Lamp.md)")
        shelf.place = ""
        self.assertEqual(shelf.text.split(" ")[0], "[up](Heat/Big/Kiln.md)")
        self.assertEqual(self.moved[-1][:2], ("Demo studio/Rooms/Shelf.md", "Demo studio/Shelf.md"))
        # Nor does a link say that a note its readers cannot open has the new name.
        self.note("Hearth", project=self.private)
        self.kiln.name = "Hearth"
        self.assertIn("[[Hearth]]", self.week.text)
        # The new name is not enough any more when another note has it.
        self.note("Oven")
        self.kiln.name = "Oven"
        self.assertIn("[[Demo studio/Heat/Big/Oven]]", self.week.text)

    def test_links_to_another_note_stay_when_one_takes_its_name(self):
        light = self.note("Light", place="Rooms")
        lamp = self.note("Lamp", "[[Light]]", place="Heat")
        shelf = self.note("Shelf", "[[Light]] [it](Light.md#Top) [[Rooms/Light]] [[Lamp]]", place="Heat")
        beside = self.note("Beside", "[[Light]] ![[Light]]", place="Rooms")
        hidden = self.note("Hidden", "[[Light]]", project=self.private)
        lamp.name = "Light"
        self.assertEqual(shelf.text, "[[Demo studio/Rooms/Light]] [it](Demo%20studio/Rooms/Light.md#Top) [[Rooms/Light]] [[Light]]")
        self.assertEqual((lamp.text, beside.text), ("[[Demo studio/Rooms/Light]]", "[[Light]] ![[Light]]"))
        self.assertEqual([one["id"] for one in shelf.resolve(["Demo studio/Rooms/Light", "Rooms/Light", "Light"])], [light.id, light.id, lamp.id])
        self.assertEqual(hidden.text, "[[Demo studio/Rooms/Light]]")
        # Nothing says that a note its readers cannot open has the same name.
        notice = self.note("Notice", "[[Secret]] [[Beside]]", place="Heat")
        beside.write({"name": "Secret", "place": "Heat"})
        self.assertEqual(notice.text, "[[Secret]] [[Secret]]")
        self.note("Loud", project=self.private).name = "Lamp"
        self.assertEqual(shelf.text.split(" ")[-1], "[[Light]]")

    def test_links_in_code_stay(self):
        self.week.text = "[[Kiln]] `[[Kiln]]`\n```\n[[Kiln]]\n```"
        self.kiln.name = "Oven"
        self.assertEqual(self.week.text, "[[Oven]] `[[Kiln]]`\n```\n[[Kiln]]\n```")

    def test_a_note_that_moves_keeps_its_links(self):
        """Its links lead to the same notes, also where another one with that name is nearer."""
        near = self.note("Lamp", place="Rooms")
        self.note("Lamp")
        shelf = self.note("Shelf", "[light](Lamp.md) [[Lamp#Heat|it]] [[Week]] [[Shelf#Top]] `[[Lamp]]`", place="Rooms")
        shelf.place = ""
        self.assertEqual(shelf.text, "[light](Demo%20studio/Rooms/Lamp.md) [[Demo studio/Rooms/Lamp#Heat|it]] [[Week]] [[Shelf#Top]] `[[Lamp]]`")
        self.assertEqual(shelf.resolve(["Demo studio/Rooms/Lamp"])[0]["id"], near.id)
        shelf.name = "Rack"
        self.assertIn("[[Week]] [[Rack#Top]]", shelf.text)
        # The new link of one is what another one was.
        self.note("Bowl", place="Heat/Heat")
        self.note("Bowl", place="Heat/Heat/Heat")
        both = self.note("Both", "[one](Heat/Bowl.md) [two](Heat/Heat/Bowl.md)", place="Heat")
        both.place = ""
        self.assertEqual(both.text, "[one](Heat/Heat/Bowl.md) [two](Heat/Heat/Heat/Bowl.md)")

    def test_a_name_that_is_taken_changes_nothing(self):
        for name in ("Week", "week"):
            with self.assertRaisesRegex(UserError, "(?i)week"):
                self.kiln.name = name
        with self.assertRaises(UserError):
            self.kiln.place = "/".join(["A long folder " * 5] * 4)
        with self.assertRaisesRegex(UserError, "too long"):
            self.note("New", place="/".join(["A long folder " * 5] * 4))
        # Accents and spaces count as on the disk.
        self.assertEqual(self.note("é" * 48, place="à côté " * 9).name, "é" * 48)
        self.assertFalse(self.moved)
        self.kiln.name = "Kiln"
        self.assertFalse(self.moved, "the same name")
        with self.assertRaisesRegex(UserError, "one note at a time"):
            (self.kiln | self.week).write({"place": "Archive"})
        self.assertFalse(self.moved)
        self.kiln.name = "KILN"
        self.assertEqual(self.moved[0][:2], ("Demo studio/Kiln.md", "Demo studio/KILN.md"))

    def test_nothing_moves_when_the_service_does_not_answer(self):
        self.doCleanups()
        away = {"side_effect": requests.ConnectionError("away")}
        for answer in (away, {"return_value": self.answer(409)}, {"return_value": self.answer(503)}):
            with (
                patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live"}), patch.object(requests, "post", **answer),
                self.assertLogs("odoo.addons.usl_knowledge", "WARNING") if answer.get("return_value", self.answer(500)).status_code != 409 else self.assertNoLogs("odoo.addons.usl_knowledge", "WARNING"),
                self.assertRaises(UserError), self.cr.savepoint(),
            ):
                self.kiln.name = "Oven"
            self.assertEqual((self.kiln.path, self.week.text[:12]), ("Demo studio/Kiln.md", "See [[Kiln]]"))

    def answer(self, status):
        answer = requests.Response()
        answer.status_code = status
        return answer

    def test_what_files_say_reaches_odoo(self):
        later = self.report(**{
            "Demo studio/Kiln.md": "It heats to 1300.", "Demo studio/Ideas/New.md": "Hello",
            "Nobody/Lost.md": "?", "Loose.md": "?", "Demo studio/Vision.canvas": "Two words",
        })
        self.assertEqual(later, ["Nobody/Lost.md"])
        self.assertEqual((self.kiln.text, str(self.kiln.changed_at)), ("It heats to 1300.", "2026-12-23 04:26:40"))
        new = self.Files.search([("path", "=", "Demo studio/Ideas/New.md")])
        self.assertEqual((new.name, new.place, new.project_id, new.text), ("New", "Ideas", self.project, "Hello"))
        self.assertEqual(self.canvas.text, "Two words")
        # A note that is gone leaves; made again, it is the same one.
        self.report(**{new.path: None, self.canvas.path: None})
        self.assertEqual((new.active, new.project_id, self.canvas.active), (False, self.env["project.project"], True))
        self.assertIn(new, self.Files._deleted_in("Demo studio"))
        self.report(**{new.path: "Back"})
        self.assertEqual((new.active, new.project_id, new.text), (True, self.project, "Back"))

    def test_what_was_deleted_stays_deleted_when_the_service_starts_again(self):
        self.report(**{self.kiln.path: "Heat", self.week.path: "Days", self.canvas.path: "Two words"})
        old = self.Files.create({"name": "Old", "project_id": self.project.id})
        gone = self.kiln | self.week | self.canvas | old
        paths = gone.mapped("path")
        gone.unlink()
        self.report(**dict(zip(paths, ["Heat", "Days", "Two words", "Deleted before Odoo kept what a canvas says"], strict=True)))
        self.assertEqual((gone.mapped("active"), gone.project_id), ([False] * 4, self.env["project.project"]))
        # What was written just before the deletion, and comes late.
        self.report(**{self.kiln.path: "Heat."})
        self.assertFalse(self.kiln.active)
        # Somebody went on writing in the page they had open.
        self.report(at=time.time() + 5, **{self.kiln.path: "Heat, and more", self.canvas.path: "Three more words"})
        self.assertEqual((self.kiln | self.canvas).mapped("project_id"), self.project)
        self.assertEqual((self.kiln.text, self.week.active), ("Heat, and more", False))
        # Its file is gone, and somebody makes it again.
        deleted_at = self.week.deleted_at
        self.report(**{self.week.path: None})
        self.assertEqual(self.week.deleted_at, deleted_at)
        self.report(**{self.week.path: "Days"})
        self.assertTrue(self.week.active)

    def test_a_note_renamed_in_obsidian_stays_the_same(self):
        self.report(**{"Demo studio/Kiln.md": None, "Demo studio/Rooms/Oven.md": self.kiln.text, "Demo studio/Empty.md": ""})
        self.assertEqual((self.kiln.path, self.kiln.name, self.kiln.place), ("Demo studio/Rooms/Oven.md", "Oven", "Rooms"))
        self.assertTrue(self.kiln.active)
        # Changed at once: the service says the names it had.
        self.Files._take_report([{"path": "Demo studio/Stove.md", "text": "Shorter", "at": 0, "was": ["Demo studio/Hob.md", self.kiln.path]}])
        self.assertEqual((self.kiln.path, self.kiln.name, self.kiln.text, self.kiln.active), ("Demo studio/Stove.md", "Stove", "Shorter", True))
        # Its former name is gone in a report of its own, before or after the one with its new name.
        for gone_first in (True, False):
            old, path = self.kiln.path, f"Demo studio/Hearth {gone_first}.md"
            said = [{"path": old, "text": None, "at": 0}, {"path": path, "text": f"Longer {gone_first}", "at": 0, "was": [old]}]
            for file in said if gone_first else reversed(said):
                self.assertEqual(self.Files._take_report([file]), {"later": [], "new": []})
            self.assertEqual((self.kiln.path, self.kiln.text, self.kiln.active, self.kiln.project_id), (path, f"Longer {gone_first}", True, self.week.project_id))
        # Never into the project of somebody else.
        self.report(**{"Private/Oven.md": self.kiln.text, self.kiln.path: None})
        self.assertFalse(self.kiln.active)
        self.assertEqual(self.Files.search([("path", "=", "Private/Oven.md")]).project_id, self.private)

    def test_a_note_renamed_here_while_its_report_is_on_its_way(self):
        old = self.kiln.path
        self.kiln.name = "Oven"
        said = {"path": old, "text": "It heats", "at": 0}
        self.assertEqual(self.Files._take_report([said]), {"later": [], "new": [old]})
        self.assertFalse(self.Files.search([("path", "=", old)]))
        # The live service read it again: there is another file with this name.
        self.assertEqual(self.Files._take_report([{**said, "new": True}]), {"later": [], "new": []})
        self.assertEqual(self.Files.search([("path", "=", old)]).text, "It heats")

    def test_a_note_takes_in_git_the_name_of_a_deleted_one(self):
        self.week.unlink()
        self.report(**{self.kiln.path: "Heat"})
        old = self.kiln.path
        self.Files._take_report([{"path": old, "text": None, "at": 0}, {"path": "Demo studio/Week.md", "text": "Heat, and more", "at": 0, "was": [old]}])
        self.assertEqual((self.kiln.path, self.kiln.text, self.kiln.active), ("Demo studio/Week.md", "Heat, and more", True))
        self.assertEqual((self.week.path, self.week.active), ("Demo studio/Week 2.md", False))
        # Nobody had it open: only its text tells.
        shelf = self.note("Shelf", "Of oak")
        self.report(**{shelf.path: None, "Demo studio/Week 2.md": "Of oak"})
        self.assertEqual((shelf.path, shelf.active, self.week.active), ("Demo studio/Week 2.md", True, False))

    def test_notes_take_in_git_the_names_of_each_other(self):
        """All of it happened before Odoo was told."""
        kiln, week, start = self.kiln, self.week, "Demo studio/"
        self.report(**{kiln.path: "Heat", week.path: "Days"})

        def report(**files):
            said = [{"path": f"{start}{name}.md", "text": text, "at": 0, "was": [f"{start}{name}.md" for name in was]} for name, (text, *was) in files.items()]
            for _time in range(2):
                answer = self.Files._take_report(said)["new"]
                said = [{**file, "new": True} for file in said if file["path"] in answer]
            return {file.path.removeprefix(start).removesuffix(".md"): file for file in self.Files.search([("path", "in", [f"{start}{name}.md" for name in files])])}

        # Another file took the name.
        found = report(Kiln=("Cold",), Oven=("Heat", "Kiln"))
        self.assertEqual((found["Oven"], found["Kiln"].text, found["Oven"].text, kiln.name), (kiln, "Cold", "Heat", "Oven"))
        cold = found["Kiln"]
        # One takes the name that another one leaves, whichever comes first.
        found = report(Kiln=(None,), Oven=("Cold", "Kiln"), Week=("Heat", "Oven"), Year=("Days", "Week"))
        self.assertEqual(found, {"Oven": cold, "Week": kiln, "Year": week})
        found = report(Year=("Heat", "Week"), Week=("Days", "Year"))
        self.assertEqual(found, {"Year": kiln, "Week": week})
        self.assertEqual((kiln.text, week.text, cold.text), ("Heat", "Days", "Cold"))
        # One takes the name of another one that is gone.
        found = report(Year=(None,), Week=("Heat", "Year"))
        self.assertEqual((found, week.active, week.project_id), ({"Week": kiln}, False, self.env["project.project"]))
        # The answer was lost, and somebody made a note with the former name.
        new = self.Files.with_user(self.member).create({"name": "Year", "kind": "note", "project_id": self.project.id})
        found = report(Year=(None,), Week=("Heat", "Year"))
        self.assertEqual((found["Week"], new.path, kiln.active), (kiln, "Demo studio/Year.md", True))

    def test_a_new_note_with_the_name_of_one_from_git(self):
        self.report(**{self.kiln.path: "Heat"})
        new = self.Files.with_user(self.member).create({"name": "Oven", "kind": "note", "project_id": self.project.id})
        self.Files._take_report([{"path": self.kiln.path, "text": None, "at": 0}, {"path": new.path, "text": "Heat", "at": 0, "was": [self.kiln.path]}])
        self.assertEqual((self.kiln.name, self.kiln.text, new.name, new.active), ("Oven", "Heat", "Oven 2", True))

    def test_a_note_that_outlived_its_deletion_is_back(self):
        """Somebody changed it in Git before the deletion, and sent that after it."""
        self.report(**{self.kiln.path: "Heat"})
        self.kiln.unlink()
        since = self.kiln._gone_since()
        said = {"path": self.kiln.path, "text": "Heat, from the train", "at": since - 300}
        for more in ({}, {"stays": since - 60}):
            self.Files._take_report([{**said, **more}])
            self.assertFalse(self.kiln.active)
        self.Files._take_report([{**said, "stays": since}])
        self.assertEqual((self.kiln.active, self.kiln.text), (True, "Heat, from the train"))

    def test_a_note_nobody_opened_has_no_file_yet(self):
        new = self.Files.with_user(self.member).create({"name": "Idea", "kind": "note", "project_id": self.project.id})
        new.name = "Thought"
        self.assertTrue(self.said.pop()["new"])
        self.report(**{new.path: ""})
        new.name = "Idea"
        self.assertFalse(self.said.pop()["new"])
        new.rename(name="")
        self.assertEqual((new.name, new.path), ("Idea", "Demo studio/Idea.md"))

    def test_a_page_of_a_note(self):
        kiln = self.kiln.with_user(self.member)
        self.assertEqual({key: kiln.open_info()[key] for key in ("name", "kind", "place", "text", "write", "delete")}, {
            "name": "Kiln", "kind": "note", "place": "", "text": "# Kiln\n\nIt heats to 1240 degrees.", "write": True, "delete": False,
        })
        self.assertEqual(kiln.rename(name="Oven: big"), {"name": "Oven big", "place": ""})
        self.assertEqual(kiln.rename(place="Rooms/ Back "), {"name": "Oven big", "place": "Rooms/Back"})
        self.assertEqual(kiln.read_places(), ["Rooms", "Rooms/Back"])
        # The page of somebody else learns it with its next pass.
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live"}):
            session = self.kiln.with_user(self.outsider).open_session()
        self.assertEqual((session["name"], session["place"]), ("Oven big", "Rooms/Back"))
        # Next to the note that leads to it, or where the link says.
        self.assertEqual(self.Files.browse(kiln.new_note("Shelf")["id"]).path, "Demo studio/Rooms/Back/Shelf.md")
        self.assertEqual(self.Files.browse(kiln.new_note("Demo studio/Ideas/Lamp.md")["id"]).path, "Demo studio/Ideas/Lamp.md")
        for target, path in {"../Bench.md": "Rooms/Bench.md", "./Bench": "Rooms/Back/Bench.md", "../../Tools/Bench": "Tools/Bench.md", "../../../Bench": "Rooms/Back/Bench 2.md"}.items():
            made = kiln.new_note(target)
            self.assertEqual(self.Files.browse(made["id"]).path, f"Demo studio/{path}")
            if not target.startswith("../../../"):
                self.assertEqual(kiln.resolve([target])[0], made)

    def test_a_page_on_a_note_that_somebody_deletes(self):
        kiln, secret, canvas = [file.with_user(self.outsider) for file in (self.kiln, self.secret, self.canvas)]
        (self.kiln | self.secret | self.canvas).unlink()
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live"}):
            session = kiln.open_session()
            self.assertEqual((session["name"], bool(session["token"])), ("Kiln", True))
            for file in (secret, canvas, self.Files.browse(self.canvas.id + 1000).with_user(self.outsider)):
                with self.assertRaises((AccessError, MissingError)):
                    file.open_session()
            # Who follows the project and has no right to its notes does not get one because it is deleted.
            self.project.write({"privacy_visibility": "portal"})
            portal = new_test_user(self.env, "note-portal", groups="base.group_portal")
            self.project.message_subscribe(portal.partner_id.ids)
            for person in (portal, new_test_user(self.env, "note-plain", groups="base.group_user")):
                self.project.with_user(person).check_access("read")
                with self.assertRaises(AccessError):
                    self.kiln.with_user(person).open_session()
        with self.assertRaises(AccessError):
            kiln.open_info()

    def test_names_to_link_to(self):
        self.note("Kiln", place="Rooms")
        said = {one["link"]: one["name"] for one in self.week.with_user(self.outsider).suggest("kil")}
        self.assertEqual(said, {"Demo studio/Kiln": "Kiln", "Demo studio/Rooms/Kiln": "Kiln"}, "two of the same name say where they are")
        self.assertEqual(self.week.with_user(self.outsider).suggest("visi"), [{"name": "Vision", "link": "Vision.canvas"}], "nothing says that a hidden one has this name")
        self.assertFalse(self.week.with_user(self.outsider).suggest("Secret"))
        self.assertEqual(self.kiln.suggest("Week"), [{"name": "Week", "link": "Week"}])
        self.note("Vente 2027", project=self.private)
        self.note("Tente")
        self.assertEqual([one["name"] for one in self.kiln.suggest("vente")], ["Vente 2027", "Tente"], "names typed with no mistake come first")

    def test_records_of_a_note(self):
        site = self.kiln.get_base_url()
        contact = self.env["res.partner"].create({"name": "Glass maker", "email": "glass@example.com"})
        links = [f"{site}/odoo/project.task/{self.task.id}", f"{site}/odoo/project.task/{self.hidden.id}", f"{site}/odoo/res.partner/{contact.id}"]
        task, hidden, maker, *others = self.Files.with_user(self.outsider).read_links([*links, f"{site}/odoo/settings", f"https://example.com/odoo/project.task/{self.task.id}"])
        self.assertEqual((task["name"], task["stage"]["name"], maker["name"], maker["label"]), ("Plan the week", "Ideas", "Glass maker", f"Contact #{contact.id}"))
        self.assertEqual(hidden, {"model": "project.task", "id": self.hidden.id, "hidden": True})
        self.assertEqual(others, [None, None])
        # What the file says is for everyone who opens the note, and for Git.
        own = self.env["project.task"].with_user(self.member).create({"name": "Buy a present", "project_id": False})
        said = self.week.with_user(self.member).read_links([f"{site}/odoo/project.task/{own.id}", links[0]])
        self.assertEqual([one["label"] for one in said], [f"Task #{own.id}", "Plan the week"])
        # Addresses that are none stop nothing.
        odd = f"https://exemple.com：a http://[server]:9000/ {site}/odoo/project.task/99999999999"
        self.report(**{self.kiln.path: odd})
        self.assertEqual((self.kiln.text, self.kiln.record_ids), (odd, self.env["usl.knowledge.record"]))
        self.assertEqual(self.week.read_links(odd.split()), [None, None, None])
        # A page that shows a task hears of its changes, and of nothing else.
        self.report(**{self.week.path: f"[Task]({links[0]}) [Maker]({links[2]}) https://example.com/odoo/project.task/{self.hidden.id}"})
        self.assertEqual({(one.res_model, one.res_id) for one in self.week.record_ids}, {("project.task", self.task.id), ("res.partner", contact.id)})
        [event] = self.announced(lambda: self.task.write({"stage_id": self.stages[1].id}))
        self.assertEqual((event["id"], event["paths"], event["still"]), (self.task.id, [self.week.path], [self.week.path]))
        # The button of the task counts what this person can open.
        self.report(**{self.secret.path: links[0]})
        for person, count in ((self.outsider, 1), (self.env.ref("base.user_admin"), 2)):
            self.env.invalidate_all()
            self.assertEqual(self.task.with_user(person).usl_canvas_count, count)
        self.report(**{self.week.path: "Nothing any more", self.secret.path: ""})
        self.assertFalse(self.week.record_ids)
        self.assertFalse(self.announced(lambda: self.task.write({"stage_id": self.stages[0].id})))

    def test_any_record_can_be_chosen(self):
        self.env["res.partner"].create({"name": "Weekly paper"})
        found = {(one["model"], one["name"]) for one in self.week.with_user(self.outsider).search_records("week")}
        self.assertLessEqual({("project.task", "Plan the week"), ("res.partner", "Weekly paper")}, found)
        self.assertEqual([one["name"] for one in self.week.search_records()], ["Plan the week"])
        self.assertFalse([one for one in self.week.with_user(self.outsider).search_records("Not for everyone") if one["model"] == "project.task"])

    def test_a_card_shows_words(self):
        text = "---\ntags: [a]\n---\n# Title\n\n> [!note] **Bold** and _soft_ words\n- [x] See [[Folder/Kiln|the kiln]] or [this](a.md)\n\n```js\ncode()\n```\n![[image.png]]\n| a | b |\n|---|---|\n| snake_case | 2 * 3 |"
        self.assertEqual(plain(text), "Bold and soft words\nSee the kiln or this\ncode()\na b\nsnake_case 2 * 3")
        # Signs that nothing closes take no longer than words.
        start = time.process_time()
        for odd in ("[", "[[a", "![", "[](", "![](", "<!--", "a/", "%%", "`", "](", "<"):
            plain(f"[[{odd * 30000}")
            list(links(f"[[{odd * 30000}"))
        self.assertLess(time.process_time() - start, 10)


@tagged("post_install", "-at_install")
class TestReport(HttpCase, NoteCase):
    def test_only_the_live_service_reports(self):
        def send(token):
            call = {"params": {"token": token, "notes": [{"path": self.kiln.path, "text": "Changed", "at": time.time()}]}}
            return self.url_open("/usl_knowledge/notes", json.dumps(call), headers={"Content-Type": "application/json"}).json()["result"]

        for token in ("", "wrong", live_service._sign(self.env, {"aud": "canvas"}, 60)):
            self.assertEqual(send(token), {"known": False})
        self.assertNotEqual(self.kiln.text, "Changed")
        self.assertEqual(send(live_service._sign(self.env, {"aud": "report"}, 60)), {"known": True, "later": [], "new": []})
        self.kiln.invalidate_recordset()
        self.assertEqual(self.kiln.text, "Changed")
