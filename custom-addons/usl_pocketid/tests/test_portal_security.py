from unittest.mock import patch

from lxml import html

from odoo import Command
from odoo.tests import HttpCase, tagged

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

    def _text(self, page, css_class):
        return " ".join(
            " ".join(node.text_content().split())
            for node in page.xpath(
                "//section[@name='portal_change_password']"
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
