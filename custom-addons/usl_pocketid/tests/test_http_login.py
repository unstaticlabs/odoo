import base64
import datetime
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt
from jose.utils import long_to_base64
from lxml import html
from passlib.context import CryptContext

from odoo import Command
from odoo.addons.auth_totp.models.totp import TIMESTEP, hotp
from odoo.http.session import (
    SESSION_ROTATION_INTERVAL,
    STORED_SESSION_BYTES,
    logout,
    save_session,
    session_store,
    touch,
    update_session_token,
)
from odoo.tests import HOST, HttpCase, tagged
from odoo.tools import config, mute_logger

from ..policy import (
    ID_TOKEN_SESSION_KEY,
    LOGIN_POLICY_PARAMETER,
    LOGIN_POLICY_SSO_ONLY,
    emergency_window_active,
)


@tagged("post_install", "-at_install", "usl_pocketid_http")
class TestPocketIDHttpLogin(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = cls.env.ref("usl_pocketid.provider_pocketid")
        cls.provider._usl_pocketid_environment_write(
            {
                "enabled": True,
                "client_id": "http-login-test",
                "auth_endpoint": "https://id.example.test/authorize",
                "token_endpoint": "https://id.example.test/token",
                "jwks_uri": "https://id.example.test/jwks",
                "usl_end_session_endpoint": "https://id.example.test/logout",
                "usl_oidc_issuer": "https://id.example.test",
                "usl_public_base_url": cls.base_url(),
                "usl_required_group": "odoo-http-test",
            },
        )
        cls.env["auth.oauth.provider"].search(
            [
                ("id", "!=", cls.provider.id),
                ("enabled", "=", True),
            ],
        ).write({"enabled": False})
        cls.user = cls.env["res.users"].with_context(
            no_reset_password=True,
        ).create(
            {
                "login": "http.pocketid.user@example.invalid",
                "name": "HTTP Pocket ID User",
                "email": "http.pocketid.user@example.invalid",
                "password": "ordinary-password-must-not-work",
                "company_id": cls.env.company.id,
                "company_ids": [Command.set(cls.env.company.ids)],
                "group_ids": [Command.set(cls.env.ref("base.group_user").ids)],
                "usl_pocketid_access": True,
                "usl_identity_classification": "active",
            },
        )
        cls.identity = cls.env["usl.oidc.identity"].create(
            {
                "issuer": cls.provider.usl_oidc_issuer,
                "subject": "http-login-subject",
                "provider_id": cls.provider.id,
                "user_id": cls.user.id,
            },
        )
        cls.private_key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        public_numbers = cls.private_key.public_key().public_numbers()
        cls.jwk = {
            "kty": "RSA",
            "use": "sig",
            "kid": "http-test-key",
            "alg": "RS256",
            "n": long_to_base64(public_numbers.n).decode(),
            "e": long_to_base64(public_numbers.e).decode(),
        }

    def _login_transaction(self):
        response = self.url_open(
            f"/web/login?{urlencode({'db': self.env.cr.dbname})}",
        )
        self.assertEqual(response.status_code, 200)
        document = html.fromstring(response.content)
        auth_links = document.xpath(
            "//a[contains(@href, 'https://id.example.test/authorize')]/@href",
        )
        self.assertEqual(len(auth_links), 1)
        parameters = parse_qs(urlsplit(auth_links[0]).query)
        self.assertEqual(parameters["response_type"], ["code"])
        self.assertEqual(parameters["code_challenge_method"], ["S256"])
        return parameters

    def _rpc(self, model, method, *args, **kwargs):
        return self.url_open(
            "/web/dataset/call_kw",
            json={
                "params": {
                    "model": model,
                    "method": method,
                    "args": args,
                    "kwargs": kwargs,
                },
            },
        ).json()

    def _authenticate_with_pocket_id(self, access_token="http-access-token"):
        parameters = self._login_transaction()
        callback_query = urlencode(
            {
                "state": parameters["state"][0],
                "code": "one-time-code",
            },
        )
        with (
            patch.dict(
                os.environ,
                {"USL_POCKET_ID_CLIENT_SECRET": "http-test-secret"},
                clear=False,
            ),
            patch(
                "odoo.addons.usl_pocketid.models."
                "auth_oauth_provider.requests.post",
                return_value=self._token_response(
                    parameters["nonce"][0],
                    access_token=access_token,
                ),
            ),
            patch(
                "odoo.addons.usl_pocketid.models."
                "auth_oauth_provider.requests.get",
                return_value=self._jwks_response(),
            ),
        ):
            callback = self.url_open(
                f"/auth_oauth/signin?{callback_query}",
                allow_redirects=False,
            )
        self.assertEqual(callback.status_code, 303)
        self.session = callback.session

    @contextmanager
    def _sso_only(self):
        parameters = self.env["ir.config_parameter"].sudo()
        previous_policy = parameters.get_str(LOGIN_POLICY_PARAMETER)
        previous_reset = parameters.get_bool("auth_signup.reset_password")
        parameters.set_str(
            LOGIN_POLICY_PARAMETER,
            LOGIN_POLICY_SSO_ONLY,
        )
        parameters.set_bool(
            "auth_signup.reset_password",
            False,
        )
        try:
            yield
        finally:
            parameters.set_str(
                LOGIN_POLICY_PARAMETER,
                previous_policy or "standard",
            )
            parameters.set_bool("auth_signup.reset_password", previous_reset)

    def test_sso_only_login_page_has_no_local_credential_form(self):
        with self._sso_only():
            response = self.url_open(
                f"/web/login?{urlencode({'db': self.env.cr.dbname})}",
            )
            document = html.fromstring(response.content)
            self.assertFalse(document.xpath("//input[@name='password']"))
            self.assertFalse(document.xpath("//input[@name='login']"))
            self.assertFalse(
                document.xpath("//owl-component[@name='web.user_switch']"),
            )
            buttons = document.xpath(
                "//a[contains(normalize-space(.), 'Continue with Pocket ID')]",
            )
            self.assertEqual(len(buttons), 1)
            for path in ("/web/signup", "/web/reset_password"):
                disabled = self.url_open(path, allow_redirects=False)
                self.assertEqual(disabled.status_code, 303)
                self.assertIn("sso_error=sso_required", disabled.headers["Location"])
            authentication = self.url_open(
                "/web/session/authenticate",
                data=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "call",
                        "id": 1,
                        "params": {
                            "db": self.env.cr.dbname,
                            "login": self.user.login,
                            "password": "ordinary-password-must-not-work",
                        },
                    },
                ),
                headers={"Content-Type": "application/json"},
            ).json()
            self.assertNotIn("result", authentication)
            self.assertEqual(
                self.url_open("/usl/emergency-login").status_code,
                404,
            )
            with patch.dict(config.options, {"list_db": False}):
                self.assertEqual(
                    self.url_open("/web/database/manager").status_code,
                    404,
                )

    def test_android_store_app_keeps_sso_with_a_browser_advisory(self):
        with self._sso_only():
            response = self.url_open(
                f"/web/login?{urlencode({'db': self.env.cr.dbname})}",
                headers={"X-Requested-With": "com.odoo.mobile"},
            )
        document = html.fromstring(response.content)
        self.assertEqual(
            len(document.xpath(
                "//a[contains(normalize-space(.), 'Continue with Pocket ID')]",
            )),
            1,
        )
        pwa_links = document.xpath(
            "//a[contains(normalize-space(.), 'Open Odoo in your browser')]/@href",
        )
        self.assertEqual(pwa_links, [self.base_url() + "/web/login"])
        self.assertIn(
            "does not currently return to the Odoo Android app",
            document.text_content(),
        )

    def test_android_browser_keeps_the_pocket_id_login(self):
        with self._sso_only():
            response = self.url_open(
                f"/web/login?{urlencode({'db': self.env.cr.dbname})}",
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 "
                        "Chrome/140.0 Mobile Safari/537.36"
                    ),
                },
            )
        document = html.fromstring(response.content)
        buttons = document.xpath(
            "//a[contains(normalize-space(.), 'Continue with Pocket ID')]",
        )
        self.assertEqual(len(buttons), 1)
        self.assertFalse(
            document.xpath(
                "//a[contains(normalize-space(.), 'Open Odoo in your browser')]",
            ),
        )

    def test_ios_store_app_keeps_pocket_id_without_android_advisory(self):
        with self._sso_only():
            response = self.url_open(
                f"/web/login?{urlencode({'db': self.env.cr.dbname})}",
                headers={
                    "User-Agent": (
                        "OdooMobile/5.1 (iPhone; CPU iPhone OS 18_6 like Mac OS X)"
                    ),
                },
            )
        document = html.fromstring(response.content)
        self.assertEqual(
            len(document.xpath(
                "//a[contains(normalize-space(.), 'Continue with Pocket ID')]",
            )),
            1,
        )
        self.assertNotIn(
            "does not currently return to the Odoo Android app",
            document.text_content(),
        )
        self.assertFalse(
            document.xpath(
                "//a[contains(normalize-space(.), 'Open Odoo in your browser')]",
            ),
        )

    def test_reconfirmation_page_loads_the_pocket_id_authentication_method(self):
        assets = self.env["ir.asset"]
        confirmation_assets = {
            "usl_pocketid/static/src/js/check_identity.js",
            "usl_pocketid/static/src/js/pocketid_reauthentication.js",
            "usl_pocketid/static/src/xml/check_identity.xml",
        }
        for bundle in ("web.assets_frontend_lazy", "web.assets_backend"):
            with self.subTest(bundle=bundle):
                paths = {asset[0].lstrip("/") for asset in assets._get_asset_paths(bundle, assets._get_asset_params())}
                self.assertFalse(confirmation_assets - paths)

    def test_api_key_identity_check_uses_fresh_pocket_id_proof(self):
        self._authenticate_with_pocket_id()
        self.update_session(**{"identity-check-last": 0})

        with self._sso_only():
            description_id = self._rpc(
                "res.users.apikeys.description",
                "create",
                {"name": "Pocket ID test key", "duration": "1"},
            )["result"]
            identity_action = self._rpc(
                "res.users.apikeys.description",
                "make_key",
                description_id,
            )["result"]
            self.assertEqual(
                identity_action["res_model"],
                "res.users.identitycheck",
            )
            identity_id = identity_action["res_id"]
            identity_values = self._rpc(
                "res.users.identitycheck",
                "read",
                [identity_id],
                ["auth_method"],
            )["result"][0]
            self.assertEqual(identity_values["auth_method"], "usl_pocketid")

            missing_proof = self._rpc(
                "res.users.identitycheck",
                "run_check",
                identity_id,
            )
            self.assertFalse(missing_proof.get("result"))
            self.assertEqual(
                missing_proof["error"]["data"]["name"],
                "odoo.exceptions.UserError",
            )

            key_count = self.user.api_key_ids.search_count(
                [("user_id", "=", self.user.id)],
            )
            reauthentication = self.url_open(
                "/usl/pocketid/reauth/start",
                allow_redirects=False,
            )
            self.assertEqual(reauthentication.status_code, 303)
            reauthentication_url = urlsplit(
                reauthentication.headers["Location"],
            )
            self.assertEqual(reauthentication_url.scheme, "https")
            self.assertEqual(reauthentication_url.netloc, "id.example.test")
            self.assertEqual(reauthentication_url.path, "/authorize")
            parameters = parse_qs(reauthentication_url.query)
            with (
                patch.dict(
                    os.environ,
                    {"USL_POCKET_ID_CLIENT_SECRET": "http-test-secret"},
                    clear=False,
                ),
                patch(
                    "odoo.addons.usl_pocketid.models."
                    "auth_oauth_provider.requests.post",
                    return_value=self._token_response(parameters["nonce"][0]),
                ),
                patch(
                    "odoo.addons.usl_pocketid.models."
                    "auth_oauth_provider.requests.get",
                    return_value=self._jwks_response(),
                ),
            ):
                callback = self.url_open(
                    "/auth_oauth/signin?"
                    + urlencode(
                        {
                            "state": parameters["state"][0],
                            "code": "reauthentication-code",
                        },
                    ),
                    allow_redirects=False,
                )
            self.assertEqual(callback.status_code, 303)
            self.assertEqual(
                urlsplit(callback.headers["Location"]).path,
                "/usl/pocketid/reauth/complete",
            )
            completed = self._rpc(
                "res.users.identitycheck",
                "run_check",
                identity_id,
            )
            self.assertEqual(
                completed["result"]["res_model"],
                "res.users.apikeys.show",
            )
            self.assertEqual(
                self.user.api_key_ids.search_count(
                    [("user_id", "=", self.user.id)],
                ),
                key_count + 1,
            )

    def test_logout_uses_the_external_provider_endpoint(self):
        self.authenticate(None, None)
        # Simulate a completed Pocket ID login that stored the ID token.
        self.update_session(**{ID_TOKEN_SESSION_KEY: "test-id-token"})
        with self._sso_only():
            csrf_token = self.csrf_token()
            response = self.url_open(
                "/web/session/logout",
                data={
                    "csrf_token": csrf_token,
                    "redirect": "/web/login",
                },
                allow_redirects=False,
            )
            self.assertEqual(response.status_code, 303)
            bridge_path = urlsplit(response.headers["Location"]).path
            self.assertEqual(bridge_path, "/usl/pocketid/sso-logout")
            bridge = self.url_open(
                response.headers["Location"],
                allow_redirects=False,
            )
        self.assertEqual(bridge.status_code, 200)
        document = html.fromstring(bridge.content)
        targets = document.xpath("//a[@id='usl_pocketid_logout_target']/@href")
        self.assertEqual(len(targets), 1)
        location = urlsplit(targets[0])
        self.assertEqual(location.scheme, "https")
        self.assertEqual(location.netloc, "id.example.test")
        self.assertEqual(location.path, "/logout")
        parameters = parse_qs(location.query)
        self.assertEqual(
            parameters["post_logout_redirect_uri"],
            [self.base_url() + "/web/login"],
        )
        self.assertEqual(parameters["client_id"], [self.provider.client_id])
        self.assertEqual(parameters["id_token_hint"], ["test-id-token"])

    def test_logout_without_id_token_stays_on_odoo_login(self):
        self.authenticate(None, None)
        with self._sso_only():
            csrf_token = self.csrf_token()
            response = self.url_open(
                "/web/session/logout",
                data={
                    "csrf_token": csrf_token,
                    "redirect": "/web/login",
                },
                allow_redirects=False,
            )
        self.assertEqual(response.status_code, 303)
        location = urlsplit(response.headers["Location"])
        self.assertEqual(location.path, "/web/login")
        self.assertNotEqual(location.netloc, "id.example.test")

    def _finish_second_step(self, code):
        page = self.url_open("/web/login/totp", allow_redirects=False)
        self.assertEqual(page.status_code, 200)
        token = html.fromstring(page.content).xpath("//input[@name='csrf_token']/@value")[0]
        return self.url_open("/web/login/totp", allow_redirects=False, data={
            "csrf_token": token, "totp_token": code,
        })

    def test_second_factor_follows_pocket_id(self):
        """A person with a second factor in Odoo enters it after Pocket ID."""
        user = self.user.sudo()
        secret = base64.b32encode(b"0123456789abcdefghij").decode()
        for name, policy in (
            ("standard", nullcontext), ("SSO only", self._sso_only),
        ):
            with self.subTest(policy=name), policy():
                user.write({"totp_secret": secret})
                self.env.flush_all()
                self.opener.cookies.clear()
                self._authenticate_with_pocket_id()
                self.assertFalse(self._current_session().uid)

                self.assertEqual(self._finish_second_step("1").status_code, 200)
                self.assertFalse(self._current_session().uid)

                code = hotp(base64.b32decode(secret), int(time.time() / TIMESTEP))
                response = self._finish_second_step(f"{code:06d}")
                self.assertEqual(response.status_code, 303)
                self.assertEqual(self._current_session().uid, self.user.id)

    def test_mail_code_follows_pocket_id(self):
        """The same applies when the setting asks each person for a code."""
        if "auth_totp_mail" not in self.env.registry._init_modules:
            self.skipTest("auth_totp_mail is not installed")
        self.env["ir.config_parameter"].sudo().set_str("auth_totp.policy", "all_required")
        for name, policy in (
            ("standard", nullcontext), ("SSO only", self._sso_only),
        ):
            with self.subTest(policy=name), policy():
                self.env.flush_all()
                self.opener.cookies.clear()
                self._authenticate_with_pocket_id()
                self.assertFalse(self._current_session().uid)
                self.env.invalidate_all()
                code, _expiration = self.user.sudo()._get_totp_mail_code()
                response = self._finish_second_step(code)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(self._current_session().uid, self.user.id)

    def test_second_step_after_the_access_changed_starts_again(self):
        user = self.user.sudo()
        user.write({"totp_secret": base64.b32encode(b"0123456789abcdefghij").decode()})
        for name, change, restore in (
            (
                "access",
                lambda: user.write({"usl_pocketid_access": False}),
                lambda: user.write({"usl_pocketid_access": True}),
            ),
            (
                "identity",
                lambda: self.identity.write({"active": False}),
                lambda: self.identity.write({"active": True}),
            ),
            (
                "provider",
                lambda: self.provider._usl_pocketid_environment_write({"enabled": False}),
                lambda: self.provider._usl_pocketid_environment_write({"enabled": True}),
            ),
        ):
            with self.subTest(change=name):
                self.env.flush_all()
                self.opener.cookies.clear()
                self._authenticate_with_pocket_id()
                self.assertEqual(self._current_session()["pre_uid"], self.user.id)
                change()
                self.env.flush_all()
                response = self.url_open("/web/login/totp", allow_redirects=False)
                self.assertIn(
                    "sso_error=account_changed", response.headers.get("Location", ""),
                )
                self.assertNotIn("pre_uid", self._current_session())
            restore()

    def _current_session(self):
        return session_store().get(self.opener.cookies["session_id"])

    def test_emergency_login_is_time_limited_classified_and_audited(self):
        emergency_user = self.env["res.users"].with_context(
            no_reset_password=True,
        ).create(
            {
                "login": "sealed.emergency@example.invalid",
                "name": "Sealed Emergency Administrator",
                "email": "sealed.emergency@example.invalid",
                "password": "temporary-emergency-password",
                "company_id": self.env.company.id,
                "company_ids": [Command.set(self.env.company.ids)],
                "group_ids": [
                    Command.set(self.env.ref("base.group_system").ids),
                ],
                "usl_identity_classification": "break_glass",
                "usl_local_break_glass": True,
            },
        )
        now = datetime.datetime.now(datetime.UTC)
        environment = {
            "USL_POCKET_ID_BREAK_GLASS_ENABLED": "1",
            "USL_POCKET_ID_BREAK_GLASS_EXPIRES_AT": (
                now + datetime.timedelta(minutes=10)
            ).isoformat(),
        }
        with (
            self._sso_only(),
            patch.dict(os.environ, environment, clear=False),
            patch(
                "odoo.addons.usl_pocketid.policy._PROCESS_STARTED_AT",
                now,
            ),
            patch(
                "odoo.addons.usl_pocketid.controllers.main.emergency_window_active",
                wraps=emergency_window_active,
            ),
            patch(
                "odoo.addons.usl_pocketid.models.res_users.emergency_window_active",
                wraps=emergency_window_active,
            ),
        ):
            self.assertTrue(emergency_window_active())
            page = self.url_open("/usl/emergency-login")
            self.assertEqual(page.status_code, 200)
            document = html.fromstring(page.content)
            csrf_token = document.xpath("//input[@name='csrf_token']/@value")[0]
            refused = self.url_open(
                "/usl/emergency-login",
                data={
                    "csrf_token": csrf_token,
                    "login": emergency_user.login,
                    "password": "wrong-password",
                },
                allow_redirects=False,
            )
            self.assertEqual(refused.status_code, 200)
            accepted = self.url_open(
                "/usl/emergency-login",
                data={
                    "csrf_token": csrf_token,
                    "login": emergency_user.login,
                    "password": "temporary-emergency-password",
                },
                allow_redirects=False,
            )
            self.assertEqual(accepted.status_code, 303)
            self.assertTrue(
                self.env["usl.oidc.audit.event"].search(
                    [
                        ("event_type", "=", "login_success"),
                        ("reason_code", "=", "sealed_emergency_login"),
                        ("user_id", "=", emergency_user.id),
                    ],
                ),
            )
            self.url_open(
                "/web/session/logout",
                data={"csrf_token": csrf_token},
                allow_redirects=False,
            )

        self.assertEqual(
            self.url_open("/usl/emergency-login").status_code,
            404,
        )

    def _sign_in_new_device(self, access_token):
        """Sign in from a browser without cookies; return its cookie."""
        self.opener.cookies.clear()
        self._authenticate_with_pocket_id(access_token)
        return self.opener.cookies["session_id"]

    def _open_app(self, session_id):
        """Open the app as the browser that holds this cookie."""
        self.opener.cookies.clear()
        self.opener.cookies.set("session_id", session_id, domain=HOST)
        # The first page after a start compiles its templates.
        response = self.url_open("/odoo", allow_redirects=False, timeout=60)
        if response.status_code == 303:
            self.assertEqual(
                urlsplit(response.headers["Location"]).path,
                "/web/login",
            )
            return False
        self.assertEqual(response.status_code, 200)
        return True

    def test_sign_in_on_one_device_keeps_the_others(self):
        phone = self._sign_in_new_device("token-of-the-phone")
        self.assertTrue(self._open_app(phone))
        desktop = self._sign_in_new_device("token-of-the-desktop")
        self.assertEqual(self.user.oauth_access_token, "token-of-the-desktop")
        self.assertTrue(self._open_app(desktop))
        self.assertTrue(self._open_app(phone))

    def test_access_removal_signs_out_every_device(self):
        for remove_access in (
            self.user.remove_oauth_access_token,
            lambda: self.identity.write({"active": False}),
            lambda: self.user.write({"oauth_uid": "another-subject"}),
        ):
            with self.subTest(remove_access=remove_access):
                devices = [
                    self._sign_in_new_device("token-one"),
                    self._sign_in_new_device("token-two"),
                ]
                for device in devices:
                    self.assertTrue(self._open_app(device))
                remove_access()
                for device in devices:
                    self.assertFalse(self._open_app(device))
                identifiers = {device[:STORED_SESSION_BYTES] for device in devices}
                self.assertEqual(
                    session_store().get_missing_session_identifiers(identifiers),
                    identifiers,
                )
                self.user.write({"oauth_uid": self.identity.subject})
                self.identity.write({"active": True})

    def _add_and_remove_passkey(self):
        user = self.user.with_user(self.user).sudo()
        user.write({
            "auth_passkey_key_ids": [
                Command.create({"name": "Key", "credential_identifier": "test-key"}),
            ],
        })
        self.assertTrue(user.auth_passkey_key_ids)
        user.write({
            "auth_passkey_key_ids": [Command.delete(user.auth_passkey_key_ids.id)],
        })

    def _change_and_restore(self, record, field, value):
        previous = record[field]
        for new_value in (value, previous):
            record.write({field: new_value})
            self.env.flush_all()

    def _security_changes(self):
        """Change each value of the session token, and then change it back."""
        user = self.user.sudo()
        return {
            "token removed": self.user.remove_oauth_access_token,
            "identity disabled": lambda: self._change_and_restore(
                self.identity, "active", False,
            ),
            "subject changed": lambda: self._change_and_restore(
                user, "oauth_uid", "another-subject",
            ),
            "user archived": lambda: self._change_and_restore(user, "active", False),
            "login changed": lambda: self._change_and_restore(
                user, "login", "renamed.pocketid.user@example.invalid",
            ),
            "password changed": lambda: user.write({"password": "a-new-password"}),
            "two-factor changed": lambda: self._change_and_restore(
                user, "totp_secret", "JBSWY3DPEHPK3PXP",
            ),
            "passkey changed": self._add_and_remove_passkey,
        }

    def test_security_change_holds_after_the_next_sign_in(self):
        changes = self._security_changes()
        covered = {
            "id", "login", "password", "active", "totp_secret",
            "auth_passkey_key_ids", "usl_oauth_session_key",
        }
        self.assertEqual(
            self.user._get_session_token_fields(),
            covered,
            "a new value of the session token needs a case here",
        )
        for number, (name, change) in enumerate(changes.items()):
            with self.subTest(change=name):
                unused_device = self._sign_in_new_device(f"old-token-{number}")
                change()
                self.env.flush_all()
                new_device = self._sign_in_new_device(f"new-token-{number}")
                self.assertTrue(self._open_app(new_device))
                self.assertFalse(self._open_app(unused_device))

    def test_response_carries_the_id_of_a_parallel_rotation(self):
        cookie = self._sign_in_new_device("token-one")
        self.assertTrue(self._open_app(cookie))
        rotated = []

        def touch_after_a_parallel_rotation(session):
            parallel = session_store().get(cookie)
            session_store().rotate(parallel, self.env, soft=True)
            rotated.append(parallel.sid)
            touch(session)

        with patch(
            "odoo.addons.web.controllers.home.touch",
            side_effect=touch_after_a_parallel_rotation,
        ):
            self.assertTrue(self._open_app(cookie))

        self.assertEqual(self.opener.cookies["session_id"], rotated[0])
        self.assertTrue(self._open_app(rotated[0]))

    def test_logout_signs_out_every_id_of_the_session(self):
        cookie = self._sign_in_new_device("token-one")
        self.assertTrue(self._open_app(cookie))
        other = session_store().new()
        other.update(session_store().get(cookie))
        other.sid = cookie[:STORED_SESSION_BYTES] + other.sid[STORED_SESSION_BYTES:]
        other["session_token"] = self.user._compute_session_token(other.sid)
        other["create_time"] += 1
        session_store().save(other)
        self.assertTrue(self._open_app(other.sid))
        self.assertTrue(self._open_app(cookie))

        self.url_open(
            "/web/session/logout",
            data={"csrf_token": self.csrf_token()},
            allow_redirects=False,
        )

        self.assertFalse(self._open_app(other.sid))
        self.assertFalse(self._open_app(cookie))

    def _end_by_logout(self, cookie):
        session = session_store().get(cookie)
        logout(session)
        session_store().rotate(session, self.env)

    def _end_by_device_revocation(self, cookie):
        session = self.env["res.session"].sudo().search([
            ("session_identifier", "=", cookie[:STORED_SESSION_BYTES]),
        ])
        self.assertTrue(session)
        session._revoke()

    def _make_rotation_due(self, cookie, **values):
        session = session_store().get(cookie)
        session.update(values)
        session["create_time"] -= SESSION_ROTATION_INTERVAL
        session_store().save(session)

    def _open_app_during(self, cookie, change):
        """Open the app, and make the change in the middle of the request."""
        def change_then_touch(session):
            # In a thread: this is not the request that is held.
            with ThreadPoolExecutor(1) as other_request:
                other_request.submit(change).result()
                self.env.flush_all()
            touch(session)

        self.opener.cookies.clear()
        self.opener.cookies.set("session_id", cookie, domain=HOST)
        with patch(
            "odoo.addons.web.controllers.home.touch",
            side_effect=change_then_touch,
        ) as held:
            response = self.url_open("/odoo", allow_redirects=False)
        held.assert_called_once()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("session_id", response.cookies)

    def test_security_change_during_a_request(self):
        for name, change in self._security_changes().items():
            with self.subTest(change=name):
                cookie = self._sign_in_new_device("token-one")
                self.assertTrue(self._open_app(cookie))
                self._make_rotation_due(cookie)
                self._open_app_during(cookie, change)
                self.assertFalse(self._open_app(cookie))

    def test_security_change_before_a_route_without_a_check(self):
        cookie = self._sign_in_new_device("token-one")
        self.assertTrue(self._open_app(cookie))
        self._make_rotation_due(cookie)
        self.user.sudo().write({"password": "a-new-password"})
        self.url_open("/web/login", allow_redirects=False)
        self.assertFalse(self._open_app(self.opener.cookies["session_id"]))
        self.assertFalse(self._open_app(cookie))

    def test_security_change_during_a_sign_in(self):
        def change_then_save(request, *args):
            if request.session.should_rotate and request.session.uid:
                self.user.sudo().write({"password": "a-new-password"})
                self.env.flush_all()
                changed.append(True)
            return save_session(request, *args)

        changed = []
        with patch(
            "odoo.http.dispatcher.save_session", side_effect=change_then_save,
        ):
            cookie = self._sign_in_new_device("token-one")
        self.assertEqual(changed, [True])
        self.assertFalse(self._open_app(cookie))

    def test_sign_in_replaces_the_session_of_another_user(self):
        admin = self.env.ref("base.user_admin")
        previous = self.authenticate(admin.login, admin.login).sid
        self.assertTrue(self._open_app(previous))
        self._authenticate_with_pocket_id()
        cookie = self.opener.cookies["session_id"]
        self.assertNotEqual(cookie, previous)
        self.assertEqual(session_store().get(cookie).uid, self.user.id)
        self.assertTrue(self._open_app(cookie))
        self.assertFalse(self._open_app(previous))

    def test_rotation_accepts_the_old_token_form(self):
        for path in ("/odoo", "/web/login"):
            with self.subTest(path=path):
                cookie = self._sign_in_new_device("token-one")
                token = self.user.sudo()._legacy_session_token_hash_compute(cookie)
                self._make_rotation_due(cookie, session_token=token)
                self.opener.cookies.clear()
                self.opener.cookies.set("session_id", cookie, domain=HOST)
                self.url_open(path, allow_redirects=False)
                rotated = self.opener.cookies["session_id"]
                self.assertNotEqual(rotated, cookie)
                self.assertTrue(self._open_app(rotated))

    def _own_security_changes(self):
        """Prepare each change that a person makes to their own account."""
        user = self.user.with_user(self.user)
        secret = base64.b32encode(b"0123456789abcdefghij").decode()

        def change_password():
            wizard = user.env["change.password.own"].create({
                "new_password": "a-New-passw0rd!", "confirm_password": "a-New-passw0rd!",
            })
            return wizard, "change_password", {}

        def enable_two_factor():
            code = hotp(base64.b32decode(secret), int(time.time() / TIMESTEP))
            wizard = user.env["auth_totp.wizard"].create({
                "user_id": user.id, "secret": secret,
            })
            return wizard, "enable", {"context": {"code": str(code)}}

        def disable_two_factor():
            self.user.sudo().totp_secret = secret
            return user, "action_totp_disable", {}

        def add_passkey():
            wizard = user.env["auth.passkey.key.create"].create({"name": "Key"})
            return wizard, "make_key", {"registration": {"id": "test"}}

        def delete_passkey():
            passkey = user.env["auth.passkey.key"].sudo().create(
                {"name": "Key", "credential_identifier": "test-key"},
            )
            return passkey, "action_delete_passkey", {}

        return (
            change_password, enable_two_factor, disable_two_factor,
            add_passkey, delete_passkey,
        )

    def _sign_in_for_own_change(self, prepare):
        cookie = self._sign_in_new_device("token-one")
        call = prepare()
        self.env.flush_all()
        self.env.registry.clear_cache()
        session = session_store().get(cookie)
        update_session_token(session, self.env)
        session["identity-check-last"] = time.time()
        session_store().save(session)
        return cookie, call

    def _remove_own_changes(self):
        self.user.sudo().totp_secret = False
        self.user.sudo().auth_passkey_key_ids.unlink()
        self.env.flush_all()

    def _patch_passkey_registration(self):
        return patch.object(
            type(self.env["auth.passkey.key"]),
            "_verify_registration_options",
            return_value={
                "credential_id": b"test", "credential_public_key": b"test",
            },
        )

    def test_own_security_change_keeps_this_device(self):
        for rotation_due in (False, True):
            for prepare in self._own_security_changes():
                with (
                    self.subTest(change=prepare.__name__, rotation_due=rotation_due),
                    self._patch_passkey_registration(),
                ):
                    cookie, call = self._sign_in_for_own_change(prepare)
                    record, method, kwargs = call
                    if rotation_due:
                        self._make_rotation_due(cookie)
                    result = self._rpc(record._name, method, record.ids, **kwargs)
                    self.assertNotIn("error", result)
                    self.assertNotIn("identitycheck", str(result["result"]))
                    current = self.opener.cookies["session_id"]
                    self.assertEqual(current != cookie, rotation_due)
                    self.assertTrue(self._open_app(current))
                self._remove_own_changes()

    @contextmanager
    def _request_checked_before(self, change):
        """Hold a request that passed the session check before the change."""
        change()
        self.env.flush_all()
        with patch("odoo.addons.base.models.ir_http.check"):
            yield

    def test_own_change_needs_a_valid_session(self):
        changes = self._security_changes()
        for name in (
            "password changed", "user archived", "login changed", "identity disabled",
        ):
            for prepare in self._own_security_changes():
                with (
                    self.subTest(change=name, own=prepare.__name__),
                    self._patch_passkey_registration(),
                    mute_logger("odoo.http"),
                ):
                    cookie, call = self._sign_in_for_own_change(prepare)
                    record, method, kwargs = call
                    before = self.user._session_token_get_values()
                    with self._request_checked_before(changes[name]):
                        result = self._rpc(record._name, method, record.ids, **kwargs)
                    self.assertIn("SessionExpired", result["error"]["data"]["name"])
                    after = dict(self.user._session_token_get_values())
                    for field in ("totp_secret", "auth_passkey_key_ids"):
                        self.assertEqual(after[field], dict(before)[field])
                    self.assertFalse(self._open_app(self.opener.cookies["session_id"]))
                    self.assertFalse(self._open_app(cookie))
                self._remove_own_changes()

    def _sign_in_local_user(self, group, login="local.user@example.invalid"):
        user = self.env["res.users"].with_context(no_reset_password=True).create({
            "login": login,
            "name": "Local User",
            "password": "a-local-passw0rd",
            "group_ids": [Command.set(self.env.ref(group).ids)],
        })
        self.env.flush_all()
        return user, self.authenticate(user.login, "a-local-passw0rd").sid

    def test_switch_to_superuser_needs_a_valid_session(self):
        user, cookie = self._sign_in_local_user("base.group_system")
        with self._request_checked_before(
            lambda: user.write({"password": "a-new-passw0rd"}),
        ):
            self.url_open("/web/become", allow_redirects=False)
        self.assertFalse(self._open_app(self.opener.cookies["session_id"]))
        self.assertFalse(self._open_app(cookie))

    def test_password_hash_update_needs_a_valid_session(self):
        for change in (False, True):
            with self.subTest(change=change), mute_logger("odoo.http"):
                user, cookie = self._sign_in_local_user(
                    "base.group_user", f"local.{change}@example.invalid".lower(),
                )
                self.env.cr.execute(
                    "UPDATE res_users SET password = 'an-old-hash' WHERE id = %s",
                    [user.id],
                )
                self.env.registry.clear_cache()
                session = session_store().get(cookie)
                update_session_token(session, self.env)
                session_store().save(session)
                wizard = user.with_user(user).env["res.users.identitycheck"].sudo().create({
                    "request": json.dumps(
                        [{}, "res.users", user.ids, "action_totp_enable_wizard", [], {}],
                    ),
                })
                self.env.flush_all()
                login = "renamed.user@example.invalid" if change else user.login
                context = CryptContext(
                    ["pbkdf2_sha512", "plaintext"],
                    deprecated=["auto"],
                    pbkdf2_sha512__rounds=1,
                )
                with (
                    patch.object(type(user), "_crypt_context", return_value=context),
                    self._request_checked_before(
                        lambda: user.write({"login": login}),
                    ),
                ):
                    result = self._rpc(
                        wizard._name, "run_check", wizard.ids,
                        context={"password": "an-old-hash"},
                    )
                self.assertNotIn("error", result)
                self.env.cr.execute(
                    "SELECT password FROM res_users WHERE id = %s", [user.id],
                )
                self.assertNotEqual(self.env.cr.fetchone()[0], "an-old-hash")
                self.assertEqual(self._open_app(cookie), not change)

    def test_session_that_ended_during_a_request_stays_ended(self):
        for end in (self._end_by_logout, self._end_by_device_revocation):
            for rotation_due in (False, True):
                with self.subTest(end=end.__name__, rotation_due=rotation_due):
                    cookie = self._sign_in_new_device("token-one")
                    self.assertTrue(self._open_app(cookie))
                    if rotation_due:
                        self._make_rotation_due(cookie)
                    self._open_app_during(cookie, lambda: end(cookie))
                    identifier = cookie[:STORED_SESSION_BYTES]
                    self.assertEqual(
                        session_store().get_missing_session_identifiers([identifier]),
                        {identifier},
                    )
                    self.assertFalse(self._open_app(cookie))

    def test_open_app_survives_a_session_rotation(self):
        """Two requests hold the old cookie when the session rotates."""
        cookie = self._sign_in_new_device("token-one")
        self.assertTrue(self._open_app(cookie))
        session = session_store().get(cookie)
        session["gc_previous_sessions"] = True
        session["create_time"] -= SESSION_ROTATION_INTERVAL
        session_store().save(session)
        slow = session_store().get(cookie)

        self.assertTrue(self._open_app(cookie))
        rotated = self.opener.cookies["session_id"]
        self.assertNotEqual(rotated, cookie)
        session_store().delete_old_sessions(slow)

        self.assertTrue(self._open_app(rotated))

    def _token_response(self, nonce, access_token="http-access-token"):
        now = int(time.time())
        id_token = jwt.encode(
            {
                "iss": self.provider.usl_oidc_issuer,
                "sub": self.identity.subject,
                "aud": self.provider.client_id,
                "exp": now + 300,
                "iat": now,
                "nonce": nonce,
                "groups": ["odoo-http-test"],
                "email": self.user.email,
                "email_verified": True,
                "name": "HTTP Pocket ID User",
            },
            self.private_key,
            algorithm="RS256",
            headers={"kid": self.jwk["kid"]},
        )
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "access_token": access_token,
            "id_token": id_token,
            "token_type": "Bearer",
        }
        return response

    def _jwks_response(self):
        payload = {"keys": [self.jwk]}
        response = Mock()
        response.raise_for_status.return_value = None
        response.headers = {}
        response.content = json.dumps(payload).encode()
        response.json.return_value = payload
        return response

    def test_existing_user_login_and_state_replay_denial(self):
        user_count = self.env["res.users"].with_context(
            active_test=False,
        ).search_count([])
        parameters = self._login_transaction()
        callback_query = urlencode(
            {
                "state": parameters["state"][0],
                "code": "one-time-code",
            },
        )
        environment = {"USL_POCKET_ID_CLIENT_SECRET": "http-test-secret"}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch(
                "odoo.addons.usl_pocketid.models."
                "auth_oauth_provider.requests.post",
                return_value=self._token_response(parameters["nonce"][0]),
            ) as token_exchange,
            patch(
                "odoo.addons.usl_pocketid.models."
                "auth_oauth_provider.requests.get",
                return_value=self._jwks_response(),
            ),
        ):
            callback = self.url_open(
                f"/auth_oauth/signin?{callback_query}",
                allow_redirects=False,
            )
        self.assertEqual(callback.status_code, 303)
        self.assertTrue(
            urlsplit(callback.headers["Location"]).path.startswith("/odoo"),
        )
        exchanged_values = token_exchange.call_args.kwargs["data"]
        self.assertEqual(exchanged_values["grant_type"], "authorization_code")
        self.assertEqual(exchanged_values["code"], "one-time-code")
        self.assertTrue(exchanged_values["code_verifier"])
        self.assertEqual(
            exchanged_values["redirect_uri"],
            f"{self.base_url()}/auth_oauth/signin",
        )
        self.assertEqual(
            self.env["res.users"].with_context(
                active_test=False,
            ).search_count([]),
            user_count,
        )
        self.assertEqual(self.user.oauth_access_token, "http-access-token")
        self.assertTrue(
            self.env["usl.oidc.audit.event"].search(
                [
                    ("event_type", "=", "login_success"),
                    ("identity_id", "=", self.identity.id),
                    ("user_id", "=", self.user.id),
                ],
            ),
        )

        replay = self.url_open(
            f"/auth_oauth/signin?{callback_query}",
            allow_redirects=False,
        )
        self.assertEqual(replay.status_code, 303)
        self.assertIn("sso_error=state", replay.headers["Location"])
        self.assertTrue(
            self.env["usl.oidc.audit.event"].search(
                [
                    ("event_type", "=", "login_denied"),
                    ("reason_code", "=", "state"),
                ],
            ),
        )
