import time
from unittest.mock import patch

import requests
from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http.session import SessionExpiredException
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.usl_knowledge.controllers.obsidian import CANVAS_METHODS
from odoo.addons.usl_knowledge.models import knowledge_canvas, live_service


class CanvasCase(TransactionCase):
    """Two projects, one of them private, with a canvas each."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.member = new_test_user(cls.env, "canvas-member", groups="project.group_project_user")
        cls.outsider = new_test_user(cls.env, "canvas-outsider", groups="project.group_project_user")
        cls.project, cls.private = cls.env["project.project"].create(
            [
                {"name": "Demo: studio", "privacy_visibility": "employees"},
                {"name": "Private", "privacy_visibility": "followers"},
            ]
        )
        cls.stages = cls.env["project.task.type"].create(
            [{"name": name, "project_ids": [(4, cls.project.id)]} for name in ("Ideas", "Doing")]
        )
        cls.task, cls.hidden = cls.env["project.task"].create(
            [
                {"name": "Plan the week", "project_id": cls.project.id, "stage_id": cls.stages[0].id},
                {"name": "Not for everyone", "project_id": cls.private.id},
            ]
        )
        cls.canvas, cls.private_canvas = cls.env["usl.knowledge.canvas"].create(
            [{"name": "Vision", "project_id": cls.project.id}, {"name": "Vision", "project_id": cls.private.id}]
        )

    def refs(self, *tasks):
        return [{"model": "project.task", "id": task.id} for task in tasks]

    def milestones(self, project, *names):
        project.allow_milestones = True
        return self.env["project.milestone"].create([{"name": name, "project_id": project.id} for name in names])

    def announced(self, change):
        """Run a change, commit it, and return what canvases were told."""
        self.env.flush_all()
        with patch.object(live_service, "announce") as announce, patch("time.time", return_value=5.0):
            change()
            self.env.cr.postcommit.run()
        return [event for call in announce.call_args_list for event in call.args[1]]


@tagged("post_install", "-at_install")
class TestCanvas(CanvasCase):
    def test_a_page_acts_only_for_who_opened_it(self):
        calls = {
            "open_info": (), "open_session": (), "read_records": ([],), "preview_link": ("https://example.com",),
            "search_records": (), "create_record": ("Mine",), "set_field": ("project.task", self.task.id, "stage_id", self.stages[1].id),
            "read_comments": (), "add_comment": ("Here", False, 0, 0), "change_tasks": ([{"id": self.task.id, "field": "priority", "value": "1", "known": ["0"], "since": "2029-01-01 00:00:00"}],), "search_people": ("a",),
        }
        self.assertEqual(calls.keys(), CANVAS_METHODS)
        canvas = self.canvas.with_user(self.member)
        name = self.env.cr.dbname
        for method, args in calls.items():
            for person in (f"{name}/{self.outsider.id}", f"other/{self.member.id}"):
                with self.assertRaises(SessionExpiredException, msg=method):
                    getattr(canvas.with_context(usl_knowledge_person=person), method)(*args)
        self.assertEqual(self.task.stage_id, self.stages[0])
        self.assertFalse(self.env["project.task"].search([("name", "=", "Mine")]))
        canvas.with_context(usl_knowledge_person=f"{name}/{self.member.id}").set_field(*calls["set_field"])
        self.assertEqual(self.task.stage_id, self.stages[1])

    def test_file_follows_project_and_name(self):
        self.assertEqual(self.canvas.path, "Demo studio/Vision.canvas")
        for path in ("../secret.canvas", "/etc/passwd", "a/.git/x.canvas", "a//b.canvas"):
            with self.assertRaises(ValidationError):
                self.env["usl.knowledge.canvas"].create({"name": "x", "project_id": self.project.id, "path": path})

    def test_a_long_name_still_makes_a_file(self):
        project = self.env["project.project"].create({"name": "Très long " * 40})
        names = ["Équipe " * 50, "Équipe " * 50, "👋" * 100, "50% / 100%"]
        canvases = self.env["usl.knowledge.canvas"].create([{"name": name, "project_id": project.id} for name in names])
        self.assertEqual(len(set(canvases.mapped("path"))), len(names))
        self.assertEqual(canvases[3].path.split("/")[1], "50 100.canvas")
        for canvas in canvases:
            # The longest name the live service makes from it, on one disk.
            state = canvas.path.replace("/", "%2F") + ".2026-12.unreadable-1766444400000000000"
            self.assertLessEqual(len(state.encode()), 255, canvas.path)

    def test_a_canvas_never_opens_the_file_of_another(self):
        Canvas = self.env["usl.knowledge.canvas"].with_user(self.member)
        with self.assertRaises(AccessError):
            self.canvas.with_user(self.member).path = self.private_canvas.path
        asked = Canvas.create({"name": "vision", "project_id": self.project.id, "path": self.private_canvas.path})
        self.assertEqual(asked.path, "Demo studio/vision 2.canvas")

        manager = new_test_user(self.env, "canvas-manager", groups="project.group_project_manager")
        self.canvas.with_user(self.member).read_records(self.refs(self.task), True)
        self.canvas.with_user(manager).unlink()
        for user in (self.member, manager):
            seen = Canvas.with_user(user).with_context(active_test=False).search([("path", "=", self.canvas.path)])
            self.assertFalse(seen)
        self.assertFalse(self.announced(lambda: self.task.write({"name": "Plan the month"})))
        self.assertEqual(Canvas.create({"name": "Vision", "project_id": self.project.id}).path, "Demo studio/Vision 3.canvas")

    def test_projects_with_the_same_name_do_not_share_a_folder(self):
        twin = self.env["project.project"].create({"name": "demo: Studio"})
        one, two = self.env["usl.knowledge.canvas"].create([{"name": name, "project_id": twin.id} for name in ("Vision", "Plan")])
        self.assertEqual((one.path, two.path), ("demo Studio 2/Vision.canvas", "demo Studio 2/Plan.canvas"))
        again = self.env["usl.knowledge.canvas"].create({"name": "Plan", "project_id": self.project.id})
        self.assertEqual(again.path, "Demo studio/Plan.canvas")
        # The images of a deleted canvas stay out of reach of the next project.
        (one | two).unlink()
        third = self.env["project.project"].create({"name": "demo: Studio"})
        self.assertEqual(self.env["usl.knowledge.canvas"].create({"name": "Vision", "project_id": third.id}).path, "demo Studio 3/Vision.canvas")

    def test_two_projects_never_take_the_same_folder_at_once(self):
        twin = self.env["project.project"].create({"name": "demo: Studio 2"})
        other = self.env["project.project"].create({"name": "Demo studio 2"})
        Canvas = self.env["usl.knowledge.canvas"]
        Canvas.create({"name": "Vision", "project_id": twin.id})
        # What a request that started just before sees: nobody has this folder yet.
        with (
            patch.object(type(Canvas), "_used_paths", return_value={}),
            mute_logger("odoo.sql_db"),
            self.assertRaises(IntegrityError),
        ):
            Canvas.create({"name": "Plan", "project_id": other.id})

    def test_any_project_has_several_canvases(self):
        for name in ("Étude", "İstanbul", "ΟΔΟΣ", "50_a"):
            project = self.env["project.project"].create({"name": name})
            canvases = self.env["usl.knowledge.canvas"].create([{"name": n, "project_id": project.id} for n in ("Vision", "Plan")])
            canvases |= canvases.create({"name": "Next", "project_id": project.id})
            self.assertEqual(canvases.mapped("path"), [f"{name}/{n}.canvas" for n in ("Vision", "Plan", "Next")])

    def test_a_canvas_does_not_carry_the_folder_of_a_project_to_another(self):
        canvas = self.canvas.with_user(self.member)
        with self.assertRaises(UserError):
            canvas.project_id = self.env["project.project"].create({"name": "Open to more people"})
        canvas.write({"name": "Renamed", "project_id": self.project.id})
        self.assertEqual((canvas.name, canvas.path), ("Renamed", "Demo studio/Vision.canvas"))

    def test_a_card_tells_how_far_a_task_is(self):
        def said(task, person=self.member):
            self.env.invalidate_all()
            [card] = self.canvas.with_user(person).read_records(self.refs(task))
            return card["stage"] and card["stage"]["progress"], card["state"]["id"]

        ideas, doing = self.stages
        later = self.project.type_ids.filtered(lambda stage: stage.usl_reactivation_role == "later")
        shipped, icebox, former = self.env["project.task.type"].create(
            [{"name": name, "fold": True, "project_ids": [(4, self.project.id)]} for name in ("Shipped", "Icebox", "Former")]
        )
        self.project.type_ids -= self.project.type_ids - ideas - doing - later - shipped - icebox - former
        for at, stage in enumerate((ideas, doing, former, shipped, later, icebox)):
            stage.sequence = at
        former.active = False
        found = {}
        for stage in (ideas, doing, shipped, later, icebox):
            self.task.stage_id = stage
            found[stage] = said(self.task)[0]
        # A folded column counts, unless it comes after Later; an archived one never does.
        self.assertEqual(found, {ideas: 0, doing: 0.5, shipped: 1, later: False, icebox: False})
        # Columns in the order of the board: moving one changes how far its tasks are.
        ideas.sequence, doing.sequence = 1, 0
        self.task.stage_id = ideas
        self.assertEqual(said(self.task)[0], 0.5)
        # On a roadmap Later comes first, and the work goes on after it.
        later.sequence = -1
        self.task.stage_id = shipped
        self.assertEqual(said(self.task)[0], 0.67)
        self.task.stage_id = later
        self.assertIs(said(self.task)[0], False)
        # Another project that shares a column has its own way to it.
        ideas.sequence, doing.sequence, later.sequence = 0, 1, 4
        other = self.env["project.project"].create({"name": "Another board", "type_ids": [(6, 0, (doing + shipped).ids)]})
        elsewhere = self.env["project.task"].create({"name": "Start there", "project_id": other.id, "stage_id": doing.id})
        self.task.stage_id = doing
        both = self.canvas.read_records(self.refs(elsewhere, self.task))
        self.assertEqual([card["stage"]["progress"] for card in both], [0, 0.5])
        # A stage that the board no longer shows is as far as the column before it, and moves no other.
        gone = self.task.copy()
        self.project.type_ids -= doing
        gone.stage_id, self.task.stage_id = doing, shipped
        last = self.task.copy()
        last.stage_id = icebox
        for at, expected in ((1, [0, 1, False]), (5, [False, 1, False])):
            doing.sequence = at
            cards = self.canvas.read_records(self.refs(gone, self.task, last))
            self.assertEqual([card["stage"]["progress"] for card in cards], expected)
        self.task.state = "1_done"
        self.assertEqual(said(self.task)[1], "1_done")
        # A task of a project that this person does not follow, and one of no project.
        self.hidden.user_ids = self.member
        self.assertIsNot(said(self.hidden)[0], False)
        own = self.env["project.task"].with_user(self.member).create({"name": "Buy a present", "project_id": False})
        self.assertEqual(said(own), (False, "01_in_progress"))

    def test_the_file_names_only_what_every_reader_can_open(self):
        partner = self.env["res.partner"].create({"name": "Demo partner"})
        refs = [*self.refs(self.task, self.hidden), {"model": "res.partner", "id": partner.id}]
        task, private, contact = self.canvas.read_records(refs)
        self.assertEqual((task["label"], private["name"], contact["name"]), ("Plan the week", "Not for everyone", "Demo partner"))
        self.assertEqual((private["label"], contact["label"]), (f"Task #{self.hidden.id}", f"Contact #{partner.id}"))
        # Whoever is not in the company of a task reads the canvas, not the task.
        self.project.company_id = False
        self.task.company_id = self.env.company
        self.assertEqual(self.canvas.read_records(self.refs(self.task))[0]["label"], f"Task #{self.task.id}")

    def test_a_project_with_a_canvas_can_be_deleted(self):
        path = self.private_canvas.path
        self.private.unlink()
        self.assertEqual(self.private_canvas.path, path)
        self.assertFalse(self.env["usl.knowledge.canvas"].with_user(self.member).search([("path", "=", path)]))

    def test_everyone_reports_a_new_card_at_once(self):
        canvas = self.canvas.with_user(self.member)
        self.assertFalse(self.canvas.sudo().record_ids)
        self.env.cr.execute(
            "INSERT INTO usl_knowledge_record (canvas_id, res_model, res_id) VALUES (%s, 'project.task', %s)", [self.canvas.id, self.task.id]
        )
        other = self.task.copy()
        canvas.read_records(self.refs(self.task, other), True)
        self.assertEqual(self.canvas.record_ids.mapped("res_id"), [self.task.id, other.id])

    def test_only_the_project_audience_joins(self):
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/", "USL_KNOWLEDGE_LIVE_PUBLIC_URL": ""}):
            session = self.canvas.with_user(self.member).open_session()
            with self.assertRaises(AccessError):
                self.private_canvas.with_user(self.outsider).open_session()
        self.assertNotIn(self.private_canvas, self.env["usl.knowledge.canvas"].with_user(self.outsider).search([]))
        self.assertEqual(session["http"], self.canvas.get_base_url() + "/usl_knowledge/live/")
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/", "USL_KNOWLEDGE_LIVE_PUBLIC_URL": "https://live.test/a"}):
            elsewhere = self.canvas.with_user(self.member).open_session()
        self.assertEqual((elsewhere["http"], elsewhere["url"]), ("https://live.test/a/", "wss://live.test/a/live"))

        claims = live_service.read_pass(self.env, session["token"])
        self.assertEqual((claims["aud"], claims["path"], claims["login"], claims["write"]), ("canvas", self.canvas.path, "canvas-member", True))
        self.assertLessEqual(claims["exp"] - time.time(), live_service.PASS_SECONDS)

    def test_without_a_live_service(self):
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": ""}), self.assertRaises(UserError):
            self.canvas.with_user(self.member).open_session()

    def test_a_notice_is_signed_by_odoo(self):
        event = {"model": "project.task", "id": self.task.id, "field": "stage_id", "value": 7, "paths": [self.canvas.path], "still": []}
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/"}), patch.object(live_service, "_send") as send:
            live_service.announce(self.env, [event])
        url, [(told, token)] = send.call_args.args
        self.assertEqual((url, told), ("http://live.test/", event))
        claims = live_service.read_pass(self.env, token)
        self.assertEqual({**claims, "exp": 0}, {"aud": "change", **event, "exp": 0})

    def test_unreadable_task_says_nothing(self):
        cards = self.canvas.with_user(self.member).read_records(self.refs(self.task, self.hidden), True)
        self.assertEqual(cards[0]["name"], "Plan the week")
        self.assertEqual(cards[1], {"model": "project.task", "id": self.hidden.id, "hidden": True})
        # Not followed either: its card must not move when its stage changes.
        self.assertEqual(self.canvas.record_ids.mapped("res_id"), self.task.ids)

    def test_zone_changes_the_stage_with_the_mover_rights(self):
        canvas = self.canvas.with_user(self.member)
        card = canvas.set_field("project.task", self.task.id, "stage_id", self.stages[1].id)
        self.assertEqual((card["stage"]["id"], self.task.stage_id), (self.stages[1].id, self.stages[1]))
        self.assertEqual(self.task.write_uid, self.member)

    def test_zone_changes_the_milestone(self):
        launch, reached = self.milestones(self.project, "Launch", "Reached")
        reached.is_reached = True
        self.project.allow_milestones = False
        self.assertEqual(self.canvas.with_user(self.member).open_info()["milestones"], [])
        self.project.allow_milestones = True
        canvas = self.canvas.with_user(self.member)
        self.assertEqual([(one["id"], one["is_reached"]) for one in canvas.open_info()["milestones"]], [(reached.id, True), (launch.id, False)])
        self.assertIs(canvas.read_records(self.refs(self.task))[0]["milestone"], False)
        card = canvas.set_field("project.task", self.task.id, "milestone_id", launch.id)
        self.assertEqual((card["milestone"], self.task.milestone_id), ({"id": launch.id, "name": "Launch"}, launch))
        # A zone may also hold the tasks without a milestone.
        self.assertIs(canvas.set_field("project.task", self.task.id, "milestone_id", False)["milestone"], False)
        self.assertFalse(self.task.milestone_id)
        self.assertEqual(self.task.stage_id, self.stages[0])
        # Its zones stay on the canvas when the project stops using milestones.
        self.project.allow_milestones = False
        for value in (launch.id, False):
            with self.assertRaises(UserError):
                canvas.set_field("project.task", self.task.id, "milestone_id", value)

    def test_a_card_knows_its_parents(self):
        """A subtask takes the milestone of its parent: the canvas has to tell it from a choice."""
        vals = {"project_id": self.project.id, "display_in_project": True}
        parent = self.env["project.task"].create({**vals, "name": "Parent", "parent_id": self.hidden.id})
        child = self.env["project.task"].create({**vals, "name": "Child", "parent_id": parent.id})
        cards = self.canvas.with_user(self.member).read_records(self.refs(parent, child, self.task))
        self.assertEqual([card["above"] for card in cards], [[self.hidden.id], [parent.id, self.hidden.id], []])

    def test_a_milestone_out_of_reach_keeps_its_name(self):
        [secret] = self.milestones(self.private, "Not for everyone")
        self.hidden.write({"milestone_id": secret.id, "user_ids": [(4, self.member.id)]})
        [card] = self.canvas.with_user(self.member).read_records(self.refs(self.hidden))
        self.assertEqual((card["name"], card["milestone"]), ("Not for everyone", {"id": secret.id, "name": "…"}))

    def test_zone_refuses_anything_else(self):
        canvas = self.canvas.with_user(self.member)
        foreign = self.env["project.task.type"].create({"name": "Elsewhere", "project_ids": [(4, self.private.id)]})
        [elsewhere] = self.milestones(self.private, "Elsewhere")
        for args in (
            ("project.task", self.hidden.id, "stage_id", self.stages[1].id),
            ("project.task", self.task.id, "stage_id", foreign.id),
            ("project.task", self.task.id, "stage_id", False),
            ("project.task", self.task.id, "milestone_id", elsewhere.id),
            ("project.task", self.task.id, "user_ids", self.member.id),
            ("res.users", self.member.id, "stage_id", self.stages[1].id),
        ):
            with self.assertRaises(UserError):
                canvas.set_field(*args)
        self.assertEqual((self.task.stage_id, self.task.milestone_id.id), (self.stages[0], False))

    def test_change_in_odoo_reaches_the_canvas_once(self):
        self.canvas.with_user(self.member).read_records(self.refs(self.task), True)

        def change():
            self.task.stage_id = self.stages[1]
            self.task.name = "Plan the month"

        self.assertEqual(
            self.announced(change),
            [{"model": "project.task", "id": self.task.id, "field": "stage_id", "value": self.stages[1].id, "at": 5.0, "paths": [self.canvas.path], "still": []}],
        )
        # On the canvas of another project the card shows its new data and stays.
        self.private_canvas.read_records(self.refs(self.task), True)
        [event] = self.announced(lambda: self.task.write({"stage_id": self.stages[0].id}))
        self.assertEqual((sorted(event["paths"]), event["still"]), (sorted([self.canvas.path, self.private_canvas.path]), [self.private_canvas.path]))
        # Nor does it move for whoever is not in the company of the task.
        self.project.company_id = False
        self.task.company_id = self.env.company
        [event] = self.announced(lambda: self.task.write({"stage_id": self.stages[1].id}))
        self.assertEqual(sorted(event["still"]), sorted([self.canvas.path, self.private_canvas.path]))
        # A task of the company of its project, or of none, is for all of them.
        self.project.company_id = self.env.company
        for company in (self.env.company, self.env["res.company"]):
            self.task.company_id = company
            self.assertEqual(self.canvas.read_records(self.refs(self.task))[0]["label"], self.task.name)
            [event] = self.announced(lambda: self.task.write({"stage_id": (self.stages - self.task.stage_id)[0].id}))
            self.assertEqual(event["still"], [self.private_canvas.path])
        # A list from before the card was added comes late: the card is still followed.
        self.private_canvas.read_records([], True)
        self.assertEqual(self.private_canvas.record_ids.mapped("res_id"), self.task.ids)
        self.env.cr.execute("UPDATE usl_knowledge_record SET create_date = create_date - interval '3 minutes'")
        self.env.invalidate_all()
        self.private_canvas.read_records([], True)
        self.assertFalse(self.announced(lambda: self.task.write({"sequence": 99})))
        self.canvas.with_user(self.member).read_records([], True)
        self.assertFalse(self.announced(lambda: self.task.write({"stage_id": self.stages[0].id})))

    def test_a_change_of_milestone_moves_the_cards(self):
        launch, later = self.milestones(self.project, "Launch", "Later")
        child = self.env["project.task"].create({"name": "Part", "project_id": self.project.id, "parent_id": self.task.id})
        self.canvas.with_user(self.member).read_records(self.refs(self.task, child), True)

        def told(change):
            return sorted((event["id"], event["field"], event["value"], event["still"]) for event in self.announced(change))

        # The stage and the milestone are two moves; a subtask takes the milestone too.
        self.assertEqual(
            told(lambda: self.task.write({"stage_id": self.stages[1].id, "milestone_id": launch.id, "name": "Plan"})),
            [(self.task.id, "milestone_id", launch.id, []), (self.task.id, "stage_id", self.stages[1].id, []), (child.id, "milestone_id", launch.id, [])],
        )
        # The card that was dropped stays there, not the one of its subtask.
        self.assertEqual(
            told(lambda: self.canvas.with_user(self.member).set_field("project.task", self.task.id, "milestone_id", later.id)),
            [(self.task.id, "milestone_id", later.id, [self.canvas.path]), (child.id, "milestone_id", later.id, [])],
        )
        self.assertEqual(told(lambda: self.task.write({"milestone_id": False})), [(self.task.id, "milestone_id", False, []), (child.id, "milestone_id", False, [])])

    def test_note_becomes_a_task(self):
        card = self.canvas.with_user(self.member).create_record("Call back", "Call back\nBefore <noon>", self.stages[1].id)
        task = self.env["project.task"].browse(card["id"])
        self.assertEqual((task.project_id, task.stage_id), (self.project, self.stages[1]))
        self.assertIn("Before &lt;noon&gt;", task.description)
        [launch] = self.milestones(self.project, "Launch")
        card = self.canvas.with_user(self.member).create_record("Book a room", "", False, launch.id)
        self.assertEqual(self.env["project.task"].browse(card["id"]).milestone_id, launch)
        # A name is short: a longer first line is in the description, whole.
        note = f"{'word ' * 60}end\nsecond line"
        card = self.canvas.with_user(self.member).create_record(note.split("\n")[0], note)
        self.assertRegex(self.env["project.task"].browse(card["id"]).description, r"(?s)(word ){60}end.*second line")

    def preview(self, path, user=None):
        return self.canvas.with_user(user or self.member).preview_link(path if "://" in path else self.canvas.get_base_url() + path)

    def test_pasted_odoo_link_shows_the_record(self):
        self.task.description = "<p>Two scenes</p><p>One trailer</p>"
        path = f"/odoo/project/{self.project.id}/tasks/{self.task.id}"
        for link in (path, f"/odoo/project.task/{self.task.id}?debug=1", f"/web#id={self.task.id}&model=project.task", f"/mail/view?model=project.task&res_id={self.task.id}"):
            card = self.preview(link)["record"]
            self.assertEqual((card["id"], card["stage"]["name"]), (self.task.id, "Ideas"), link)
        self.assertRegex(card["excerpt"], r"Two scenes\s+One trailer")

        partner = self.env["res.partner"].create({"name": "Demo partner", "email": "demo@example.com", "comment": "<p>Prefers mornings</p>"})
        card = self.preview(f"/odoo/contacts/{partner.id}")["record"]
        self.assertEqual((card["name"], card["excerpt"]), ("Demo partner", "Prefers mornings"))
        shown = [field["value"] for field in card["fields"]]
        self.assertIn("demo@example.com", shown)
        self.assertNotIn("Demo partner", shown)
        self.assertEqual(card["url"], f"{self.canvas.get_base_url()}/odoo/res.partner/{partner.id}")

    def test_pasted_odoo_link_keeps_its_secrets(self):
        self.assertEqual(
            self.preview(f"/odoo/project.task/{self.hidden.id}"),
            {"record": {"model": "project.task", "id": self.hidden.id, "hidden": True}},
        )
        setting = self.env["ir.config_parameter"].search([], limit=1)
        link = f"/odoo/ir.config_parameter/{setting.id}"
        self.assertTrue(self.preview(link)["record"]["hidden"])
        card = self.preview(link, self.env.ref("base.user_admin"))["record"]
        self.assertEqual((card["name"], card["fields"], card["excerpt"]), (setting.key, [], ""))
        self.assertTrue(self.canvas.read_records([{"model": "no.such.model", "id": 1}])[0]["hidden"])

    def test_other_odoo_pages_stay_links(self):
        with patch.object(knowledge_canvas, "get_link_preview_from_url") as fetch:
            for path in ("/odoo", "/odoo/contacts", "/odoo/nowhere/3", f"/odoo/{self.canvas.id}/canvas", "/web/login"):
                self.assertEqual(self.preview(path), {}, path)
            fetch.assert_not_called()

    def test_pasted_site_shows_its_preview(self):
        found = {"og_title": "A  page", "og_description": "x" * 10 + " word" * 200, "og_image": "/cover.png", "og_site_name": None}
        with patch.object(knowledge_canvas, "get_link_preview_from_url", return_value=found):
            site = self.preview("https://site.example/a/b")["site"]
        self.assertEqual((site["title"], site["image"], "site" in site), ("A page", "https://site.example/cover.png", False))
        self.assertLessEqual(len(site["text"]), 300)
        self.env["ir.config_parameter"].set_int("mail.link_preview_throttle", 0)
        with patch.object(knowledge_canvas, "get_link_preview_from_url") as fetch:
            self.assertEqual(self.preview("https://site.example"), {"site": {}})
        fetch.assert_not_called()
        self.env["ir.config_parameter"].set_int("mail.link_preview_throttle", 99)
        for failure in ({"return_value": False}, {"side_effect": requests.exceptions.ChunkedEncodingError}):
            with patch.object(knowledge_canvas, "get_link_preview_from_url", **failure):
                self.assertEqual(self.preview("https://site.example"), {"site": {}})
