from unittest.mock import patch

from odoo.api import SUPERUSER_ID
from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.usl_knowledge.models import live_service


@tagged("post_install", "-at_install")
class TestLivePass(HttpCase):
    def ask(self, token):
        return self.url_open("/usl_knowledge/pass", json={"params": {"token": token}}).json()["result"]

    def test_only_what_odoo_signed_is_confirmed(self):
        claims = {"aud": "change", "model": "project.task", "id": 7}
        token = live_service._sign(self.env, claims, 60)
        said = self.ask(token)
        self.assertGreater(said.pop("exp"), 0)
        self.assertEqual(said, claims)
        self.assertIsNone(self.ask(token[:-6] + "AAAAAA"))
        self.assertIsNone(self.ask("not a pass"))
        self.assertIsNone(self.ask(""))
        self.assertIsNone(self.ask(live_service._sign(self.env, claims, -1)))

    def test_a_pass_holds_as_long_as_the_access(self):
        project = self.env["project.project"].create({"name": "Studio", "privacy_visibility": "followers"})
        canvas = self.env["usl.knowledge.canvas"].create({"name": "Vision", "project_id": project.id})
        member = new_test_user(self.env, "pass-member", groups="project.group_project_user")

        def holds(file=canvas):
            with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/"}):
                token = file.with_user(member).open_session()["token"]
            return lambda: bool(self.ask(token))

        def lost(change, back):
            still = holds()
            self.assertTrue(still())
            change()
            self.assertFalse(still())
            back()

        project.message_subscribe(member.partner_id.ids)
        lost(lambda: project.message_unsubscribe(member.partner_id.ids), lambda: project.message_subscribe(member.partner_id.ids))
        lost(lambda: member.write({"active": False}), lambda: member.write({"active": True}))
        group = self.env.ref("project.group_project_user")
        lost(lambda: member.write({"group_ids": [(3, group.id)]}), lambda: member.write({"group_ids": [(4, group.id)]}))
        with patch.object(type(canvas), "_may_change", lambda self: False):
            reads = holds()
            self.assertTrue(reads())
        # Now they may also write: the page asks for a new pass, which says so.
        self.assertFalse(reads())
        # Somebody deletes a note while this person writes in it: it stays open for them, as long as they see its project.
        note = canvas.create({"name": "Idea", "kind": "note", "project_id": project.id})
        still = holds(note)
        note.unlink()
        self.assertTrue(still())
        project.message_unsubscribe(member.partner_id.ids)
        self.assertFalse(still())
        project.message_subscribe(member.partner_id.ids)
        lost(lambda: canvas.unlink(), lambda: None)

    def test_the_superuser_of_the_debug_mode_opens_a_canvas(self):
        project = self.env["project.project"].create({"name": "Studio"})
        canvas = self.env["usl.knowledge.canvas"].create({"name": "Vision", "project_id": project.id})
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/"}):
            token = canvas.with_user(SUPERUSER_ID).open_session()["token"]
        self.assertTrue(self.ask(token))
