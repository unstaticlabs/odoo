import base64
import json
import os
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from lxml import html

from odoo import Command
from odoo.http.session import session_store
from odoo.tests import HOST, HttpCase, tagged

from odoo.addons.auth_totp.controllers.home import TRUSTED_DEVICE_COOKIE
from odoo.addons.auth_totp.models.totp import TIMESTEP, hotp

from ..policy import (
    EMERGENCY_SESSION_KEY,
    LOGIN_POLICY_PARAMETER,
    LOGIN_POLICY_SSO_ONLY,
    LOGIN_POLICY_STANDARD,
    PENDING_SIGN_IN_SESSION_KEY,
)

PASSWORD = "a-local-passw0rd"
SECRET = base64.b32encode(b"0123456789abcdefghij").decode()
EMERGENCY_VALUES = {
    "usl_identity_classification": "break_glass",
    "usl_local_break_glass": True,
}


class TwoStepSignInCommon(HttpCase):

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
        cls.provider = cls.env.ref("usl_pocketid.provider_pocketid").sudo()
        cls.provider._usl_pocketid_environment_write({
            "enabled": True,
            "client_id": "two-step-test",
            "auth_endpoint": "https://id.example.test/authorize",
            "usl_oidc_issuer": "https://id.example.test",
            "usl_public_base_url": cls.base_url(),
        })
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
            "passkey": self._add_passkey,
            "sign-in policy": lambda: self._set_policy(LOGIN_POLICY_SSO_ONLY),
            "Pocket ID access": lambda: user.write({
                "usl_pocketid_access": True, "usl_identity_classification": "active",
            }),
            "emergency account": lambda: user.write(EMERGENCY_VALUES),
            "provider": lambda: self.provider._usl_pocketid_environment_write(
                {"enabled": False},
            ),
        }

    def _set_policy(self, policy):
        self.env["ir.config_parameter"].sudo().set_str(LOGIN_POLICY_PARAMETER, policy)
        self.env.flush_all()

    def _add_passkey(self):
        self.user.with_user(self.user).sudo().write({"auth_passkey_key_ids": [
            Command.create({"name": "Key", "credential_identifier": "test-key"}),
        ]})
        self.env.flush_all()

    def _restore(self):
        self._set_policy(LOGIN_POLICY_STANDARD)
        self.provider._usl_pocketid_environment_write({"enabled": True})
        self.user.sudo().auth_passkey_key_ids.unlink()
        self.user.sudo().write({
            "usl_pocketid_access": False,
            "usl_identity_classification": False,
            "usl_local_break_glass": False,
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


@tagged("post_install", "-at_install")
class TestTwoStepSignIn(TwoStepSignInCommon):
    """A sign-in in two steps ends with the account of the first step."""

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
        self._add_passkey()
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

    @contextmanager
    def _emergency_window(self):
        now = datetime.now(UTC)
        with (
            patch.dict(os.environ, {
                "USL_POCKET_ID_BREAK_GLASS_ENABLED": "1",
                "USL_POCKET_ID_BREAK_GLASS_EXPIRES_AT": (
                    now + timedelta(minutes=10)
                ).isoformat(),
            }),
            patch("odoo.addons.usl_pocketid.policy._PROCESS_STARTED_AT", now),
        ):
            yield

    def _emergency_first_step(self):
        self.user.sudo().write({
            **EMERGENCY_VALUES,
            "group_ids": [Command.set(self.env.ref("base.group_system").ids)],
        })
        self._set_policy(LOGIN_POLICY_SSO_ONLY)
        self.opener.cookies.clear()
        page = self.url_open("/usl/emergency-login")
        response = self.url_open("/usl/emergency-login", allow_redirects=False, data={
            "csrf_token": self._csrf(page),
            "login": self.user.login,
            "password": PASSWORD,
        })
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self._session()["pre_uid"], self.user.id)

    def test_emergency_account_signs_in(self):
        for step in ("code", "trusted device"):
            with self.subTest(step=step), self._emergency_window():
                self._emergency_first_step()
                if step == "code":
                    page = self._second_step()
                    wrong = self.url_open("/web/login/totp", allow_redirects=False, data={
                        "csrf_token": self._csrf(page), "totp_token": "1",
                    })
                    self.assertEqual(wrong.status_code, 200)
                    self.assertFalse(self._session().uid)
                    self._submit_code(page)
                else:
                    self._trust_this_browser()
                    self.url_open("/web/login/totp", allow_redirects=False)
                self.assertEqual(self._session().uid, self.user.id)

    def test_emergency_account_after_the_window_starts_again(self):
        for step in ("code", "trusted device"):
            with self.subTest(step=step):
                with self._emergency_window():
                    self._emergency_first_step()
                    page = self._second_step()
                if step == "code":
                    response = self._submit_code(page)
                else:
                    self._trust_this_browser()
                    response = self.url_open("/web/login/totp", allow_redirects=False)
                self.assertStartsAgain(response)
                self.assertNotIn(EMERGENCY_SESSION_KEY, self._session())

    def test_emergency_account_with_two_sign_ins(self):
        for step in ("code", "trusted device"):
            with self.subTest(step=step):
                with self._emergency_window():
                    self._emergency_first_step()
                    page = self._second_step()
                with self._emergency_window():
                    if step == "code":
                        response = self._submit_code(page)
                    else:
                        self._trust_this_browser()
                        response = self.url_open(
                            "/web/login/totp", allow_redirects=False,
                        )
                    self.assertStartsAgain(response)

    def test_emergency_account_without_its_session_starts_again(self):
        with self._emergency_window():
            self._emergency_first_step()
            page = self._second_step()
            session = self._session()
            del session[EMERGENCY_SESSION_KEY]
            session_store().save(session)
            self.assertStartsAgain(self._submit_code(page))
