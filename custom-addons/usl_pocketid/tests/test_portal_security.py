import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from lxml import html

from odoo import Command
from odoo.http.session import session_store
from odoo.tests import HttpCase, tagged

from ..policy import (
    EMERGENCY_SESSION_KEY,
    LOGIN_POLICY_PARAMETER,
    LOGIN_POLICY_SSO_ONLY,
)

OLD = "the-0ld-password"
NEW = "the-New-passw0rd"


@tagged("post_install", "-at_install")
class TestPortalSecurity(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls.env["res.users"].with_context(no_reset_password=True).create({
            "login": "portal.security@example.invalid",
            "name": "Portal Security",
            "password": OLD,
            "group_ids": [Command.set(cls.env.ref("base.group_portal").ids)],
        })

    def _submit(self, old=OLD, new=NEW):
        response = self.url_open("/my/security", data={
            "csrf_token": self.csrf_token(), "old": old, "new1": new, "new2": new,
        })
        self.assertEqual(response.status_code, 200)
        return html.fromstring(response.content)

    def _text(self, page, css_class, section="portal_change_password"):
        return " ".join(
            " ".join(node.text_content().split())
            for node in page.xpath(
                f"//section[@name='{section}']"
                f"//div[contains(@class, '{css_class}')]",
            )
        )

    def _has_password(self, password):
        self.env.cr.execute("SELECT password FROM res_users WHERE id = %s", [self.user.id])
        return self.user._crypt_context().verify(password, self.env.cr.fetchone()[0])

    def test_change_password(self):
        self.authenticate(self.user.login, OLD)
        page = self._submit()
        self.assertIn("Password Updated!", self._text(page, "alert-success"))
        self.assertTrue(self._has_password(NEW))
        self.assertEqual(
            self.url_open("/my/security", allow_redirects=False).status_code, 200,
            "the person stays signed in",
        )

    def test_wrong_old_password(self):
        self.authenticate(self.user.login, OLD)
        page = self._submit(old="not-the-password")
        self.assertIn(
            "The old password you provided is incorrect",
            self._text(page, "invalid-feedback"),
        )
        self.assertTrue(self._has_password(OLD))

    def test_pocket_id_user_gets_a_clear_message(self):
        self.authenticate(self.user.login, OLD)
        self.user.write({
            "usl_pocketid_access": True, "usl_identity_classification": "portal",
        })
        self.env.flush_all()
        page = html.fromstring(self.url_open("/my/security").content)
        self.assertIn("You sign in with Pocket ID", self._text(page, "alert-info"))
        self.assertFalse(page.xpath("//input[@name='new1']"))

        page = self._submit()
        self.assertIn("You sign in with Pocket ID", self._text(page, "alert-danger"))
        self.assertTrue(self._has_password(OLD))

    def test_change_password_needs_a_valid_session(self):
        self.authenticate(self.user.login, OLD)
        csrf_token = self.csrf_token()
        self.user.write({"login": "renamed.security@example.invalid"})
        self.env.flush_all()
        # The request passed the session check before the change.
        with patch("odoo.addons.base.models.ir_http.check"):
            self.url_open("/my/security", allow_redirects=False, data={
                "csrf_token": csrf_token, "old": OLD, "new1": NEW, "new2": NEW,
            })
        response = self.url_open("/my/security", allow_redirects=False)
        self.assertIn("/web/login", response.headers["Location"])
        self.assertTrue(self._has_password(OLD))

    def _sign_in_emergency_account(self):
        self.user.write({
            "group_ids": [Command.set(self.env.ref("base.group_system").ids)],
            "usl_identity_classification": "break_glass",
            "usl_local_break_glass": True,
        })
        self.authenticate(self.user.login, OLD)
        self.env["ir.config_parameter"].sudo().set_str(
            LOGIN_POLICY_PARAMETER, LOGIN_POLICY_SSO_ONLY,
        )
        self.env.flush_all()

    def test_emergency_account_without_an_emergency_session(self):
        self._sign_in_emergency_account()
        page = self._submit()
        self.assertIn("Passwords are disabled", self._text(page, "alert-danger"))
        self.assertNotIn("incorrect", page.text_content())
        self.assertTrue(self._has_password(OLD))

        page = html.fromstring(self.url_open("/my/security").content)
        self.assertIn("Passwords are disabled", self._text(page, "alert-info"))
        self.assertFalse(page.xpath("//input[@name='new1']"))

    def test_emergency_account_with_an_emergency_session(self):
        self._sign_in_emergency_account()
        session = session_store().get(self.session.sid)
        session[EMERGENCY_SESSION_KEY] = {"uid": self.user.id}
        session_store().save(session)
        now = datetime.now(UTC)
        environment = {
            "USL_POCKET_ID_BREAK_GLASS_ENABLED": "1",
            "USL_POCKET_ID_BREAK_GLASS_EXPIRES_AT": (
                now + timedelta(minutes=10)
            ).isoformat(),
        }
        with (
            patch.dict(os.environ, environment),
            patch("odoo.addons.usl_pocketid.policy._PROCESS_STARTED_AT", now),
        ):
            page = self._submit()
        self.assertIn("Password Updated!", self._text(page, "alert-success"))
        self.assertTrue(self._has_password(NEW))

    def _delete_account(self, password):
        response = self.url_open("/my/deactivate_account", data={
            "csrf_token": self.csrf_token(),
            "password": password,
            "validation": self.user.login,
        })
        self.assertEqual(response.status_code, 200)
        return html.fromstring(response.content)

    def test_pocket_id_user_cannot_delete_the_account_with_a_password(self):
        self.authenticate(self.user.login, OLD)
        self.user.write({
            "usl_pocketid_access": True, "usl_identity_classification": "portal",
        })
        self.env.flush_all()
        for page in (
            html.fromstring(self.url_open("/my/security").content),
            self._delete_account(OLD),
        ):
            self.assertIn(
                "contact an administrator",
                self._text(page, "alert-info", "portal_deactivate_account"),
            )
            self.assertNotIn("Wrong password", page.text_content())
            self.assertFalse(page.xpath("//form[@id='portal_deactivate_account_form']"))
        self.assertTrue(self.user.active)

    def test_other_portal_user_still_confirms_with_the_password(self):
        self.authenticate(self.user.login, OLD)
        page = self._delete_account("not-the-password")
        self.assertIn("Wrong password", page.text_content())
        self.assertTrue(page.xpath("//form[@id='portal_deactivate_account_form']"))
