import base64
import hashlib
import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.usl_knowledge.controllers import obsidian

VERIFIER = "a-verifier-only-this-plugin-knows"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


@tagged("post_install", "-at_install")
class TestObsidian(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.member = new_test_user(cls.env, "obsidian-member", groups="project.group_project_user", password="obsidian-member")
        cls.project, cls.private = cls.env["project.project"].create(
            [
                {"name": "Demo studio", "privacy_visibility": "employees"},
                {"name": "Private", "privacy_visibility": "followers"},
            ]
        )
        cls.stages = cls.env["project.task.type"].create(
            [{"name": name, "project_ids": [(4, cls.project.id)]} for name in ("Ideas", "Doing")]
        )
        cls.task = cls.env["project.task"].create({"name": "Plan", "project_id": cls.project.id, "stage_id": cls.stages[0].id})
        cls.canvas, cls.closed = cls.env["usl.knowledge.canvas"].create(
            [{"name": "Vision", "project_id": cls.project.id}, {"name": "Vision", "project_id": cls.private.id}]
        )

    def ask(self, route, key=None, **params):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        answer = self.url_open(f"/usl_knowledge/obsidian/{route}", json={"params": params}, headers=headers).json()
        return answer.get("result"), answer.get("error", {}).get("data", {}).get("name")

    def code(self):
        """Go through the browser page as the member."""
        self.authenticate("obsidian-member", "obsidian-member")
        page = self.url_open(f"/usl_knowledge/obsidian/link?challenge={CHALLENGE}&vault=My vault")
        self.assertIn("obsidian-member", page.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        done = self.url_open("/usl_knowledge/obsidian/link", data={"csrf_token": token, "challenge": CHALLENGE, "vault": "My vault"})
        back = urlsplit(re.search(r'href="(obsidian://[^"]+)"', done.text).group(1).replace("&amp;", "&"))
        self.logout()
        self.assertEqual(parse_qs(back.query)["vault"], ["My vault"])
        return parse_qs(back.query)["code"][0]

    def test_only_the_plugin_that_asked_gets_a_key(self):
        code = self.code()
        self.assertEqual(self.ask("key", code=code, verifier="someone else")[1], "odoo.exceptions.AccessDenied")
        self.assertEqual(self.ask("key", code=code[:-4] + "AAAA", verifier=VERIFIER)[1], "odoo.exceptions.AccessDenied")
        key, _error = self.ask("key", code=code, verifier=VERIFIER, device="Mac")
        listed, _error = self.ask("canvases", key)
        self.assertEqual(listed["user"], self.member.name)
        self.assertIn(self.canvas.id, [canvas["id"] for canvas in listed["canvases"]])
        self.assertNotIn(self.closed.id, [canvas["id"] for canvas in listed["canvases"]])

    def test_a_code_expires(self):
        with patch.object(obsidian, "CODE_LIFE", timedelta(seconds=-1)):
            code = self.code()
        self.assertEqual(self.ask("key", code=code, verifier=VERIFIER)[1], "odoo.exceptions.AccessDenied")

    def test_the_key_acts_as_its_owner_on_canvases_only(self):
        key, _error = self.ask("key", code=self.code(), verifier=VERIFIER)
        args = ["project.task", self.task.id, "stage_id", self.stages[1].id]
        card, _error = self.ask(f"canvas/{self.canvas.id}/set_field", key, args=args)
        self.assertEqual((card["stage"]["id"], self.task.stage_id, self.task.write_uid), (self.stages[1].id, self.stages[1], self.member))
        # What is chosen on cards is sent for the person, not for one canvas.
        [answer], _error = self.ask("canvas/0/change_tasks", key, args=[[{"id": self.task.id, "field": "priority", "value": "1", "known": ["0"], "since": "2029-01-01 00:00:00"}]])
        self.assertEqual((answer["result"], self.task.priority), ("done", "1"))
        self.assertEqual(self.ask(f"canvas/{self.closed.id}/open_info", key)[1], "odoo.exceptions.AccessError")
        self.assertEqual(self.ask(f"canvas/{self.canvas.id}/unlink", key)[1], "werkzeug.exceptions.NotFound")
        # The same key opens nothing else in Odoo.
        other = self.url_open("/json/2/res.users/read", json={"ids": self.member.ids}, headers={"Authorization": f"Bearer {key}"})
        self.assertEqual(other.status_code, 401)

    def test_links_of_a_note_say_what_their_reader_may_know(self):
        secret = self.env["project.task"].create({"name": "Not for everyone", "project_id": self.private.id})
        contact = self.env["res.partner"].create({"name": "Glass maker", "email": "glass@example.com"})
        site = self.base_url()
        key, _error = self.ask("key", code=self.code(), verifier=VERIFIER)
        listed, _error = self.ask("canvases", key)
        self.assertIn(site, listed["sites"])
        self.assertTrue(listed["write"])
        records = [f"{site}/odoo/project.task/{self.task.id}", f"{site}/odoo/res.partner/{contact.id}", f"{site}/odoo/project.task/{secret.id}"]
        [task, maker, hidden, *others], _error = self.ask("links", key, urls=[*records, f"{site}/odoo/settings", f"https://example.com/odoo/project.task/{self.task.id}"])
        self.assertEqual((task["name"], task["stage"]["name"], maker["name"]), ("Plan", "Ideas", "Glass maker"))
        self.assertEqual(hidden, {"model": "project.task", "id": secret.id, "hidden": True})
        self.assertEqual(others, [None, None])
        self.assertEqual(len(self.ask("links", key, urls=records[:1] * obsidian.MOST_LINKS)[0]), obsidian.MOST_LINKS)
        self.assertEqual(self.ask("links", key, urls=records[:1] * (obsidian.MOST_LINKS + 1))[1], "werkzeug.exceptions.BadRequest")
        self.assertEqual(self.ask("links", urls=records)[1], "werkzeug.exceptions.Unauthorized")

    def test_a_copy_of_a_database_stays_on_its_own_address(self):
        self.env["ir.config_parameter"].set_str("web.base.url", "https://original.example")
        key, _error = self.ask("key", code=self.code(), verifier=VERIFIER)
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/", "USL_KNOWLEDGE_LIVE_PUBLIC_URL": ""}):
            session, _error = self.ask(f"canvas/{self.canvas.id}/open_session", key)
        self.assertEqual(session["http"], self.base_url() + "/usl_knowledge/live/")

    def test_without_a_valid_key(self):
        for key in (None, "0" * 40):
            self.assertEqual(self.ask("canvases", key)[1], "werkzeug.exceptions.Unauthorized")
        key, _error = self.ask("key", code=self.code(), verifier=VERIFIER)
        self.env["res.users.apikeys"].search([("user_id", "=", self.member.id)])._remove()
        self.assertEqual(self.ask("canvases", key)[1], "werkzeug.exceptions.Unauthorized")
