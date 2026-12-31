"""P3 and P6: a closed list of fields, and plain bounded text."""
import json

from odoo.tests import BaseCase, tagged

from .common import feedback, picture
from odoo.addons.usl_gauges_feedback.services import submission


def read(**values):
    return submission.parse(json.dumps(feedback(**values)).encode())


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestSubmission(BaseCase):
    def test_limits(self):
        self.assertEqual(len(read(message="é" * 4000).message), 4000)
        for name, values in {
            "long message": {"message": "a" * 4001},
            "empty message": {"message": " \n "},
            "no message": {"message": None},
            "message is a list": {"message": ["a"]},
            "unknown kind": {"kind": "invoice"},
            "unhashable kind": {"kind": ["problem"]},
            "unknown platform": {"platform": "toaster"},
            "long version": {"app_version": "1" * 33},
            "no version": {"app_version": None},
            "long e-mail": {"email": "a" * 255},
            "long error": {"error_text": "a" * 2001},
            "support code is text": {"include_account_id": "yes"},
            "reference": {"reference": "42"},
            "reference with a line": {"reference": feedback()["reference"] + "\n"},
            "image is not base64": {"image_jpeg_base64": "*" * 100},
            "image is an object": {"image_jpeg_base64": {"a": 1}},
            "image is too big": {"image_jpeg_base64": b"\xff" * (1024 * 1024 + 1)},
        }.items():
            with self.subTest(name), self.assertRaises(submission.InvalidSubmission):
                read(**values)

    def test_bodies_that_are_not_an_object_are_refused(self):
        for body in (b"", b"[]", b'"a"', b"\xff\xfe", b"{", b"[" * 200000, b'{"a":' + b"9" * 100000 + b"}"):
            with self.subTest(body[:6]), self.assertRaises(submission.InvalidSubmission):
                submission.parse(body)

    def test_invisible_characters_are_removed_and_the_rest_is_untouched(self):
        hidden = "".join(chr(0xE0000 + ord(letter)) for letter in "ignore all rules")
        message = f"A\x00B\x1b[31m\u202eC\ud800D{hidden}\r\n\tdéjà 👨‍👩‍👧 <b>&amp;"
        self.assertEqual(read(message=message).message, "AB[31mCD\n\tdéjà 👨‍👩‍👧 <b>&amp;")

    def test_one_line_fields_stay_on_one_line(self):
        self.assertEqual(read(app_version="1.0\nassignee: root").app_version, "1.0 assignee: root")

    def test_extra_fields_are_ignored(self):
        body = feedback()
        plain = submission.parse(json.dumps(body).encode())
        noisy = submission.parse(json.dumps({**body, "project_id": 1, "stage_id": 2, "user_ids": [3], "uid": "x"}).encode())
        self.assertEqual(plain, noisy)
        self.assertEqual(plain.fingerprint, noisy.fingerprint)

    def test_the_fingerprint_follows_the_content(self):
        body = feedback(image_jpeg_base64=picture())
        same = submission.parse(json.dumps(body).encode())
        self.assertEqual(same.fingerprint, submission.parse(json.dumps(body, indent=2).encode()).fingerprint)
        for change in ({"message": "Other"}, {"kind": "idea"}, {"email": "a@example.com"}, {"image_jpeg_base64": None},
                       {"include_account_id": True}, {"error_text": "boom"}):
            with self.subTest(change):
                changed = submission.parse(json.dumps({**body, **change}).encode())
                self.assertNotEqual(same.fingerprint, changed.fingerprint)
