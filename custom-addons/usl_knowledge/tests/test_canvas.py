import base64
import hashlib
import hmac
import json
import time
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.usl_knowledge.models import live_service

SECRET = "a-secret-used-only-by-this-test"


@tagged("post_install", "-at_install")
class TestCanvas(TransactionCase):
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

    def announced(self, change):
        """Run a change, commit it, and return what canvases were told."""
        self.env.flush_all()
        with patch.object(live_service, "announce") as announce:
            change()
            self.env.cr.postcommit.run()
        return [event for call in announce.call_args_list for event in call.args[0]]

    def test_file_follows_project_and_name(self):
        self.assertEqual(self.canvas.path, "Demo studio/Vision.canvas")
        for path in ("../secret.canvas", "/etc/passwd", "a/.git/x.canvas", "a//b.canvas"):
            with self.assertRaises(ValidationError):
                self.env["usl.knowledge.canvas"].create({"name": "x", "project_id": self.project.id, "path": path})

    def test_only_the_project_audience_joins(self):
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_SECRET": SECRET}):
            session = self.canvas.with_user(self.member).open_session()
            with self.assertRaises(AccessError):
                self.private_canvas.with_user(self.outsider).open_session()
        self.assertNotIn(self.private_canvas, self.env["usl.knowledge.canvas"].with_user(self.outsider).search([]))

        payload, signature = session["token"].split(".")
        digest = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).digest()
        self.assertEqual(base64.urlsafe_b64encode(digest).rstrip(b"=").decode(), signature)
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual((claims["path"], claims["write"]), (self.canvas.path, True))
        self.assertLessEqual(claims["exp"] - time.time(), live_service.PASS_SECONDS)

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

    def test_zone_refuses_anything_else(self):
        canvas = self.canvas.with_user(self.member)
        foreign = self.env["project.task.type"].create({"name": "Elsewhere", "project_ids": [(4, self.private.id)]})
        for args in (
            ("project.task", self.hidden.id, "stage_id", self.stages[1].id),
            ("project.task", self.task.id, "stage_id", foreign.id),
            ("project.task", self.task.id, "user_ids", self.member.id),
            ("res.users", self.member.id, "stage_id", self.stages[1].id),
        ):
            with self.assertRaises(UserError):
                canvas.set_field(*args)
        self.assertEqual(self.task.stage_id, self.stages[0])

    def test_change_in_odoo_reaches_the_canvas_once(self):
        self.canvas.with_user(self.member).read_records(self.refs(self.task), True)

        def change():
            self.task.stage_id = self.stages[1]
            self.task.name = "Plan the month"

        self.assertEqual(
            self.announced(change),
            [{"model": "project.task", "id": self.task.id, "field": "stage_id", "value": self.stages[1].id, "paths": [self.canvas.path], "origin": None}],
        )
        self.assertFalse(self.announced(lambda: self.task.write({"description": "Not on the card"})))
        self.canvas.with_user(self.member).read_records([], True)
        self.assertFalse(self.announced(lambda: self.task.write({"stage_id": self.stages[0].id})))

    def test_note_becomes_a_task(self):
        card = self.canvas.with_user(self.member).create_record("Call back", "Call back\nBefore <noon>", self.stages[1].id)
        task = self.env["project.task"].browse(card["id"])
        self.assertEqual((task.project_id, task.stage_id), (self.project, self.stages[1]))
        self.assertIn("Before &lt;noon&gt;", task.description)
