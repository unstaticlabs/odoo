from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.usl_knowledge.models import live_service


@tagged("post_install", "-at_install")
class TestLivePass(HttpCase):
    def ask(self, token):
        return self.url_open("/usl_knowledge/pass", json={"params": {"token": token}}).json()["result"]

    def test_only_what_odoo_signed_is_confirmed(self):
        user = new_test_user(self.env, "pass-member")
        claims = {"aud": "canvas", "path": "Demo/Vision.canvas", "login": user.login, "write": True}
        token = live_service._sign(self.env, claims, 60)
        said = self.ask(token)
        self.assertGreater(said.pop("exp"), 0)
        self.assertEqual(said, claims)
        self.assertIsNone(self.ask(token[:-6] + "AAAAAA"))
        self.assertIsNone(self.ask("not a pass"))
        self.assertIsNone(self.ask(""))
        self.assertIsNone(self.ask(live_service._sign(self.env, claims, -1)))
