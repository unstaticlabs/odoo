"""What a person reads about an upload after the document became restricted."""

import io
import urllib.error
from itertools import product
from unittest.mock import patch

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError, LockError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.usl_documents.models.paperless_client import PaperlessClient

from .test_single_copy import CHECKSUM, SingleCopyCommon

TITLE = "Restricted synthetic title"
DETAIL_FIELDS = (
    "document_id", "target_document_id", "confidentiality", "context_json",
)


@tagged("post_install", "-at_install", "usl_documents")
class TestUploadFollowUp(SingleCopyCommon):
    def _uploaded(self, state="archived", **values):
        """Return the finished upload of the user, and its document."""
        document = self._document(name=TITLE)
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "sent-by-me.pdf",
                "state": state,
                "checksum": CHECKSUM,
                "mime_type": "application/pdf",
                "company_id": self.company.id,
                "user_id": self.user.id,
                "document_id": document.id,
                "context_json": {"confidentiality": "internal"},
                **values,
            },
        )
        return document, operation

    def _restrict(self, document):
        document.sudo().with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr"},
        )
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertFalse(document.with_user(self.user).has_access("read"))

    def _as_user(self, operation):
        self.env.invalidate_all()
        return operation.with_user(self.user).with_context(lang="en_US")

    def test_the_follow_up_gives_the_document_to_its_reader(self):
        document, operation = self._uploaded()
        values = self._as_user(operation)._workspace_values()
        self.assertEqual(values["document_id"], document.id)
        self.assertEqual(values["document_name"], TITLE)
        self.assertEqual(values["confidentiality"], "internal")

    def test_the_follow_up_hides_a_document_that_became_restricted(self):
        for state in ("archived", "failed", "processing"):
            with self.subTest(state=state):
                document, operation = self._uploaded(state)
                self._restrict(document)
                values = self._as_user(operation)._workspace_values()
                self.assertFalse(values["document_id"])
                self.assertEqual(values["document_name"], "sent-by-me.pdf")
                self.assertFalse(values["confidentiality"])
                self.assertFalse(values["confidentiality_label"])
                self.assertNotIn(TITLE, str(values))
                operation.unlink()
                document.sudo().unlink()

    def _answer(self, code):
        """Let the HTTP server give this status for each request."""
        parameters = self.env["ir.config_parameter"].sudo()
        parameters.set_str("usl_documents.paperless_url", "https://paperless.test")
        parameters.set_str("usl_documents.paperless_token", "test-token")
        return patch.object(
            PaperlessClient, "_send",
            side_effect=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                urllib.error.HTTPError(
                    "https://paperless.test/", code, "Synthetic", {}, io.BytesIO(b"{}"),
                ),
            ),
        )

    def _poll_with(self, operation, code, task):
        queue = self.env["usl.document.operation"].with_user(SUPERUSER_ID)
        with self._answer(code), patch.object(PaperlessClient, "task", return_value=task):
            queue.cron_poll_operations()

    @mute_logger("odoo.addons.usl_documents.models.document_operation")
    def test_an_outage_waits_and_a_refusal_ends_at_once(self):
        tag = self.env["usl.paperless.tag"].sudo().with_context(
            usl_documents_cache_write=True,
        ).create({"name": "Synthetic", "paperless_id": 97999, "active": True})
        context = {
            "confidentiality": "internal",
            "company_id": self.company.id,
            "tag_record_ids": tag.ids,
        }
        tasks = {
            "reading": {"status": "success", "related_document": 7999},
            "metadata": {"status": "failure", "result": "It is a duplicate"},
        }
        states = dict.fromkeys((500, 502, 503, 504), "processing")
        states.update(dict.fromkeys((400, 401, 404, 422), "failed"))
        for (step, task), (code, state) in product(tasks.items(), states.items()):
            with self.subTest(step, code=code), self.cr.savepoint() as savepoint:
                document, operation = self._uploaded(
                    "processing",
                    document_id=False,
                    paperless_task_id="task-1",
                    metadata_hash="a" * 64,
                    context_json=context,
                )
                document.sudo().with_context(usl_documents_cache_write=True).write(
                    {"metadata_hash": "a" * 64},
                )
                self.env.flush_all()
                self._poll_with(operation, code, task)
                self.assertEqual(operation.state, state)
                self.assertFalse(document.tag_ids)
                # The present time limit still ends an outage.
                if state == "processing":
                    operation.processing_started_at = "2020-01-01 00:00:00"
                    self._poll_with(operation, code, task)
                    self.assertEqual(operation.state, "failed")
                savepoint.rollback()

    def test_a_refusal_of_the_task_request_ends_at_once(self):
        """An unknown task is an empty list, so a 404 is not about the task."""
        states = dict.fromkeys((404, 408, 429, 500, 502, 503, 504), "processing")
        states.update(dict.fromkeys((400, 401, 403, 406, 422), "failed"))
        queue = self.env["usl.document.operation"].with_user(SUPERUSER_ID)
        for code, state in states.items():
            with self.subTest(code=code), self.cr.savepoint() as savepoint:
                _document, operation = self._uploaded(
                    "processing", document_id=False, paperless_task_id="task-1",
                )
                with self._answer(code):
                    queue.cron_poll_operations()
                    self.assertEqual(operation.state, state)
                    self.assertTrue(operation.error_message)
                    operation.processing_started_at = "2020-01-01 00:00:00"
                    queue.cron_poll_operations()
                    self.assertEqual(operation.state, "failed")
                savepoint.rollback()

    def test_a_busy_document_waits_with_a_text_for_people(self):
        _document, operation = self._uploaded(
            "processing", document_id=False, paperless_task_id="task-1",
        )
        with patch.object(
            type(operation), "_poll_succeeded_task",
            side_effect=LockError("Cannot grab a lock on records"),
        ):
            self._poll_with(operation, 500, {"status": "success"})
        self.assertEqual(operation.state, "processing")
        self.assertIn("The upload waits", operation.error_message)
        self.assertNotIn("lock", operation.error_message)

    def test_a_success_without_a_document_ends_at_the_time_limit(self):
        _document, operation = self._uploaded(
            "processing", document_id=False, paperless_task_id="task-1",
        )
        self._poll_with(operation, 500, {"status": "success"})
        self.assertEqual(operation.state, "processing")
        operation.processing_started_at = "2020-01-01 00:00:00"
        self._poll_with(operation, 500, {"status": "success"})
        self.assertEqual(operation.state, "failed")

    def test_a_new_version_of_a_restricted_document_is_hidden_too(self):
        document, operation = self._uploaded("failed")
        operation.write({"document_id": False, "target_document_id": document.id})
        self._restrict(document)
        values = self._as_user(operation)._workspace_values()
        self.assertFalse(values["target_document_id"])
        self.assertFalse(values["confidentiality"])
        self.assertNotIn(TITLE, str(values))

    def test_every_workspace_route_hides_a_restricted_document(self):
        document, operation = self._uploaded("processing")
        self._restrict(document)
        operations = self.env["usl.document.operation"].with_user(self.user)
        self.env.invalidate_all()
        self.assertEqual(operations.current_workspace_operation()["id"], operation.id)
        self.assertNotIn(TITLE, str(operations.current_workspace_operation()))
        with patch.object(PaperlessClient, "task", return_value=False):
            polled = self._as_user(operation).poll()
        self.assertNotIn(TITLE, str(polled))
        self.assertFalse(polled[operation.id]["confidentiality"])
        operation.state = "failed"
        self.env.invalidate_all()
        failures = operations.workspace_failures()
        self.assertEqual([item["id"] for item in failures], [operation.id])
        self.assertNotIn(TITLE, str(failures))

    @mute_logger("odoo.orm.models", "odoo.models")
    def test_generic_reads_give_no_detail_of_the_document(self):
        document, operation = self._uploaded()
        self._restrict(document)
        self.user.group_ids += self.env.ref("base.group_allow_export")
        conditions = {
            "document_id": ("=", document.id),
            "target_document_id": ("=", False),
            "confidentiality": ("=", "internal"),
            "context_json": ("!=", False),
        }
        as_user = self._as_user(operation)
        # Everything that a list, a form, or a client asks for without names.
        self.assertFalse(set(DETAIL_FIELDS) & set(as_user.fields_get()))
        [row] = as_user.read()
        self.assertFalse(set(DETAIL_FIELDS) & set(row))
        self.assertNotIn(TITLE, str(row))
        arch = as_user.get_view(
            self.env.ref("usl_documents.view_usl_document_operation_list").id, "list",
        )["arch"]
        self.assertNotIn('name="document_id"', arch)
        for field in DETAIL_FIELDS:
            calls = {
                "read": lambda name=field: self._as_user(operation).read([name]),
                "web_read": lambda name=field: self._as_user(operation).web_read(
                    {name: {}},
                ),
                "export": lambda name=field: self._as_user(operation).export_data(
                    [name],
                ),
                "search": lambda name=field: self._as_user(operation).search(
                    [(name, *conditions[name])],
                ),
                "order": lambda name=field: self._as_user(operation).search(
                    [], order=name,
                ),
                "group": lambda name=field: self._as_user(
                    operation,
                ).formatted_read_group([], [name], ["__count"]),
            }
            if field == "context_json":
                # A JSON value has no order and no groups.
                calls.pop("order")
                calls.pop("group")
            for route, call in calls.items():
                with self.subTest(field=field, route=route), self.assertRaises(
                    AccessError,
                ):
                    call()
        with self.assertRaises(AccessError):
            self._as_user(operation).search([("document_id.name", "ilike", TITLE)])

    def test_an_administrator_still_reads_the_details(self):
        document, operation = self._uploaded()
        self._restrict(document)
        [row] = operation.with_user(self.manager).read(["document_id"])
        self.assertEqual(row["document_id"], (document.id, TITLE))

    def test_a_refusal_of_the_archive_names_no_other_document(self):
        document, operation = self._uploaded("processing")
        operation.write({"document_id": False, "paperless_task_id": "task-copy"})
        self._restrict(document)
        with patch.object(
            PaperlessClient,
            "task",
            return_value={
                "status": "failure",
                "result_data": {
                    "error_message": (
                        f"Not consuming sent-by-me.pdf: It is a duplicate of {TITLE} (#7)."
                    ),
                },
            },
        ):
            values = self._as_user(operation).poll()[operation.id]
        self.assertEqual(values["state"], "failed")
        self.assertNotIn(TITLE, str(values))
        self.assertIn("another document already contains it", values["error"])
        self.assertNotIn(TITLE, operation.error_message)

    def test_a_restored_version_does_not_store_a_name_of_the_document(self):
        document = self._document(name=TITLE)
        with (
            patch.object(PaperlessClient, "update_version", return_value="task-version"),
        ):
            result = document._queue_new_version(
                b"synthetic earlier version", f"{TITLE}.pdf", "application/pdf",
                version_label="Restored from first", restored_from="1",
            )
        operation = self.env["usl.document.operation"].sudo().browse(
            result["operation_id"],
        )
        self.assertNotIn(TITLE, operation.name)

    def test_only_an_administrator_is_offered_the_restore(self):
        document = self._document(name=TITLE)
        self._set_state(document, "trashed")
        for person, offered in ((self.user, False), (self.manager, True)):
            with self.subTest(person=person.login):
                as_person = document.with_user(person)
                self.assertTrue(as_person.has_access("write"))
                self.assertEqual(
                    as_person.document_detail(document.id)["can_restore"], offered,
                )
