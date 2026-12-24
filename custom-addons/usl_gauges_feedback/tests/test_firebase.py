"""P2: only a proof that Google signed for our Firebase project is accepted."""
import time

from jose import jwt

from odoo.tests import BaseCase, tagged

from .common import FIREBASE_PROJECT, STRANGER_PEM, IntakeFixture, google_keys, proof
from odoo.addons.usl_gauges_feedback.services import firebase


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestFirebaseProof(IntakeFixture, BaseCase):
    def setUp(self):
        super().setUp()
        self.start_google()

    def assert_refused(self, token):
        with self.assertRaises(firebase.InvalidProof):
            firebase.account_of(token, FIREBASE_PROJECT)

    def test_a_valid_proof_names_its_account(self):
        self.assertEqual(firebase.account_of(proof("account-7"), FIREBASE_PROJECT), "account-7")
        self.assertEqual(self.google.calls, [firebase.KEYS_URL])

    def test_expired_future_and_foreign_proofs_are_refused(self):
        now = int(time.time())
        for name, claims in {
            "expired": {"exp": now - 3600},
            "no expiry": {"exp": None},
            "issued in the future": {"iat": now + 3600},
            "no issue date": {"iat": None},
            "signed in in the future": {"auth_time": now + 3600},
            "other audience": {"aud": "another-project"},
            "list of audiences": {"aud": [FIREBASE_PROJECT, "another-project"]},
            "other issuer": {"iss": "https://securetoken.google.com/another-project"},
            "no account": {"sub": None},
            "empty account": {"sub": ""},
            "endless account": {"sub": "a" * 129},
        }.items():
            with self.subTest(name):
                self.assert_refused(proof(**claims))

    def test_a_stranger_signature_is_refused(self):
        self.assert_refused(proof(pem=STRANGER_PEM))

    def test_other_algorithms_are_refused(self):
        # HS256 keyed with the public modulus is the classic confusion attack.
        modulus = google_keys()["keys"][0]["n"]
        self.assert_refused(proof(pem=modulus, algorithm="HS256"))
        self.assert_refused(proof(algorithm="RS512"))
        header, payload, _signature = proof().split(".")
        unsigned = jwt.encode({}, "x", algorithm="HS256", headers={"alg": "none"}).split(".")[0]
        self.assert_refused(f"{unsigned}.{payload}.")
        self.assert_refused(f"{header}.{payload}.")

    def test_garbage_is_refused_without_calling_google(self):
        for token in ("", "a.b.c", "x" * 5000, "é.é.é", None):
            with self.subTest(token=str(token)[:10]):
                self.assert_refused(token)
        self.assertFalse(self.google.calls)

    def test_an_unknown_key_does_not_make_us_call_google_again(self):
        firebase.account_of(proof(), FIREBASE_PROJECT)
        for _attempt in range(5):
            self.assert_refused(proof(kid="invented"))
        self.assertEqual(len(self.google.calls), 1)

    def test_no_keys_means_no_answer_and_no_storm(self):
        self.google.down = True
        for _attempt in range(3):
            with self.assertRaises(firebase.KeysUnavailable):
                firebase.account_of(proof(), FIREBASE_PROJECT)
        self.assertEqual(len(self.google.calls), 1)
