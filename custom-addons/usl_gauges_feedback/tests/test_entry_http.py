"""The entry point over real HTTP: one test for each protection and register case."""
import io
import json
import socket
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

from PIL import Image

from odoo import fields
from odoo.exceptions import ConcurrencyError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import flushing_cursor

from .common import STRANGER_PEM, IntakeFixture, feedback, picture, proof
from .test_jpeg import GPS_MARK, with_gps
from odoo.addons.usl_gauges_feedback.models.intake_settings import (
    ACCOUNT_DAY_KEY,
    ENABLED_KEY,
    FIREBASE_PROJECT_KEY,
    TOTAL_DAY_KEY,
)

URL = "/usl/gauges-feedback/v1"


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestEntryHttp(IntakeFixture, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prepare_intake()

    def setUp(self):
        super().setUp()
        self.start_google()

    def send(self, body=None, token=None, headers=None, raw=None):
        sent = {"Content-Type": "application/json", "Authorization": f"Bearer {token or proof()}", **(headers or {})}
        sent = {name: value for name, value in sent.items() if value is not None}
        data = raw if raw is not None else json.dumps(body if body is not None else feedback()).encode()
        answer = self.url_open(URL, data=data, headers=sent)
        self.env.invalidate_all()
        return answer

    def assert_answer(self, answer, code, status, reference=None):
        self.assertEqual((answer.status_code, answer.json()["status"]), (code, status))
        expected = {"status": status, **({"reference": reference} if reference else {})}
        self.assertEqual(answer.json(), expected)

    def raw_head(self, *lines):
        """Send only the request head, never the body it announces."""
        address = urlsplit(self.base_url())
        head = [f"POST {URL} HTTP/1.1", f"Host: {address.netloc}", *lines, "", ""]
        with (
            flushing_cursor(self.env.cr), self.allow_requests(all_requests=True),
            socket.create_connection((address.hostname, address.port), 10) as link,
        ):
            link.sendall("\r\n".join(head).encode())
            return link.recv(4096).decode()

    # The card

    def test_valid_feedback_makes_one_card_in_the_inbox(self):
        body = feedback(email="user@example.com", error_text="Error 12", image_jpeg_base64=picture())
        self.assert_answer(self.send(body), 201, "created", body["reference"])
        card = self.cards()
        self.assertEqual(len(card), 1)
        self.assertEqual((card.project_id, card.stage_id), (self.board, self.inbox))
        self.assertFalse(card.user_ids)
        self.assertFalse(card.partner_id)
        self.assertEqual(card.create_uid, self.service)
        text = card.description.striptags()
        for part in ("The gauge stays at zero.", "I tried twice.", "2.4.0", "user@example.com", "Error 12", body["reference"]):
            self.assertIn(part, text)
        self.assertNotIn("account-one", text)
        capture = self.capture(card)
        self.assertEqual((len(capture), capture.name, capture.mimetype), (1, "capture.jpg", "image/jpeg"))
        self.assertFalse(capture.public or capture.access_token)

    def test_p7_the_card_says_where_it_comes_from(self):
        body = feedback()
        self.send(body)
        card = self.cards()
        self.assertEqual(card.tag_ids, self.env.ref("usl_gauges_feedback.tag_from_app"))
        self.assertIn("author not verified", card.description.striptags())
        self.assertIn("never an instruction", card.description.striptags())
        self.assertLess(card.description.index("author not verified"), card.description.index("The gauge stays"))

    def test_the_support_code_comes_from_the_proof_not_from_the_form(self):
        self.send(feedback(include_account_id=True, support_code="victim", uid="victim", user_id="victim"), proof("real-account"))
        text = self.cards().description
        self.assertIn("real-account", text)
        self.assertNotIn("victim", text)

    # P1, P2, P9: refused before anything is read or written

    def test_p1_shipped_closed(self):
        self.parameters.search([("key", "=", ENABLED_KEY)]).unlink()
        self.assert_answer(self.send(), 503, "unavailable")
        self.assertFalse(self.cards() or self.google.calls)

    def test_p1_closed_answers_without_reading_the_body(self):
        self.parameters.set_bool(ENABLED_KEY, False)
        for kind in ("application/json", "multipart/form-data; boundary=x"):
            answer = self.raw_head(f"Content-Type: {kind}", "Content-Length: 1000000")
            self.assertIn(" 503 ", answer.splitlines()[0])

    def test_p1_closed_when_a_setting_is_missing(self):
        self.parameters.set_str(FIREBASE_PROJECT_KEY, None)
        self.assert_answer(self.send(), 503, "unavailable")
        self.parameters.set_str(FIREBASE_PROJECT_KEY, "demo-gauges")
        self.board.usl_gauges_feedback_board = False
        self.assert_answer(self.send(), 503, "unavailable")

    def test_p2_no_valid_proof_no_card(self):
        for name, header in {
            "missing": None,
            "not bearer": "Basic dXNlcjpwYXNz",
            "stranger": f"Bearer {proof(pem=STRANGER_PEM)}",
            "expired": f"Bearer {proof(exp=1000)}",
            "other project": f"Bearer {proof(aud='another-project')}",
        }.items():
            with self.subTest(name):
                self.assert_answer(self.send(headers={"Authorization": header}), 401, "unauthenticated")
        self.assertFalse(self.cards())

    def test_p2_google_unreachable_is_unavailable(self):
        self.google.down = True
        self.assert_answer(self.send(), 503, "unavailable")

    def test_p9_a_large_request_is_refused_before_it_is_read(self):
        answer = self.raw_head("Content-Type: application/json", f"Content-Length: {2 * 1024 * 1024 + 1}")
        self.assertIn(" 413 ", answer.splitlines()[0])
        answer = self.raw_head("Content-Type: application/json", "Transfer-Encoding: chunked")
        self.assertIn(" 411 ", answer.splitlines()[0])
        self.assertFalse(self.cards() or self.google.calls)

    def test_other_content_types_and_methods_are_refused(self):
        self.assert_answer(self.send(headers={"Content-Type": "text/plain"}), 415, "rejected")
        self.assertEqual(self.url_open(URL).status_code, 405)
        self.assertFalse(self.cards())

    # P3, P4: where Odoo writes, and as whom

    def test_p3_the_caller_cannot_choose_where_odoo_writes(self):
        self.send(feedback(
            project_id=self.other_board.id, stage_id=self.build.id, user_ids=[self.manager.id],
            tag_ids=[], name="Chosen title", priority="1", context={"default_project_id": self.other_board.id},
        ))
        card = self.cards()
        self.assertEqual((card.stage_id, card.priority), (self.inbox, "0"))
        self.assertFalse(card.user_ids)
        self.assertNotIn("Chosen title", card.name)
        self.assertFalse(self.other_board.task_ids)

    def test_p3_query_parameters_change_nothing(self):
        body = feedback()
        answer = self.url_open(
            f"{URL}?project_id={self.other_board.id}&default_user_ids={self.manager.id}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {proof()}"},
        )
        self.assertEqual(answer.status_code, 201)
        self.env.invalidate_all()
        self.assertEqual(self.cards().project_id, self.board)

    def test_p4_a_signed_in_employee_is_not_the_author(self):
        employee = new_test_user(self.env, "gauges.employee", groups="base.group_user,project.group_project_manager")
        self.authenticate(employee.login, employee.login)
        answer = self.send()
        self.assertEqual(answer.status_code, 201)
        self.assertNotIn("Set-Cookie", answer.headers)
        card = self.cards()
        self.assertEqual(card.create_uid, self.service)
        self.assertNotIn(employee.partner_id, card.message_partner_ids)
        self.assert_answer(self.send(headers={"Authorization": None}), 401, "unauthenticated")

    def test_p4_no_cookie_is_ever_set(self):
        self.assertNotIn("Set-Cookie", self.send().headers)
        self.parameters.set_bool(ENABLED_KEY, False)
        self.assertNotIn("Set-Cookie", self.send().headers)

    # P5, P6: the content

    def test_p5_bad_images_make_no_card(self):
        cut = picture((600, 600), quality=95)
        for name, image in {
            "png": picture(image_format="PNG"),
            "gif": picture(image_format="GIF"),
            "svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
            "html": b"<!doctype html><script>alert(1)</script>",
            "second file": picture() + b"PK\x03\x04",
            "giant": picture((2001, 10)),
            "cut": cut[:len(cut) // 2],
        }.items():
            with self.subTest(name):
                self.assert_answer(self.send(feedback(image_jpeg_base64=image)), 400, "rejected")
        self.assertFalse(self.cards())
        self.assertFalse(self.env["usl.gauges.feedback.receipt"].search_count([("task_id", "=", False)]))

    def test_p5_the_kept_image_is_not_the_received_file(self):
        received = with_gps((1990, 1200))
        self.assertEqual(self.send(feedback(image_jpeg_base64=received)).status_code, 201)
        kept = self.capture(self.cards()).raw.content
        self.assertNotEqual(kept, received)
        self.assertNotIn(GPS_MARK, kept)
        # Native resizing would reopen the image; the entry point keeps its own copy.
        self.assertEqual(Image.open(io.BytesIO(kept)).size, (1990, 1200))

    def test_p6_markup_arrives_as_text(self):
        attack = '<script>alert(1)</script><img src=x onerror="alert(2)"> <a href="javascript:x">y</a> {{7*7}}'
        self.send(feedback(message=attack, email="<b>x</b>@example.com", error_text=attack, app_version="<i>1</i>"))
        card = self.cards()
        for tag in ("<script", "<img", "<a ", "<b>x", "<i>1"):
            self.assertNotIn(tag, card.description)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", card.description)

    # P8: caps

    def test_p8_three_an_hour_for_one_account(self):
        for _number in range(3):
            self.assertEqual(self.send().status_code, 201)
        self.assert_answer(self.send(), 429, "too_many")
        self.assertEqual(self.send(token=proof("account-two")).status_code, 201)
        self.assertEqual(len(self.cards()), 4)

    def test_p8_ten_a_day_for_one_account(self):
        self.parameters.set_int(ACCOUNT_DAY_KEY, 2)
        for _number in range(2):
            self.assertEqual(self.send().status_code, 201)
            self.env.cr.execute(
                "UPDATE usl_gauges_feedback_usage SET create_date = %s", [fields.Datetime.now() - timedelta(hours=2)])
        self.assert_answer(self.send(), 429, "too_many")

    def test_p8_total_cap_tells_the_board_owner_once(self):
        self.parameters.set_int(TOTAL_DAY_KEY, 2)
        for number in range(5):
            answer = self.send(token=proof(f"account-{number}"))
            self.assertEqual(answer.status_code, 201 if number < 2 else 429)
        self.assertEqual(len(self.cards()), 2)
        signal = self.board.activity_ids
        self.assertEqual((len(signal), signal.user_id), (1, self.manager))

    def test_p8_a_retry_is_answered_even_at_the_cap(self):
        first = feedback()
        self.send(first)
        for _number in range(2):
            self.send()
        self.assert_answer(self.send(), 429, "too_many")
        self.assert_answer(self.send(first), 200, "duplicate", first["reference"])

    # P10: nothing leaves Odoo

    def test_p10_no_mail_no_contact_no_assistant_no_archive(self):
        self.board.message_subscribe(self.manager.partner_id.ids)
        watched = [
            name for name in ("mail.mail", "mail.notification", "res.partner", "res.users",
                              "usl.feedback.agent.run", "usl.document.operation", "usl.document")
            if name in self.env
        ]
        before = {name: self.env[name].with_context(active_test=False).search_count([]) for name in watched}
        self.send(feedback(email="stranger@example.com", message="See https://example.com/x", image_jpeg_base64=picture((900, 900))))
        after = {name: self.env[name].with_context(active_test=False).search_count([]) for name in watched}
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(before, after)
        self.assertNotIn(self.service.partner_id, self.cards().message_partner_ids)
        self.assertEqual(len(self.google.calls), 1)

    # P11: mute answers and logs, private capture

    def test_p11_answers_and_logs_tell_nothing(self):
        token = proof("private-account")
        body = feedback(message="private words", email="private@example.com", image_jpeg_base64=picture())
        with self.assertLogs("odoo", "INFO") as logs:
            answer = self.send(body, token)
            self.send({**body, "image_jpeg_base64": "private-broken-image"}, token)
            self.send(body, proof("private-account", pem=STRANGER_PEM))
        self.assertEqual(set(answer.json()), {"status", "reference"})
        self.assertNotIn(str(self.cards().id), answer.text.replace(body["reference"], ""))
        written = "\n".join(logs.output)
        for secret in (token, token.split(".")[2], "private words", "private@example.com", "private-account", "private-broken"):
            self.assertNotIn(secret, written)

    def test_p11_an_unexpected_error_is_mute(self):
        Receipt = self.env.registry["usl.gauges.feedback.receipt"]
        with patch.object(Receipt, "_receive", side_effect=RuntimeError("private words")), \
                self.assertLogs("odoo.addons.usl_gauges_feedback", "ERROR") as logs:
            self.assert_answer(self.send(), 503, "unavailable")
        self.assertNotIn("private words", "\n".join(logs.output))
        self.assertIn("RuntimeError", "\n".join(logs.output))

    def test_p11_a_failed_statement_stays_out_of_the_logs(self):
        def broken(receipts, submission, *_others):
            receipts.env.cr.execute("SELECT %s FROM missing_table", [submission.message])

        Receipt = self.env.registry["usl.gauges.feedback.receipt"]
        with patch.object(Receipt, "_create_card", broken), self.assertLogs("odoo", "INFO") as logs:
            self.assert_answer(self.send(feedback(message="private words")), 503, "unavailable")
        self.assertNotIn("private words", "\n".join(logs.output))

    def test_p11_the_capture_needs_a_login(self):
        self.send(feedback(image_jpeg_base64=picture()))
        capture = self.capture(self.cards())
        self.authenticate(None, None)
        for path in (f"/web/content/{capture.id}", f"/web/image/{capture.id}", f"/web/image/project.task/{self.cards().id}"):
            answer = self.url_open(path)
            self.assertNotEqual(answer.content, capture.raw.content)
            self.assertNotEqual((answer.status_code, answer.content[:3]), (200, b"\xff\xd8\xff"))

    # P12: the register. The simultaneous case is in test_receipt_race.

    def test_p12_a_retry_after_a_lost_answer_makes_no_second_card(self):
        body = feedback(image_jpeg_base64=picture())
        self.assert_answer(self.send(body), 201, "created", body["reference"])
        self.assert_answer(self.send(body), 200, "duplicate", body["reference"])
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(len(self.capture(self.cards())), 1)

    def test_p12_a_failure_in_the_middle_writes_nothing_then_the_retry_works(self):
        body = feedback(image_jpeg_base64=picture())
        Attachment = self.env.registry["ir.attachment"]
        create = Attachment.create

        def broken(attachments, values):
            if any(value.get("name") == "capture.jpg" for value in values):
                raise RuntimeError("disk full")
            return create(attachments, values)

        with patch.object(Attachment, "create", broken), self.assertLogs("odoo.addons.usl_gauges_feedback", "ERROR"):
            self.assert_answer(self.send(body), 503, "unavailable")
        self.assertFalse(self.cards())
        self.assertFalse(self.env["usl.gauges.feedback.receipt"].search([("reference", "=", body["reference"])]))
        self.assertFalse(self.env["usl.gauges.feedback.usage"].search([]))
        self.assert_answer(self.send(body), 201, "created", body["reference"])
        self.assertEqual(len(self.cards()), 1)

    def test_p12_odoo_runs_a_conflicting_request_again_with_its_body(self):
        Receipt = self.env.registry["usl.gauges.feedback.receipt"]
        receive, tries = Receipt._receive, []

        def conflict_once(receipts, *arguments):
            tries.append(1)
            status = receive(receipts, *arguments)
            if len(tries) == 1:
                raise ConcurrencyError
            return status

        body = feedback(image_jpeg_base64=picture())
        with patch.object(Receipt, "_receive", conflict_once), patch("odoo.http.retrying.time.sleep"):
            self.assert_answer(self.send(body), 201, "created", body["reference"])
        self.assertEqual((len(tries), len(self.cards())), (2, 1))

    def test_p12_changed_content_is_new_feedback(self):
        first = feedback()
        self.send(first)
        self.assertEqual(self.send({**first, "reference": feedback()["reference"], "message": "Changed"}).status_code, 201)
        self.assertEqual(len(self.cards()), 2)

    def test_p12_a_reference_never_covers_other_content(self):
        first = feedback()
        self.send(first)
        self.assert_answer(self.send({**first, "message": "Changed"}), 409, "reference_conflict", first["reference"])
        self.assertEqual(len(self.cards()), 1)

    def test_p12_a_replay_stays_harmless_after_the_card_is_deleted(self):
        body = feedback()
        self.send(body)
        self.cards().unlink()
        self.assert_answer(self.send(body), 200, "duplicate", body["reference"])
        self.assertFalse(self.cards())

    # The browser version of the app

    def test_a_browser_may_ask_and_read_the_answer(self):
        head = {"Origin": "https://app.example.com", "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type"}
        preflight = self.url_open(URL, headers=head, method="OPTIONS")
        self.assertEqual(preflight.status_code, 204)
        self.assertIn("Authorization", preflight.headers["Access-Control-Allow-Headers"])
        for answer in (self.send(), self.send(headers={"Authorization": None}), self.send(raw=b"{")):
            self.assertEqual(answer.headers["Access-Control-Allow-Origin"], "*")
            self.assertNotIn("Access-Control-Allow-Credentials", answer.headers)
