"""A file that Paperless cannot read stays on its record and is no failure."""

import io
import urllib.error
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from ..models.paperless_client import (
    PaperlessClient,
    PaperlessError,
    PaperlessUnsupportedFile,
)

HTML = b"<!DOCTYPE html><html><body>Synthetic page</body></html>"
REFUSAL = b'{"document":["File type text/html not supported"]}'


@tagged("post_install", "-at_install", "usl_documents")
class TestUnsupportedFile(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        parameters = cls.env["ir.config_parameter"].sudo()
        parameters.set_str("usl_documents.paperless_url", "http://paperless.invalid")
        parameters.set_str("usl_documents.paperless_token", "synthetic")
        cls.env = cls.env(context={**cls.env.context, "lang": "en_US"})
        cls.env.user.lang = "en_US"
        cls.reader = mail_new_test_user(
            cls.env,
            login="unsupported-reader",
            lang="en_US",
            groups="usl_documents.group_documents_user,project.group_project_user",
        )
        project = cls.env["project.project"].create(
            {"name": "Synthetic project", "privacy_visibility": "employees"},
        )
        cls.task = cls.env["project.task"].create(
            {"name": "Synthetic task", "project_id": project.id},
        )
        # The name says text, and so does Odoo. Paperless reads the content.
        cls.attachment = cls.env["ir.attachment"].create(
            {
                "name": "notes.txt",
                "raw": HTML,
                "mimetype": "text/plain",
                "res_model": "project.task",
                "res_id": cls.task.id,
            },
        )
        cls.operation = cls._operations(cls.attachment)

    @classmethod
    def _operations(cls, attachment):
        return cls.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )

    def _send(self, code=400, body=REFUSAL):
        """Run the queue against a Paperless that answers with this error."""
        error = urllib.error.HTTPError(
            "http://paperless.invalid", code, "Refused", {}, io.BytesIO(body),
        )
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(PaperlessClient, "metadata_catalog", return_value={}),
            patch.object(
                type(self.env["usl.document"]),
                "_prepare_archive_context",
                lambda _self, _record, _attachment=None, *, context=None: context,
            ),
            patch(
                "odoo.addons.usl_documents.models.paperless_client"
                ".urllib.request.urlopen",
                side_effect=error,
            ),
        ):
            self.operation._process_native_attachment()

    def _open_failures(self):
        """Count what a release refuses: failed work that nobody read."""
        return self.env["usl.document.operation"].sudo().search_count(
            [
                ("id", "=", self.operation.id),
                ("state", "=", "failed"),
                ("acknowledged", "=", False),
            ],
        )

    def _assert_stays_on_the_record(self):
        self.assertTrue(self.attachment.exists())
        self.assertEqual(self.attachment.res_id, self.task.id)
        self.assertEqual(bytes(self.attachment.raw), HTML)
        self.assertEqual(
            self.attachment.usl_documents_ledger_state, "explicitly_excluded",
        )
        self.assertEqual(
            self.attachment.usl_documents_policy_reason, "unsupported_archive_format",
        )
        self.assertFalse(self._open_failures())
        self.assertFalse(self.task.document_archive_failure_count)
        self.assertEqual(
            self.operation.error_message,
            "Documents cannot read this type of file (text/html), so it was not "
            "archived. The original stays attached to its record.",
        )
        details = self.env["ir.attachment"].with_user(
            self.reader,
        ).get_keep_in_documents_details(self.attachment.ids)
        self.assertEqual(details[str(self.attachment.id)]["state"], "unsupported")

    def test_refused_type_stays_on_the_record(self):
        self._send()
        self._assert_stays_on_the_record()

    def test_type_refused_after_the_upload_stays_on_the_record(self):
        self.operation.write({"state": "processing", "paperless_task_id": "task"})
        with patch.object(
            PaperlessClient,
            "task",
            return_value={
                "status": "failure",
                "result_data": {
                    "error_message": "notes.txt: Unsupported mime type text/html",
                },
            },
        ):
            self.operation.poll()
        self._assert_stays_on_the_record()

    def test_refused_file_is_not_sent_again(self):
        self._send()
        for refresh in (False, True):
            self.assertFalse(
                self.attachment._queue_usl_documents_archive(refresh=refresh),
            )
        self.assertFalse(self._open_failures())
        # Another content is another file: Paperless decides again.
        self.attachment.raw = b"Synthetic plain text"
        self.assertEqual(
            self._operations(self.attachment).filtered(
                lambda operation: operation.state == "pending",
            ).source_attachment_checksum,
            self.attachment.checksum,
        )

    def test_late_refusal_does_not_close_the_replacement(self):
        self.operation.write({"state": "processing", "paperless_task_id": "task"})
        self.attachment.raw = b"Synthetic replacement"
        replacement = self._operations(self.attachment) - self.operation
        replacement.write({"state": "failed", "error_message": "Server error"})
        with patch.object(
            PaperlessClient,
            "task",
            return_value={
                "status": "failure",
                "result_data": {
                    "error_message": "notes.txt: Unsupported mime type text/html",
                },
            },
        ):
            self.operation.poll()
        self.assertTrue(self.operation.acknowledged)
        # The failure of the replacement still waits for a person.
        self.assertFalse(replacement.acknowledged)
        self.assertEqual(self.attachment.usl_documents_ledger_state, "blocked_failure")
        self.assertNotEqual(self.attachment.usl_documents_archive_mode, "never")

    def test_other_refusals_stay_failures(self):
        for code, body in (
            (400, b'{"document":["The file is empty"]}'),
            (400, b'{"created":["Invalid date"]}'),
            (413, b"File type text/html not supported"),
            (500, b"Server error"),
        ):
            with self.subTest(code=code, body=body):
                self.operation.write({"state": "pending"})
                self._send(code, body)
                self.assertTrue(self._open_failures())
                self.assertEqual(
                    self.attachment.usl_documents_ledger_state, "blocked_failure",
                )

    def test_replacement_and_upload_name_the_type(self):
        client = PaperlessClient(self.env)
        for call in (
            lambda: client.upload_multipart(HTML, "notes.txt", "text/plain"),
            lambda: client.update_version(1, HTML, "notes.txt", "text/plain"),
        ):
            for body, expected in (
                (REFUSAL, PaperlessUnsupportedFile),
                (b'{"document":["The file is empty"]}', PaperlessError),
            ):
                error = urllib.error.HTTPError(
                    "http://paperless.invalid", 400, "Refused", {}, io.BytesIO(body),
                )
                with (
                    patch(
                        "odoo.addons.usl_documents.models.paperless_client"
                        ".urllib.request.urlopen",
                        side_effect=error,
                    ),
                    self.assertRaises(PaperlessError) as refusal,
                ):
                    call()
                self.assertIs(type(refusal.exception), expected)
