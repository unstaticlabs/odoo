from odoo import Command
from odoo.tests import HttpCase, tagged
from odoo.tools import mute_logger

from ..policy import LOGIN_POLICY_PARAMETER, LOGIN_POLICY_SSO_ONLY

PASSWORD = "a-local-passw0rd"
NEW_PASSWORD = "a-New-passw0rd!"


@tagged("post_install", "-at_install")
class TestIdentityCheck(HttpCase):
    """The action continues after the person confirmed their identity."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        users = cls.env["res.users"].with_context(no_reset_password=True)
        cls.admin, cls.user = users.create([{
            "login": f"{name}@example.invalid",
            "name": name,
            "password": PASSWORD,
            "group_ids": [Command.set(cls.env.ref(group).ids)],
        } for name, group in (
            ("identity.admin", "base.group_system"),
            ("identity.user", "base.group_user"),
        )])

    def _rpc(self, model, method, *args, **kwargs):
        return self.url_open("/web/dataset/call_kw", json={"params": {
            "model": model, "method": method, "args": args, "kwargs": kwargs,
        }}).json()

    def _run(self, method, user):
        """Start an action, confirm the password, and return the next action."""
        check = self._rpc("res.users", method, user.ids)["result"]
        self.assertEqual(check["res_model"], "res.users.identitycheck")
        answer = self._rpc(
            check["res_model"], "run_check", [check["res_id"]],
            context={"password": PASSWORD},
        )
        self.assertNotIn("error", answer)
        return answer["result"]

    def test_add_passkey(self):
        self.authenticate(self.user.login, PASSWORD)
        action = self._run("action_create_passkey", self.user)
        self.assertEqual(action["res_model"], "auth.passkey.key.create")
        self.assertTrue(action["context"]["registration"]["challenge"])

    def test_change_own_password(self):
        self.authenticate(self.user.login, PASSWORD)
        action = self._run("preference_change_password", self.user)
        self.assertEqual(action["res_model"], "change.password.own")

    def test_administrator_changes_a_password(self):
        self.authenticate(self.admin.login, PASSWORD)
        action = self._run("action_change_password_wizard", self.user)
        self.assertEqual(action["res_model"], "change.password.wizard")
        wizard_id = self._rpc(
            action["res_model"], "create", {}, context=action["context"],
        )["result"]
        line = self.env["change.password.user"].search([("wizard_id", "=", wizard_id)])
        self.assertEqual(line.user_id, self.user)
        line.new_passwd = NEW_PASSWORD
        self.env.flush_all()
        answer = self._rpc(action["res_model"], "change_password_button", [wizard_id])
        self.assertNotIn("error", answer)
        self.env.cr.execute("SELECT password FROM res_users WHERE id = %s", [self.user.id])
        self.assertTrue(
            self.user._crypt_context().verify(NEW_PASSWORD, self.env.cr.fetchone()[0]),
        )

    def test_add_passkey_to_the_current_person(self):
        """The action always concerns the person who is signed in."""
        users = self.env["res.users"].with_context(no_reset_password=True)
        portal, other = users.create([{
            "login": f"{name}@example.invalid",
            "name": name,
            "password": PASSWORD,
            "group_ids": [Command.set(self.env.ref(group).ids)],
            **values,
        } for name, group, values in (
            ("identity.portal", "base.group_portal", {}),
            ("identity.other", "base.group_user", {
                "usl_identity_classification": "active", "usl_pocketid_access": True,
            }),
        )])
        self.authenticate(portal.login, PASSWORD)
        for name, ids in (
            ("own", portal.ids), ("other", other.ids), ("local", self.user.ids),
            ("absent", [other.id + 1000]),
        ):
            with self.subTest(account=name):
                answer = self._rpc("res.users", "action_create_passkey", ids)
                self.assertEqual(
                    answer.get("result", {}).get("res_model"), "res.users.identitycheck",
                )

    @mute_logger("odoo.http")
    def test_a_refused_action_does_not_ask_for_the_identity(self):
        self.authenticate(self.admin.login, PASSWORD)
        self.env["ir.config_parameter"].sudo().set_str(
            LOGIN_POLICY_PARAMETER, LOGIN_POLICY_SSO_ONLY,
        )
        for method, message in (
            ("action_create_passkey", "in Pocket ID, not in Odoo"),
            ("preference_change_password", "Passwords are disabled"),
            ("action_change_password_wizard", "Passwords are disabled"),
        ):
            with self.subTest(method=method):
                answer = self._rpc("res.users", method, self.admin.ids)
                self.assertIn(message, answer["error"]["data"]["message"])
