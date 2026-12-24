import base64
import json
import time
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from lxml import html

from odoo import Command
from odoo.http.session import session_store
from odoo.tests import HOST, HttpCase, tagged

from odoo.addons.auth_totp.controllers.home import TRUSTED_DEVICE_COOKIE
from odoo.addons.auth_totp.models.totp import TIMESTEP, hotp

from ..policy import PENDING_SIGN_IN_SESSION_KEY

PASSWORD = "a-local-passw0rd"
SECRET = base64.b32encode(b"0123456789abcdefghij").decode()


@tagged("post_install", "-at_install")
class TestTwoStepSignIn(HttpCase):
    """A sign-in in two steps starts again when the account changed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls.env["res.users"].with_context(no_reset_password=True).create({
            "login": "two.steps@example.invalid",
            "name": "Two Steps",
            "password": PASSWORD,
            "group_ids": [Command.set(cls.env.ref("base.group_user").ids)],
        })
        cls.user.sudo().totp_secret = SECRET
        cls.env.flush_all()

    def _csrf(self, response):
        return html.fromstring(response.content).xpath("//input[@name='csrf_token']/@value")[0]

    def _session(self):
        return session_store().get(self.opener.cookies["session_id"])

    def _first_step(self, **credential):
        self.opener.cookies.clear()
        page = self.url_open("/web/login?redirect=/odoo/preferences")
        response = self.url_open("/web/login", allow_redirects=False, data={
            "csrf_token": self._csrf(page),
            "redirect": "/odoo/preferences",
            **(credential or {"login": self.user.login, "password": PASSWORD}),
        })
        self.assertEqual(response.status_code, 303)
        return response

    def _second_step(self):
        page = self.url_open("/web/login/totp", allow_redirects=False)
        self.assertEqual(page.status_code, 200)
        return page

    def _submit_code(self, page):
        self.user.sudo().totp_last_counter = False
        code = hotp(base64.b32decode(SECRET), int(time.time() / TIMESTEP))
        return self.url_open("/web/login/totp", allow_redirects=False, data={
            "csrf_token": self._csrf(page),
            "redirect": "/odoo/preferences",
            "totp_token": f"{code:06d}",
        })

    def _trust_this_browser(self):
        key = self.env["auth_totp.device"].with_user(self.user).sudo()._generate(
            "browser", "Test browser", datetime.now() + timedelta(days=1),
        )
        self.env.flush_all()
        self.opener.cookies.set(TRUSTED_DEVICE_COOKIE, key, domain=HOST)

    def _changes(self):
        user = self.user.sudo()
        return {
            "password": lambda: user.write({"password": "another-passw0rd"}),
            "login": lambda: user.write({"login": "renamed.steps@example.invalid"}),
            "second factor": lambda: user.write({"totp_secret": "JBSWY3DPEHPK3PXP"}),
            "archived": lambda: user.write({"active": False}),
        }

    def _restore(self):
        self.user.sudo().write({
            "login": "two.steps@example.invalid", "password": PASSWORD,
            "totp_secret": SECRET, "active": True,
        })
        self.env.flush_all()

    def assertStartsAgain(self, response):
        self.assertEqual(response.status_code, 303)
        target = urlsplit(response.headers["Location"])
        self.assertEqual(target.path, "/web/login")
        self.assertEqual(parse_qs(target.query)["sso_error"], ["account_changed"])
        session = self._session()
        self.assertFalse(session.uid)
        self.assertNotIn("pre_uid", session)
        self.assertNotIn(PENDING_SIGN_IN_SESSION_KEY, session)
        page = self.url_open(response.headers["Location"])
        self.assertIn("Your account changed during the sign-in", page.text)

    def test_unchanged_account_signs_in(self):
        self._first_step()
        response = self._submit_code(self._second_step())
        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            urlsplit(response.headers["Location"]).path, "/odoo/preferences",
        )
        session = self._session()
        self.assertEqual(session.uid, self.user.id)
        self.assertNotIn(PENDING_SIGN_IN_SESSION_KEY, session)

    def test_code_after_a_change_starts_again(self):
        for name, change in self._changes().items():
            with self.subTest(change=name):
                self._first_step()
                page = self._second_step()
                change()
                self.env.flush_all()
                response = self._submit_code(page)
                self.assertStartsAgain(response)
                self.assertEqual(
                    parse_qs(urlsplit(response.headers["Location"]).query)["redirect"],
                    ["/odoo/preferences"],
                )
            self._restore()

    def test_trusted_device_signs_in(self):
        self._first_step()
        self._trust_this_browser()
        self.url_open("/web/login/totp", allow_redirects=False)
        self.assertEqual(self._session().uid, self.user.id)

    def test_trusted_device_after_a_change_starts_again(self):
        for name, change in self._changes().items():
            with self.subTest(change=name):
                self._first_step()
                self._trust_this_browser()
                change()
                self.env.flush_all()
                self.assertStartsAgain(
                    self.url_open("/web/login/totp", allow_redirects=False),
                )
            self._restore()

    def test_pending_sign_in_without_the_values_starts_again(self):
        """A sign-in that started before an upgrade has no stored values."""
        self._first_step()
        session = self._session()
        del session[PENDING_SIGN_IN_SESSION_KEY]
        session_store().save(session)
        self.assertStartsAgain(self.url_open("/web/login/totp", allow_redirects=False))

    def test_passkey_signs_in_with_one_step(self):
        self.user.with_user(self.user).sudo().write({"auth_passkey_key_ids": [
            Command.create({"name": "Key", "credential_identifier": "test-key"}),
        ]})
        self.env.flush_all()
        with patch.object(
            type(self.env["auth.passkey.key"]), "_verify_auth", return_value=1,
        ):
            self._first_step(
                type="webauthn", login="", password="",
                webauthn_response=json.dumps({"id": "test-key"}),
            )
        session = self._session()
        self.assertEqual(session.uid, self.user.id)
        self.assertNotIn(PENDING_SIGN_IN_SESSION_KEY, session)
