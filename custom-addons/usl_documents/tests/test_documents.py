import base64
import hashlib
import inspect
import io
import json
import urllib.error
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.modules.module import get_module_path, load_script
from odoo.tests import TransactionCase, tagged

from ..controllers import documents as documents_controller_module
from ..controllers import attachment as attachment_controller_module
from ..controllers.attachment import DocumentsAttachmentController
from ..controllers.documents import DocumentsController
from ..models.document import UslDocument
from ..models.document_sync import UslDocument as UslDocumentSync
from ..models.paperless_client import (
    PaperlessClient,
    PaperlessCompatibilityError,
    PaperlessError,
    PaperlessNotFound,
    PaperlessUnavailable,
)
from odoo.addons.mail.tests.common import mail_new_test_user
from odoo.addons.mail.tools.discuss import Store
from odoo.addons.usl_documents.models.attachment_bridge import ORIGIN_CAPTURE_TOKEN


@tagged("post_install", "-at_install", "usl_documents")
class TestDocuments(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Restricted Company"})
        cls.manager = cls.env.ref("base.user_admin")
        cls.user = mail_new_test_user(
            cls.env,
            login="documents-user",
            name="Documents User",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
            groups="usl_documents.group_documents_user",
        )
        cls.record_editor = mail_new_test_user(
            cls.env,
            login="documents-record-editor",
            name="Documents Record Editor",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
            groups="usl_documents.group_documents_user,base.group_partner_manager",
        )
        cls.accountant = mail_new_test_user(
            cls.env,
            login="documents-accountant",
            name="Evidence Accountant",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
            groups="usl_documents.group_documents_accountant",
        )
        cls.env.ref(
            "usl_pocketid.provider_pocketid",
        )._usl_pocketid_environment_write({"enabled": False})
        cls.partner_a = cls.env["res.partner"].create({
            "name": "Archive Partner A",
            "company_id": cls.company_a.id,
        })
        cls.partner_b = cls.env["res.partner"].create({
            "name": "Archive Partner B",
            "company_id": cls.company_a.id,
        })

    def test_application_menu_has_module_owned_icon(self):
        menu = self.env.ref("usl_documents.menu_usl_documents_root")

        self.assertEqual(
            menu.web_icon,
            "usl_documents,static/description/icon.png",
        )
        self.assertTrue(menu.web_icon_data)
        self.assertEqual(
            menu.action,
            self.env.ref("usl_documents.action_documents_workspace"),
        )
        self.assertFalse(
            self.env.ref(
                "usl_documents.menu_usl_documents_workspace",
                raise_if_not_found=False,
            ),
        )

    def test_attachment_store_exposes_real_thumbnail_write_access(self):
        attachment = (
            self.env["ir.attachment"]
            .with_context(usl_documents_skip_attachment_queue=True)
            .create(
                {
                    "name": "immutable-evidence.pdf",
                    "raw": b"%PDF-1.4 immutable evidence",
                    "mimetype": "application/pdf",
                    "res_model": "res.company",
                    "res_id": self.company_a.id,
                },
            )
        )
        readonly_attachment = attachment.with_user(self.user)
        self.assertTrue(readonly_attachment.has_access("read"))
        self.assertFalse(readonly_attachment.has_access("write"))

        values = (
            Store()
            .add(readonly_attachment, "_store_attachment_fields")
            ._build_result()["ir.attachment"][0]
        )

        self.assertFalse(values["uslCanUpdateThumbnail"])

    def test_readonly_thumbnail_update_is_a_noop_for_existing_clients(self):
        attachment = MagicMock()
        attachment.has_access.side_effect = lambda operation: operation == "read"
        attachment._has_attachments_ownership.return_value = False
        attachment_model = MagicMock()
        attachment_model.browse.return_value.exists.return_value = attachment
        mock_request = SimpleNamespace(env={"ir.attachment": attachment_model})

        with patch.object(attachment_controller_module, "request", mock_request):
            route_method = inspect.unwrap(
                DocumentsAttachmentController.mail_attachement_update_thumbnail,
            )
            result = route_method(
                DocumentsAttachmentController(),
                42,
                thumbnail="ignored",
            )

        self.assertFalse(result)
        attachment._has_attachments_ownership.assert_called_once_with([None])

    def _archived_record_attachment(self, record, paperless_id):
        attachment = self.env["ir.attachment"].create(
            {
                "name": f"record-{paperless_id}.pdf",
                "raw": b"%PDF-1.4 durable record evidence",
                "mimetype": "application/pdf",
                "res_model": record._name,
                "res_id": record.id,
            },
        )
        document = self._document(
            paperless_id,
            checksum=hashlib.sha256(bytes(attachment.raw)).hexdigest(),
        )
        # Paperless confirms the file before it leaves its record.
        self.startPatcher(
            patch.object(
                PaperlessClient,
                "get_document",
                return_value={"versions": [{"checksum": document.checksum}]},
            ),
        )
        document.link_to_record(record._name, record.id)
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
            limit=1,
        )
        operation.sudo().write(
            {"state": "archived", "document_id": document.id},
        )
        message = self.env["mail.message"].sudo().create(
            {
                "model": record._name,
                "res_id": record.id,
                "message_type": "notification",
                "body": "A system notification carries this attachment.",
                "attachment_ids": [Command.link(attachment.id)],
            },
        )
        return attachment, document, message

    def test_record_attachment_unlink_bypasses_notification_message_edit(self):
        attachment, document, message = self._archived_record_attachment(
            self.partner_a,
            15101,
        )

        result = attachment.with_user(
            self.record_editor,
        ).action_remove_archived_from_record(
            "unlink",
        )

        self.assertTrue(result["removed"])
        self.assertIn("remains in Documents", result["message"])
        self.assertFalse(attachment.exists())
        self.assertTrue(document.exists())
        self.assertEqual(document.availability_state, "available")
        self.assertFalse(
            document.sudo().link_ids.filtered(
                lambda link: (
                    link.active
                    and link.res_model == self.partner_a._name
                    and link.res_id == self.partner_a.id
                ),
            ),
        )
        self.assertTrue(message.exists())
        self.assertFalse(message.attachment_ids)

    def test_record_attachment_can_unlink_and_move_archive_to_trash(self):
        attachment, document, _message = self._archived_record_attachment(
            self.partner_a,
            15102,
        )

        with patch.object(PaperlessClient, "trash_document", return_value={}):
            result = attachment.with_user(
                self.record_editor,
            ).action_remove_archived_from_record(
                "trash",
            )

        self.assertTrue(result["removed"])
        self.assertFalse(attachment.exists())
        self.assertEqual(document.availability_state, "trashed")
        self.assertFalse(document.sudo().link_ids.filtered("active"))

    def test_shared_archive_cannot_be_trashed_from_one_record(self):
        attachment, document, _message = self._archived_record_attachment(
            self.partner_a,
            15103,
        )
        document.link_to_record("res.partner", self.partner_b.id)

        with self.assertRaisesRegex(UserError, "supports another Odoo record"):
            attachment.with_user(
                self.record_editor,
            ).action_remove_archived_from_record(
                "trash",
            )

        self.assertTrue(attachment.exists())
        self.assertEqual(document.availability_state, "available")
        details = self.env["ir.attachment"].with_user(
            self.record_editor,
        ).get_keep_in_documents_details([attachment.id])[str(attachment.id)]
        self.assertTrue(details["can_remove_from_record"])
        self.assertFalse(details["can_move_to_trash"])

    def test_readonly_accountant_cannot_remove_record_attachment(self):
        attachment, _document, _message = self._archived_record_attachment(
            self.partner_a,
            15104,
        )

        with self.assertRaises(AccessError):
            attachment.with_user(self.accountant).action_remove_archived_from_record(
                "unlink",
            )

        self.assertTrue(attachment.exists())

    def test_french_navigation_and_matching_terms_are_contextual(self):
        smart_view = self.env.ref(
            "usl_documents.smart_view_hr",
        ).with_context(lang="fr_FR")
        self.assertEqual(smart_view.name, "RH")

        tags = self.env["usl.paperless.tag"].with_context(lang="fr_FR")
        matching_labels = dict(
            tags._fields["matching_algorithm"]._description_selection(tags.env),
        )
        self.assertEqual(matching_labels["3"], "Correspondance exacte")

    def _document(self, paperless_id, **values):
        return self.env["usl.document"].create({
            "name": values.pop("name", f"Document {paperless_id}"),
            "paperless_id": paperless_id,
            "company_id": values.pop("company_id", self.company_a.id),
            "confidentiality": values.pop("confidentiality", "internal"),
            "review_state": values.pop("review_state", "classified"),
            "permission_sync_state": values.pop(
                "permission_sync_state", "synchronized",
            ),
            **values,
        })

    def _archive_metadata_hash(self, record):
        return self.env["usl.document"]._archive_metadata_hash(
            record._document_archive_context(),
        )

    def _tag(self, paperless_id, name, **values):
        return (
            self.env["usl.paperless.tag"]
            .with_context(usl_documents_cache_write=True)
            .create(
                {
                    "paperless_id": paperless_id,
                    "name": name,
                    "color": values.pop("color", "#336699"),
                    "text_color": values.pop("text_color", "#ffffff"),
                    **values,
                },
            )
        )

    def _correspondent(self, paperless_id, name, **values):
        return (
            self.env["usl.paperless.correspondent"]
            .with_context(usl_documents_cache_write=True)
            .create({"paperless_id": paperless_id, "name": name, **values})
        )

    def _document_type(self, paperless_id, name, **values):
        return (
            self.env["usl.paperless.document.type"]
            .with_context(usl_documents_cache_write=True)
            .create({"paperless_id": paperless_id, "name": name, **values})
        )

    @staticmethod
    def _remote_metadata_factory():
        sequence = iter(range(8000, 9000))

        def create(_client, _kind, values):
            return {
                "id": next(sequence),
                "matching_algorithm": values.get("matching_algorithm", 0),
                "is_insensitive": values.get("is_insensitive", False),
                "document_count": 0,
                **values,
            }

        return create

    @staticmethod
    def _paperless_v10_document(paperless_id, root_checksum, *, later_checksums=()):
        """Return a document as Paperless API v10 lists it.

        A v10 document has no top-level ``checksum``. Each file's checksum is
        in ``versions``, newest first; the root entry is the received file.
        """
        versions = [
            {
                "id": paperless_id * 100 + index,
                "added": "2026-12-20T09:00:00Z",
                "version_label": f"Version {index + 1}",
                "checksum": checksum,
                "is_root": False,
            }
            for index, checksum in reversed(
                list(enumerate(later_checksums, start=1)),
            )
        ]
        versions.append(
            {
                "id": paperless_id,
                "added": "2026-12-01T09:00:00Z",
                "version_label": None,
                "checksum": root_checksum,
                "is_root": True,
            },
        )
        return {
            "id": paperless_id,
            "title": f"Archive {paperless_id}",
            "root_document": None,
            "versions": versions,
        }

    @staticmethod
    def _paperless_351_document_list(documents, *, ignore_filters=False):
        """Answer GET /api/documents/ the way Paperless 3.5.1 filters it.

        Paperless declares ``checksum__iexact`` (with ``__icontains``,
        ``__istartswith`` and ``__iendswith``) on the root file's checksum,
        but no bare ``checksum`` filter: django-filter ignores that parameter
        and serves the unfiltered list. ``ignore_filters`` stands for a
        server that honours no checksum filter at all.
        """

        def request(_client, method, path, *, query=None, **_kwargs):
            if (method, path) != ("GET", "/api/documents/"):
                raise AssertionError(f"Unexpected Paperless request {method} {path}")
            query = dict(query or {})
            results = list(documents)
            expected = query.get("checksum__iexact")
            if expected is not None and not ignore_filters:
                results = [
                    item
                    for item in results
                    if any(
                        version["is_root"]
                        and version["checksum"].lower() == str(expected).lower()
                        for version in item["versions"]
                    )
                ]
            page = int(query.get("page", 1))
            page_size = int(query.get("page_size", 25))
            start = (page - 1) * page_size
            return (
                {
                    "count": len(results),
                    "next": (
                        f"http://paperless.test/api/documents/?page={page + 1}"
                        if start + page_size < len(results)
                        else None
                    ),
                    "previous": None,
                    "results": results[start:start + page_size],
                },
                {"X-Api-Version": "10", "X-Version": "3.5.1"},
            )

        return request

    def test_native_task_attachment_queues_without_calling_paperless(self):
        project = self.env["project.project"].create({"name": "Launch"})
        task = self.env["project.task"].create(
            {"name": "Supplier briefing", "project_id": project.id},
        )

        with patch.object(PaperlessClient, "_request") as request:
            attachment = self.env["ir.attachment"].create(
                {
                    "name": "briefing.pdf",
                    "raw": b"native task evidence",
                    "mimetype": "application/pdf",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
            )

        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        self.assertEqual(len(operation), 1)
        self.assertEqual(operation.state, "pending")
        self.assertEqual(operation.archive_mode, "automatic")
        self.assertEqual(operation.document_role, "background")
        self.assertEqual(operation.attachment_origin, "direct_record")
        self.assertEqual(operation.policy_reason, "project_direct_attachment")
        self.assertEqual(operation.source_attachment_checksum, attachment.checksum)
        self.assertEqual(operation.context_json["tags"], ["Projects"])
        self.assertEqual(
            operation.context_json["related_records"],
            [
                {"model": "project.task", "id": task.id},
                {"model": "project.project", "id": project.id},
            ],
        )
        self.assertEqual(bytes(attachment.raw), b"native task evidence")
        self.assertEqual(attachment.usl_documents_archive_mode, "automatic")
        self.assertEqual(attachment.usl_documents_document_role, "background")
        self.assertEqual(attachment.usl_documents_ledger_state, "pending")
        request.assert_not_called()

    def test_backfill_captures_attachment_audit_timestamps_before_queue_writes(self):
        task = self.env["project.task"].create({"name": "Historical evidence"})
        attachment = self.env["ir.attachment"].with_context(
            usl_documents_skip_attachment_queue=True,
        ).create(
            {
                "name": "historical.pdf",
                "raw": b"historical timestamps",
                "mimetype": "application/pdf",
                "res_model": "project.task",
                "res_id": task.id,
            },
        )
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date=%s, write_date=%s WHERE id=%s",
            ["2025-04-03 09:15:00", "2025-07-08 17:45:00", attachment.id],
        )
        attachment.invalidate_recordset(["create_date", "write_date"])

        operation = attachment.with_context(
            usl_documents_skip_attachment_queue=False,
        )._queue_usl_documents_archive()

        self.assertEqual(
            operation.original_created_at,
            fields.Datetime.to_datetime("2025-04-03 09:15:00"),
        )
        self.assertEqual(
            operation.original_modified_at,
            fields.Datetime.to_datetime("2025-07-08 17:45:00"),
        )
        self.assertEqual(
            operation.context_json["original_created_at"],
            "2025-04-03 09:15:00",
        )

    def test_project_chatter_attachment_waits_for_keep_in_documents(self):
        project = self.env["project.project"].create({"name": "Chatter policy"})
        task = self.env["project.task"].create(
            {"name": "Chatter note", "project_id": project.id},
        )

        message = task.message_post(
            body="A native attachment remains immediately available.",
            attachments=[("chatter-note.txt", b"keep only when requested")],
        )
        attachment = message.attachment_ids.filtered(
            lambda item: item.name == "chatter-note.txt",
        )

        self.assertEqual(len(attachment), 1)
        self.assertEqual(attachment.usl_documents_origin, "chatter")
        self.assertEqual(attachment.usl_documents_archive_mode, "on_request")
        self.assertEqual(attachment.usl_documents_document_role, "library")
        self.assertEqual(
            attachment.usl_documents_policy_reason,
            "project_chatter_on_request",
        )
        self.assertEqual(
            attachment.usl_documents_ledger_state,
            "native_only_on_request",
        )
        self.assertFalse(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "=", attachment.id)],
            ),
        )
        self.assertEqual(
            self.env["ir.attachment"].get_keep_in_documents_states(
                [attachment.id],
            ),
            {str(attachment.id): "available"},
        )
        self.assertEqual(
            self.env["ir.attachment"].get_keep_in_documents_details(
                [attachment.id],
            )[str(attachment.id)]["status_label"],
            "Keep in Documents",
        )

        first = attachment.action_keep_in_documents()
        second = attachment.action_keep_in_documents()
        ui_result = attachment.action_keep_in_documents_from_ui()

        self.assertEqual(first, second)
        self.assertEqual(ui_result["operation_id"], first.id)
        self.assertEqual(first.archive_mode, "on_request")
        self.assertEqual(first.document_role, "library")
        self.assertEqual(first.attachment_origin, "chatter")
        self.assertEqual(first.context_json["archive_mode"], "on_request")
        self.assertEqual(first.context_json["document_role"], "library")
        self.assertEqual(attachment.usl_documents_ledger_state, "pending")
        self.assertIn("original stays attached", ui_result["message"])
        self.assertEqual(ui_result["detail"]["state"], "pending")
        self.assertEqual(
            self.env["ir.attachment"].get_keep_in_documents_states(
                [attachment.id],
            ),
            {},
        )
        archived = self._document(72001)
        first.sudo().write({"state": "archived", "document_id": archived.id})
        archived_detail = self.env[
            "ir.attachment"
        ].get_keep_in_documents_details([attachment.id])[str(attachment.id)]
        self.assertEqual(archived_detail["state"], "archived")
        self.assertEqual(archived_detail["document_id"], archived.id)
        action = attachment.action_open_in_documents()
        self.assertEqual(action["tag"], "usl_documents.workspace")
        self.assertEqual(action["params"]["initial_document_id"], archived.id)
        self.assertEqual(action["params"]["res_model"], "project.task")
        self.assertEqual(action["params"]["res_id"], task.id)

    def test_keep_in_documents_fails_clearly_when_scheduler_is_paused(self):
        project = self.env["project.project"].create({"name": "Paused archive"})
        task = self.env["project.task"].create(
            {"name": "Paused archive task", "project_id": project.id},
        )
        message = task.message_post(
            body="The native attachment must remain available.",
            attachments=[("paused.txt", b"not silently queued")],
        )
        attachment = message.attachment_ids.filtered(
            lambda item: item.name == "paused.txt",
        )
        self.env.ref(
            "usl_documents.ir_cron_usl_documents_attachment_queue",
        ).sudo().write({"active": False})

        with self.assertRaisesRegex(UserError, "archiving is paused"):
            attachment.action_keep_in_documents()

        self.assertEqual(
            attachment.usl_documents_ledger_state,
            "native_only_on_request",
        )
        self.assertFalse(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "=", attachment.id)],
            ),
        )

    def test_search_workspaces_keep_background_out_of_home_until_promoted(self):
        project = self.env["project.project"].create(
            {"name": "Search UX project", "company_id": self.company_a.id},
        )
        document = self._document(
            71001,
            source="paperless",
            intake_role="background",
            paperless_created=fields.Datetime.now(),
        )
        link = self.env["usl.document.link"].create_for_record(
            document,
            "project.project",
            project.id,
            archive_mode="automatic",
            policy_role="background",
            attachment_origin="direct_record",
            policy_reason="project_direct_background",
        )
        documents = self.env["usl.document"].with_user(self.user)

        self.assertNotIn(
            document.id,
            [item["id"] for item in documents.workspace_data(workspace="home")["documents"]],
        )
        self.assertEqual(
            documents.workspace_data(workspace="archive_search")["count"],
            0,
        )
        archive_result = documents.workspace_data(
            workspace="archive_search",
            paperless_id=document.paperless_id,
        )
        self.assertEqual([item["id"] for item in archive_result["documents"]], [document.id])
        self.assertEqual(
            [
                item["id"]
                for item in documents.workspace_data(workspace="projects")["documents"]
            ],
            [document.id],
        )

        before_identity = (document.paperless_id, document.version_ids.ids)
        detail = documents.browse(document.id).action_set_library_visibility(
            True,
            res_model="project.project",
            res_id=project.id,
        )

        self.assertEqual(detail["paperless_id"], document.paperless_id)
        self.assertEqual(link.document_role, "library")
        self.assertEqual(before_identity, (document.paperless_id, document.version_ids.ids))
        self.assertIn(
            document.id,
            [item["id"] for item in documents.workspace_data(workspace="home")["documents"]],
        )
        self.assertIn(
            document.id,
            [
                item["id"]
                for item in documents.workspace_data(workspace="library")["documents"]
            ],
        )

        documents.browse(document.id).action_set_library_visibility(
            False,
            res_model="project.project",
            res_id=project.id,
        )

        self.assertEqual(link.document_role, "background")
        self.assertTrue(link.active)
        self.assertEqual(before_identity, (document.paperless_id, document.version_ids.ids))
        self.assertNotIn(
            document.id,
            [item["id"] for item in documents.workspace_data(workspace="home")["documents"]],
        )

    def test_personal_star_is_private_and_does_not_promote_background_role(self):
        document = self._document(
            71002,
            source="paperless",
            intake_role="background",
        )
        user_document = document.with_user(self.user)

        user_document.action_set_starred(True)

        self.assertTrue(user_document.is_starred)
        self.assertFalse(document.with_user(self.manager).is_starred)
        self.assertEqual(
            self.env["usl.document.user.state"].with_user(self.user).search([]).user_id,
            self.user,
        )
        self.assertFalse(
            self.env["usl.document.user.state"].with_user(self.manager).search([]),
        )
        self.assertEqual(document.intake_role, "background")
        self.assertFalse(document.is_prominent)
        self.assertIn(
            document.id,
            [
                item["id"]
                for item in self.env["usl.document"]
                .with_user(self.user)
                .workspace_data(workspace="library")["documents"]
            ],
        )
        self.assertNotIn(
            document.id,
            [
                item["id"]
                for item in self.env["usl.document"]
                .with_user(self.user)
                .workspace_data(workspace="home")["documents"]
            ],
        )

    def test_primary_navigation_hides_restricted_and_diagnostic_views(self):
        ordinary_keys = set(
            self.env["usl.document.smart.view"]
            .with_user(self.user)
            .accessible_views()
            .mapped("key"),
        )
        manager_keys = set(
            self.env["usl.document.smart.view"]
            .with_user(self.manager)
            .accessible_views()
            .mapped("key"),
        )

        self.assertTrue(
            {"home", "library", "projects", "archive_search", "trash"}.issubset(
                ordinary_keys,
            ),
        )
        self.assertFalse({"hr", "inbox", "all"}.intersection(ordinary_keys))
        self.assertTrue({"hr", "inbox", "all"}.issubset(manager_keys))

    def test_mandatory_evidence_overrides_chatter_origin(self):
        employee = self.env["hr.employee"].create(
            {"name": "Mandatory evidence employee"},
        )

        message = employee.message_post(
            body="Provider evidence",
            attachments=[("employee-evidence.txt", b"mandatory HR evidence")],
        )
        attachment = message.attachment_ids.filtered(
            lambda item: item.name == "employee-evidence.txt",
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )

        self.assertEqual(len(operation), 1)
        self.assertEqual(operation.archive_mode, "mandatory")
        self.assertEqual(operation.document_role, "evidence")
        self.assertEqual(operation.attachment_origin, "chatter")
        self.assertEqual(operation.confidentiality, "hr")

    def test_generated_transient_output_is_explicitly_excluded(self):
        task = self.env["project.task"].create({"name": "Transient preview"})
        attachment = self.env["ir.attachment"].with_context(
            usl_documents_origin_token=ORIGIN_CAPTURE_TOKEN,
            usl_documents_attachment_origin="generated_transient",
        ).create(
            {
                "name": "draft-preview.txt",
                "raw": b"regenerated preview",
                "mimetype": "text/plain",
                "res_model": task._name,
                "res_id": task.id,
            },
        )

        self.assertEqual(attachment.usl_documents_origin, "generated_transient")
        self.assertEqual(attachment.usl_documents_archive_mode, "never")
        self.assertEqual(
            attachment.usl_documents_policy_reason,
            "transient_generated_output",
        )
        self.assertEqual(
            attachment.usl_documents_ledger_state,
            "explicitly_excluded",
        )
        self.assertFalse(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "=", attachment.id)],
            ),
        )

    def test_generated_final_output_queues_as_authoritative_evidence(self):
        task = self.env["project.task"].create({"name": "Final output"})
        attachment = self.env["ir.attachment"].with_context(
            usl_documents_origin_token=ORIGIN_CAPTURE_TOKEN,
            usl_documents_attachment_origin="generated_final",
        ).create(
            {
                "name": "approved-output.pdf",
                "raw": b"approved final output",
                "mimetype": "application/pdf",
                "res_model": task._name,
                "res_id": task.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )

        self.assertEqual(len(operation), 1)
        self.assertEqual(attachment.usl_documents_origin, "generated_final")
        self.assertEqual(operation.source, "odoo_generated")
        self.assertEqual(operation.document_role, "evidence")
        self.assertEqual(operation.policy_reason, "final_generated_output")
        self.assertEqual(operation.state, "pending")

    def test_client_context_cannot_forge_attachment_origin(self):
        task = self.env["project.task"].create({"name": "Origin protection"})
        attachment = self.env["ir.attachment"].with_context(
            usl_documents_origin_token="client-controlled-value",
            usl_documents_attachment_origin="chatter",
        ).create(
            {
                "name": "direct.txt",
                "raw": b"direct record upload",
                "mimetype": "text/plain",
                "res_model": task._name,
                "res_id": task.id,
            },
        )

        self.assertEqual(attachment.usl_documents_origin, "direct_record")
        self.assertEqual(attachment.usl_documents_archive_mode, "automatic")
        with self.assertRaises(AccessError):
            attachment.with_user(self.user).write(
                {"usl_documents_archive_mode": "never"},
            )

    def test_root_prominence_uses_only_accessible_relationship_roles(self):
        document = self._document(9701, intake_role="background")
        document.link_to_record(
            "res.partner",
            self.partner_a.id,
            policy_role="background",
            policy_reason="contact_background_reference",
        )
        employee = self.env["hr.employee"].create({"name": "Restricted evidence"})
        document.link_to_record(
            "hr.employee",
            employee.id,
            archive_mode="mandatory",
            policy_role="evidence",
            policy_reason="employee_evidence",
        )

        self.assertTrue(document.is_prominent)
        self.assertFalse(document.with_user(self.user).is_prominent)

    def test_root_prominence_keeps_readable_inactive_relationships(self):
        partner = self.env["res.partner"].create(
            {"name": "Archived but readable partner", "active": False},
        )
        document = self._document(9702, intake_role="background")
        document.link_to_record(
            "res.partner",
            partner.id,
            policy_role="library",
            policy_reason="archived_contact_reference",
        )

        self.assertTrue(document.with_user(self.user).is_prominent)

    def test_attachment_reparent_and_repeat_queue_are_idempotent(self):
        task = self.env["project.task"].create({"name": "Final owner"})
        attachment = self.env["ir.attachment"].create(
            {
                "name": "composer-note.txt",
                "raw": b"wait for final record",
                "mimetype": "text/plain",
            },
        )
        self.assertFalse(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "=", attachment.id)],
            ),
        )

        attachment.write({"res_model": "project.task", "res_id": task.id})
        attachment._queue_usl_documents_archive()
        attachment._post_add_create()

        self.assertEqual(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "=", attachment.id)],
            ),
            1,
        )

    def test_changed_native_attachment_creates_archive_version_operation(self):
        task = self.env["project.task"].create({"name": "Versioned evidence"})
        attachment = self.env["ir.attachment"].create(
            {
                "name": "evidence.txt",
                "raw": b"first version",
                "mimetype": "text/plain",
                "res_model": "project.task",
                "res_id": task.id,
            },
        )
        first = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        document = self._document(7800, source="odoo_attachment")
        first.sudo().write({"state": "archived", "document_id": document.id})
        obsolete = self.env["usl.document.operation"].sudo().create(
            {
                "name": "obsolete attempt",
                "state": "failed",
                "checksum": "0" * 64,
                "company_id": first.company_id.id,
                "source_attachment_id": attachment.id,
                "source_attachment_checksum": "0" * 40,
                "error_message": "The earlier binary could not be archived.",
            },
        )

        attachment.write({"raw": b"second version"})

        operations = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
            order="id",
        )
        self.assertEqual(len(operations), 3)
        current = operations[-1]
        self.assertEqual(current.state, "pending")
        self.assertEqual(current.target_document_id, document)
        self.assertNotEqual(
            operations[0].source_attachment_checksum,
            current.source_attachment_checksum,
        )
        current.sudo().write({"state": "archived", "document_id": document.id})
        self.assertTrue(obsolete.acknowledged)
        self.assertTrue(obsolete.acknowledged_at)

    def test_archive_outage_keeps_native_attachment_and_schedules_retry(self):
        task = self.env["project.task"].create({"name": "Offline archive"})
        attachment = self.env["ir.attachment"].create(
            {
                "name": "offline.pdf",
                "raw": b"still usable in Odoo",
                "mimetype": "application/pdf",
                "res_model": "project.task",
                "res_id": task.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        with patch.object(
            type(self.env["usl.document"]),
            "_prepare_archive_context",
            side_effect=PaperlessUnavailable("Archive unavailable"),
        ):
            result = operation._process_native_attachment()

        self.assertFalse(result)
        self.assertEqual(operation.state, "pending")
        self.assertEqual(operation.attempt_count, 1)
        self.assertTrue(operation.next_attempt_at)
        self.assertEqual(bytes(attachment.raw), b"still usable in Odoo")

    def test_archive_uses_queued_target_after_mail_detaches_attachment(self):
        task = self.env["project.task"].create({"name": "Mail evidence target"})
        attachment = self.env["ir.attachment"].create(
            {
                "name": "mail-evidence.pdf",
                "raw": b"evidence retained on a chatter message",
                "mimetype": "application/pdf",
                "res_model": task._name,
                "res_id": task.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        attachment.with_context(usl_documents_skip_attachment_queue=True).write(
            {"res_model": False, "res_id": 0},
        )

        with patch.object(
            type(self.env["usl.document"]),
            "upload_from_odoo",
            autospec=True,
            return_value={"state": "processing"},
        ) as upload:
            result = operation._process_native_attachment()

        self.assertTrue(result)
        self.assertEqual(upload.call_args.kwargs["res_model"], task._name)
        self.assertEqual(upload.call_args.kwargs["res_id"], task.id)

    def test_unexpected_attachment_failure_does_not_block_following_item(self):
        tasks = self.env["project.task"].create(
            [{"name": "Broken evidence"}, {"name": "Following evidence"}],
        )
        attachments = self.env["ir.attachment"].create(
            [
                {
                    "name": "broken.pdf",
                    "raw": b"broken",
                    "mimetype": "application/pdf",
                    "res_model": "project.task",
                    "res_id": tasks[0].id,
                },
                {
                    "name": "following.pdf",
                    "raw": b"following",
                    "mimetype": "application/pdf",
                    "res_model": "project.task",
                    "res_id": tasks[1].id,
                },
            ],
        )
        operations = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "in", attachments.ids)],
            order="id",
        )

        def process(operation):
            if operation == operations[0]:
                raise KeyError("detached attachment")
            operation.sudo().write({"state": "archived"})
            return True

        with patch.object(
            type(operations),
            "_process_native_attachment",
            autospec=True,
            side_effect=process,
        ):
            processed = operations.cron_process_attachment_queue()

        self.assertGreaterEqual(processed, 2)
        self.assertEqual(operations[0].state, "failed")
        self.assertIn("KeyError", operations[0].error_message)
        self.assertEqual(operations[1].state, "archived")

    def test_native_attachment_links_trashed_match_without_restoring_it(self):
        task = self.env["project.task"].create({"name": "Preserved Trash intent"})
        content = b"native evidence whose archive root is in Trash"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        document = self._document(
            7900,
            checksum=checksum,
            metadata_hash=self._archive_metadata_hash(task),
            availability_state="trashed",
        )
        attachment = self.env["ir.attachment"].create(
            {
                "name": "preserved-trash.pdf",
                "raw": content,
                "mimetype": "application/pdf",
                "res_model": "project.task",
                "res_id": task.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        metadata_factory = self._remote_metadata_factory()

        with (
            patch.object(
                PaperlessClient,
                "create_metadata",
                autospec=True,
                side_effect=metadata_factory,
            ),
            patch.object(PaperlessClient, "upload_multipart") as upload,
        ):
            result = operation._process_native_attachment()

        self.assertFalse(result)
        self.assertEqual(operation.state, "failed")
        self.assertEqual(operation.review_reason, "paperless_trash")
        self.assertEqual(operation.document_id, document)
        self.assertEqual(document.availability_state, "trashed")
        self.assertEqual(document.review_state, "needs_attention")
        self.assertEqual(
            document.link_ids.filtered(
                lambda link: link.res_model == "project.task" and link.res_id == task.id,
            ).document_id,
            document,
        )
        self.assertEqual(bytes(attachment.raw), content)
        upload.assert_not_called()

    def test_trash_conflict_does_not_abort_next_attachment(self):
        first_task = self.env["project.task"].create({"name": "Trash conflict"})
        second_task = self.env["project.task"].create({"name": "Reusable evidence"})
        first_content = b"conflicting trashed binary"
        second_content = b"already archived binary"
        self._document(
            7901,
            checksum=__import__("hashlib").sha256(first_content).hexdigest(),
            metadata_hash=self._archive_metadata_hash(first_task),
            availability_state="trashed",
        )
        available = self._document(
            7902,
            checksum=__import__("hashlib").sha256(second_content).hexdigest(),
            metadata_hash=self._archive_metadata_hash(second_task),
        )
        attachments = self.env["ir.attachment"].create(
            [
                {
                    "name": "trash-conflict.pdf",
                    "raw": first_content,
                    "mimetype": "application/pdf",
                    "res_model": "project.task",
                    "res_id": first_task.id,
                },
                {
                    "name": "reused.pdf",
                    "raw": second_content,
                    "mimetype": "application/pdf",
                    "res_model": "project.task",
                    "res_id": second_task.id,
                },
            ],
        )
        metadata_factory = self._remote_metadata_factory()
        with (
            patch.object(
                PaperlessClient,
                "create_metadata",
                autospec=True,
                side_effect=metadata_factory,
            ),
            patch.object(PaperlessClient, "update_document_metadata") as update,
        ):
            update.return_value = {
                "id": available.paperless_id,
                "title": available.name,
                "checksum": available.checksum,
                "tags": [],
            }
            processed = self.env["usl.document.operation"].cron_process_attachment_queue()

        operations = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "in", attachments.ids)],
        )
        operation_by_attachment = {
            operation.source_attachment_id.id: operation for operation in operations
        }
        conflicted = operation_by_attachment[attachments[0].id]
        reused = operation_by_attachment[attachments[1].id]
        self.assertGreaterEqual(processed, 2)
        self.assertEqual(conflicted.state, "failed")
        self.assertEqual(conflicted.review_reason, "paperless_trash")
        self.assertEqual(reused.state, "archived")
        self.assertEqual(reused.document_id, available)

    def test_project_context_uses_one_stable_tag_for_every_task(self):
        project = self.env["project.project"].create({"name": "Studio Launch"})
        first = self.env["project.task"].create(
            {"name": "Storyboard", "project_id": project.id},
        )
        second = self.env["project.task"].create(
            {"name": "Production", "project_id": project.id},
        )
        metadata_factory = self._remote_metadata_factory()
        with patch.object(
            PaperlessClient,
            "create_metadata",
            autospec=True,
            side_effect=metadata_factory,
        ):
            first_context = self.env["usl.document"]._prepare_archive_context(first)
            second_context = self.env["usl.document"]._prepare_archive_context(second)

        mappings = self.env["usl.document.context.tag"].sudo().search(
            [("namespace", "=", "project"), ("res_id", "=", project.id)],
        )
        self.assertEqual(len(mappings), 1)
        self.assertEqual(
            set(first_context["tag_record_ids"]),
            set(second_context["tag_record_ids"]),
        )
        self.assertEqual(mappings.tag_name, "Project · Studio Launch")

    def test_existing_attachment_backfill_is_bounded_and_resumable(self):
        task = self.env["project.task"].create({"name": "Backfill"})
        attachments = self.env["ir.attachment"].with_context(
            usl_documents_skip_attachment_queue=True,
        ).create(
            [
                {
                    "name": f"backfill-{index}.txt",
                    "raw": f"content-{index}".encode(),
                    "mimetype": "text/plain",
                    "res_model": "project.task",
                    "res_id": task.id,
                }
                for index in range(3)
            ],
        )
        first = self.env["usl.document.operation"]._queue_existing_attachments(
            after_id=attachments[0].id - 1,
            limit=2,
        )
        second = self.env["usl.document.operation"]._queue_existing_attachments(
            after_id=first["last_id"],
            limit=2,
        )

        self.assertEqual(first["scanned"], 2)
        self.assertFalse(first["complete"])
        self.assertEqual(second["scanned"], 1)
        self.assertTrue(second["complete"])
        self.assertEqual(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "in", attachments.ids)],
            ),
            3,
        )

    def test_non_archivable_native_evidence_is_explicitly_excluded(self):
        task = self.env["project.task"].create({"name": "Native evidence"})
        attachments = self.env["ir.attachment"].with_context(
            usl_documents_skip_attachment_queue=True,
        ).create(
            [
                {
                    "name": "calendar.ics",
                    "raw": b"BEGIN:VCALENDAR\nEND:VCALENDAR",
                    "mimetype": "text/calendar",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
                {
                    "name": "invoice.xml",
                    "raw": b"<Invoice/>",
                    # Odoo may conservatively identify uploaded XML as text.
                    "mimetype": "text/plain",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
                {
                    "name": "closing-package.zip",
                    "raw": b"PK\x03\x04not-a-real-archive",
                    "mimetype": "application/zip",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
                {
                    "name": "terms.html",
                    "raw": b"<html><body>Terms</body></html>",
                    # Source systems may conservatively label HTML as plain text.
                    "mimetype": "text/plain",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
                {
                    "name": "legacy-terms.htm",
                    "raw": b"<html><body>Legacy terms</body></html>",
                    "mimetype": "text/html",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
            ],
        )

        for attachment in attachments:
            self.assertEqual(
                attachment._usl_documents_archive_eligibility(),
                (False, "unsupported_archive_format"),
            )
            self.assertTrue(attachment.exists())
        self.assertFalse(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "in", attachments.ids)],
            ),
        )

    def test_explicit_exclusion_retires_only_its_stale_failure(self):
        task = self.env["project.task"].create({"name": "Native-only evidence"})
        attachment = self.env["ir.attachment"].with_context(
            usl_documents_skip_attachment_queue=True,
        ).create(
            {
                "name": "terms.html",
                "raw": b"<html><body>Terms</body></html>",
                "mimetype": "text/plain",
                "res_model": "project.task",
                "res_id": task.id,
            },
        )
        obsolete = self.env["usl.document.operation"].sudo().create(
            {
                "name": attachment.name,
                "state": "failed",
                "checksum": "8" * 64,
                "company_id": self.company_a.id,
                "user_id": self.user.id,
                "source_attachment_id": attachment.id,
                "source_attachment_checksum": attachment.checksum,
                "error_message": "Paperless rejected the upload.",
            },
        )
        unrelated = self.env["usl.document.operation"].sudo().create(
            {
                "name": "corrupted.pdf",
                "state": "failed",
                "checksum": "9" * 64,
                "company_id": self.company_a.id,
                "user_id": self.user.id,
                "error_message": "The PDF is corrupted.",
            },
        )

        self.assertEqual(
            attachment._usl_documents_archive_eligibility(refresh=True),
            (False, "unsupported_archive_format"),
        )

        self.assertTrue(obsolete.acknowledged)
        self.assertTrue(obsolete.acknowledged_at)
        self.assertFalse(unrelated.acknowledged)
        self.assertEqual(
            attachment.usl_documents_ledger_state,
            "explicitly_excluded",
        )

    def test_inline_and_tiny_placeholder_images_are_not_archived(self):
        task = self.env["project.task"].create({"name": "Mail evidence"})
        inline, placeholder, evidence = self.env["ir.attachment"].with_context(
            usl_documents_skip_attachment_queue=True,
        ).create(
            [
                {
                    "name": "dbFamilyCID4.jpeg",
                    "raw": b"x" * 2048,
                    "mimetype": "image/jpeg",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
                {
                    "name": "tracking.png",
                    "raw": b"x" * 4096,
                    "mimetype": "image/png",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
                {
                    "name": "site-photo.jpg",
                    "raw": b"x" * 4097,
                    "mimetype": "image/jpeg",
                    "res_model": "project.task",
                    "res_id": task.id,
                },
            ],
        )

        self.assertEqual(
            inline._usl_documents_archive_eligibility(),
            (False, "inline_message_image"),
        )
        self.assertEqual(
            placeholder._usl_documents_archive_eligibility(),
            (False, "inline_or_placeholder_image"),
        )
        self.assertEqual(evidence._usl_documents_archive_eligibility(), (True, False))

    def test_one_archive_document_links_to_multiple_records(self):
        document = self._document(101, checksum="a" * 64)
        first = document.link_to_record("res.partner", self.partner_a.id)
        second = document.link_to_record("res.partner", self.partner_b.id)

        self.assertEqual(document.link_count, 2)
        self.assertEqual(first.document_id, second.document_id)
        first.unlink()
        self.assertTrue(document.exists())
        self.assertEqual(document.link_ids, second)

    def test_company_neutral_record_uses_document_legal_company(self):
        self.manager.write({"company_ids": [Command.link(self.company_b.id)]})
        shared_partner = self.env["res.partner"].create({
            "name": "Shared archive correspondent",
            "company_id": False,
        })
        manager_env = self.env(
            user=self.manager,
            context={
                **self.env.context,
                "allowed_company_ids": [self.company_a.id, self.company_b.id],
            },
        )
        document = self._document(307, company_id=self.company_b.id).with_env(
            manager_env,
        )

        link = document.link_to_record("res.partner", shared_partner.id)

        self.assertEqual(link.company_id, self.company_b)
        self.assertEqual(link.document_id.company_id, self.company_b)

    def test_unchanged_linked_access_does_not_resynchronize_paperless(self):
        paperless_id = max(
            self.env["usl.document"].sudo().search([]).mapped("paperless_id") or [0],
        ) + 1000
        document = self._document(
            paperless_id,
            access_scope="linked_record",
            permitted_user_ids=[Command.set(self.user.ids)],
        )
        document.with_context(
            usl_documents_defer_access_sync=True,
        ).link_to_record("res.partner", self.partner_a.id)
        document._recompute_linked_record_access(sync_permissions=False)
        document.sudo().with_context(
            usl_documents_cache_write=True,
        ).write({"permission_sync_state": "synchronized"})

        with patch.object(UslDocument, "action_sync_permissions") as synchronize:
            document._recompute_linked_record_access(sync_permissions=True)

        synchronize.assert_not_called()

    def test_added_date_prefers_attributed_submission_history(self):
        document = self._document(
            100,
            paperless_created="2026-08-04 12:00:00",
            submitted_at="2025-12-06 13:05:28",
            original_created_at="2025-11-04 09:30:00",
        )
        self.assertEqual(
            document.archive_added_at,
            fields.Datetime.to_datetime("2025-11-04 09:30:00"),
        )
        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"original_created_at": False, "submitted_at": False},
        )
        self.assertEqual(
            document.archive_added_at,
            fields.Datetime.to_datetime("2026-08-04 12:00:00"),
        )

    def test_document_detail_never_exposes_legacy_migration_fields(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "usl_documents.paperless_custom_fields",
            """[
                {"id": 7, "name": "Purchase order", "data_type": "string"},
                {"id": 8, "name": "Legacy Odoo folder paths", "data_type": "string"}
            ]""",
        )
        document = self._document(
            1001,
            custom_fields_json="""[
                {"field": 7, "value": "PO-2026-42"},
                {"field": 8, "value": "Finance / Purchases"},
                {"field": 999, "value": "orphaned migration value"}
            ]""",
        )

        self.assertEqual(
            document.document_detail(document.id)["custom_fields"],
            [{
                "id": 7,
                "name": "Purchase order",
                "data_type": "string",
                "value": "PO-2026-42",
            }],
        )

    def test_business_relationship_pins_the_current_file_version(self):
        document = self._document(401)
        document._synchronize_versions(
            [
                {"id": 12, "version_label": "Current replacement"},
                {"id": 11, "is_root": True},
            ],
        )
        link = document.link_to_record("res.partner", self.partner_a.id)
        self.assertEqual(link.version_id, "12")
        document._synchronize_versions(
            [
                {"id": 13, "version_label": "Later replacement"},
                {"id": 12, "version_label": "Current replacement"},
                {"id": 11, "is_root": True},
            ],
        )
        self.assertEqual(link.version_id, "12")
        detail = document.document_detail(document.id)
        self.assertEqual(detail["links"][0]["version_label"], "Current replacement")

    def test_reconciliation_pins_legacy_relationship_to_received_original(self):
        document = self._document(403)
        link = self.env["usl.document.link"].sudo().create(
            {
                "document_id": document.id,
                "res_model": "res.partner",
                "res_id": self.partner_a.id,
                "record_name": self.partner_a.display_name,
                "company_id": self.company_a.id,
                "linked_by_id": self.env.user.id,
            },
        )
        document._synchronize_versions(
            [
                {"id": 17, "version_label": "Current replacement"},
                {"id": 16, "is_root": True},
            ],
        )
        self.assertEqual(link.version_id, "16")

    def test_document_detail_reports_archive_outage_without_hiding_cached_context(self):
        document = self._document(402, name="Cached supplier evidence")
        with patch.object(
            PaperlessClient,
            "compatibility",
            side_effect=PaperlessUnavailable("Archive offline"),
        ):
            detail = document.document_detail(document.id, check_archive=True)

        self.assertFalse(detail["archive_available"])
        self.assertEqual(detail["name"], "Cached supplier evidence")

    def test_document_detail_surfaces_unapplied_paperless_suggestions(self):
        existing = self._tag(501, "Existing")
        suggested = self._tag(502, "Payroll")
        correspondent = self._correspondent(503, "TESE")
        document_type = self._document_type(504, "Payslip")
        document = self._document(
            405,
            document_date="2026-08-01",
            tag_ids=[Command.set(existing.ids)],
        )
        payload = {
            "tags": [501, 502, 999999],
            "correspondents": [503],
            "document_types": [504],
            "dates": ["2026-08-01", "2026-08-31", "not-a-date"],
        }
        with (
            patch.object(PaperlessClient, "compatibility"),
            patch.object(
                PaperlessClient,
                "get_document_suggestions",
                return_value=payload,
            ),
        ):
            suggestions = document.document_detail(
                document.id,
                check_archive=True,
            )["paperless_suggestions"]

        self.assertEqual(
            suggestions,
            [
                {
                    "kind": "document_type",
                    "field": "document_type_id",
                    "record_id": document_type.id,
                    "label": "Payslip",
                },
                {
                    "kind": "correspondent",
                    "field": "correspondent_id",
                    "record_id": correspondent.id,
                    "label": "TESE",
                },
                {
                    "kind": "tag",
                    "field": "tag_ids",
                    "record_id": suggested.id,
                    "label": "Payroll",
                    "rule": True,
                },
                {
                    "kind": "date",
                    "field": "document_date",
                    "value": "2026-08-31",
                    "label": "2026-08-31",
                },
            ],
        )

    def test_optional_tag_scores_only_reach_accessible_proposals_and_never_apply(self):
        tag = self._tag(505, "Synthetic classifier proposal", matching_algorithm="6")
        rule = self._tag(506, "Synthetic matching rule", matching_algorithm="1")
        document = self._document(497)
        payload = {
            "tags": [505, 506, 999999],
            "tag_scores": {"505": 0.81, "506": True, "999999": 0.99},
        }
        with (
            patch.object(PaperlessClient, "compatibility"),
            patch.object(PaperlessClient, "get_document_suggestions", return_value=payload) as read,
        ):
            proposals = document.document_detail(
                document.id, check_archive=True, include_tag_scores=True,
            )["paperless_suggestions"]
            read.assert_called_once_with(document.paperless_id, include_tag_scores=True)
            self.assertEqual(
                {item["record_id"]: item.get("classifier_score") for item in proposals},
                {tag.id: 0.81, rule.id: None},
            )
            ordinary = document.document_detail(document.id, check_archive=True)["paperless_suggestions"]
            read.assert_called_with(document.paperless_id, include_tag_scores=False)
            self.assertEqual(
                {item["record_id"]: item["rule"] for item in ordinary},
                {tag.id: False, rule.id: True},
            )
            self.assertEqual(
                {item["record_id"]: item.get("classifier_score") for item in ordinary},
                {tag.id: 0.81, rule.id: None},
            )
            payload.pop("tag_scores")
            compatible = document.document_detail(
                document.id, check_archive=True, include_tag_scores=True,
            )["paperless_suggestions"]
            self.assertEqual(
                [{key: value for key, value in item.items() if key != "classifier_score"} for item in ordinary],
                compatible,
            )
        self.assertFalse(document.tag_ids)

    def test_classifier_rule_is_optional_and_uses_the_tag_editors_rights(self):
        tag = self._tag(19001, "Concert programmes", matching_algorithm="6")
        with (
            patch.object(PaperlessClient, "tag_score_rule", return_value={"minimum_score": None}) as read,
            patch.object(PaperlessClient, "set_tag_score_rule") as save,
        ):
            action = tag.with_user(self.user).action_review_classifier_rule()
            wizard = self.env[action["res_model"]].with_user(self.user).browse(action["res_id"])
            self.assertFalse(wizard.use_score)
            self.assertFalse(wizard.minimum_score)
            save.assert_not_called()
            wizard.write({"use_score": True, "minimum_score": "101"})
            with self.assertRaises(ValidationError):
                wizard.action_save()
            save.assert_not_called()
            wizard.minimum_score = "87"
            wizard.action_save()
            save.assert_called_once_with(19001, 87)
            wizard.use_score = False
            wizard.action_save()
            self.assertEqual(save.call_args.args, (19001, None))
            with self.assertRaises(AccessError):
                tag.with_user(self.accountant).action_review_classifier_rule()
            read.assert_called_once_with(19001)

    def test_classifier_history_and_batch_obey_current_document_scope(self):
        batch = "6229df3b-d21a-4b06-bd44-c1fc58b4ffa9"
        document = self._document(19101, name="Concert")
        hidden = self._document(19102, company_id=self.company_b.id)
        other = self._document(19103)
        tag = self._tag(19104, "Music", matching_algorithm="6")
        event = {"tag_id": tag.paperless_id, "batch": batch, "score": .91, "minimum_score": 86,
                 "status": "applied", "created": "2026-02-12T12:00:00Z"}
        events = {"events": [event, {**event, "tag_id": 19800}]}
        run = {"events": [
            {"document_id": document.paperless_id, "tag_id": tag.paperless_id},
            {"document_id": hidden.paperless_id, "tag_id": tag.paperless_id},
            {"document_id": other.paperless_id, "tag_id": 19800},
        ]}
        with (
            patch.object(PaperlessClient, "tag_decisions", return_value=events) as history,
            patch.object(PaperlessClient, "tag_batch_documents", return_value=run) as list_batch,
            patch.object(PaperlessClient, "undo_tag_decisions") as undo,
        ):
            actor = document.with_user(self.user)
            self.assertEqual([row["tag"] for row in actor.classifier_tag_history()], [tag.name])
            self.assertEqual(actor.classifier_batch_documents(batch), [
                {"id": document.id, "name": document.display_name, "tags": [tag.display_name]},
            ])
            self.assertEqual(actor.classifier_batch_documents("never-visible"), [])
            list_batch.assert_called_once()
            history.reset_mock()
            with self.assertRaises(AccessError):
                hidden.with_user(self.user).classifier_tag_history()
            history.assert_not_called()
            with self.assertRaises(AccessError):
                hidden.with_user(self.user).undo_classifier_batch(batch)
            with self.assertRaises(ValidationError):
                actor.undo_classifier_batch("invalid")
            undo.assert_not_called()
        with patch.object(PaperlessClient, "tag_decisions", side_effect=PaperlessNotFound("missing endpoint")):
            with self.assertRaisesRegex(ValidationError, "archive needs to be upgraded"):
                document.with_user(self.user).classifier_tag_history()

    def test_suggestion_outage_does_not_hide_available_archive(self):
        document = self._document(406)
        with (
            patch.object(PaperlessClient, "compatibility"),
            patch.object(
                PaperlessClient,
                "get_document_suggestions",
                side_effect=PaperlessUnavailable("Classifier unavailable"),
            ),
        ):
            detail = document.document_detail(document.id, check_archive=True)
            scored = document.document_detail(document.id, check_archive=True, include_tag_scores=True)

        self.assertTrue(detail["archive_available"])
        self.assertEqual(detail["paperless_suggestions"], [])
        self.assertTrue(scored["archive_available"])
        self.assertEqual(scored["paperless_suggestions"], [])

    def test_duplicate_checksum_reuses_archive_without_upload(self):
        content = b"identical supplier evidence"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        existing = self._document(
            102,
            checksum=checksum,
            metadata_hash=self._archive_metadata_hash(self.partner_a),
        )
        operation_count = self.env["usl.document.operation"].search_count([])
        result = (
            self.env["usl.document"]
            .with_user(self.user)
            .upload_from_odoo(
                "supplier.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
                res_model="res.partner",
                res_id=self.partner_a.id,
                company_id=self.company_a.id,
            )
        )
        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(result["document_id"], existing.id)
        self.assertIn(existing.name, result["message"])
        self.assertEqual(existing.link_count, 1)
        self.assertEqual(
            self.env["usl.document"].search_count([("checksum", "=", checksum)]), 1,
        )
        self.assertEqual(
            self.env["usl.document.operation"].search_count([]), operation_count,
        )

    def test_duplicate_checksum_reuses_root_when_file_is_an_earlier_version(self):
        content = b"received supplier evidence"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        existing = self._document(139, checksum="f" * 64)
        self.env["usl.document.version"].create({
            "document_id": existing.id,
            "paperless_version_id": "received-139",
            "label": "Received original",
            "checksum": checksum,
            "metadata_hash": self._archive_metadata_hash(self.partner_a),
            "is_received_original": True,
        })

        with patch.object(PaperlessClient, "upload_multipart") as upload:
            result = (
                self.env["usl.document"]
                .with_user(self.user)
                .upload_from_odoo(
                    "supplier-original.pdf",
                    base64.b64encode(content).decode(),
                    "application/pdf",
                    res_model="res.partner",
                    res_id=self.partner_a.id,
                    company_id=self.company_a.id,
                )
            )

        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(result["document_id"], existing.id)
        self.assertEqual(existing.link_count, 1)
        self.assertEqual(existing.link_ids.version_id, "received-139")
        upload.assert_not_called()

    def test_same_content_and_project_metadata_links_across_tasks(self):
        project = self.env["project.project"].create({"name": "Composite identity"})
        first_task = self.env["project.task"].create(
            {"name": "First", "project_id": project.id},
        )
        second_task = self.env["project.task"].create(
            {"name": "Second", "project_id": project.id},
        )
        first_context = first_task._document_archive_context()
        second_context = second_task._document_archive_context()
        metadata_hash = self.env["usl.document"]._archive_metadata_hash(first_context)
        self.assertEqual(
            metadata_hash,
            self.env["usl.document"]._archive_metadata_hash(second_context),
        )
        promoted_context = {
            **first_context,
            "archive_mode": "on_request",
            "document_role": "library",
            "attachment_origin": "chatter",
            "policy_reason": "user_requested_library_copy",
        }
        self.assertEqual(
            metadata_hash,
            self.env["usl.document"]._archive_metadata_hash(promoted_context),
        )
        content = b"shared project evidence"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        existing = self._document(
            143,
            checksum=checksum,
            metadata_hash=metadata_hash,
        )

        with patch.object(PaperlessClient, "upload_multipart") as upload:
            result = self.env["usl.document"].with_user(self.user).upload_from_odoo(
                "shared.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
                res_model="project.task",
                res_id=second_task.id,
                company_id=self.company_a.id,
            )

        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(result["document_id"], existing.id)
        self.assertTrue(
            existing.link_ids.filtered(
                lambda link: (
                    link.res_model == "project.task" and link.res_id == second_task.id
                ),
            ),
        )
        upload.assert_not_called()

    def test_same_content_with_different_metadata_is_held(self):
        content = b"same bytes but different classification"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        internal_context = {
            "company_id": self.company_a.id,
            "confidentiality": "internal",
            "accounting_evidence": False,
            "access_scope": "company",
            "tags": [],
            "entity_tags": [],
            "document_type": False,
            "correspondent_partner_id": False,
            "document_date": False,
            "related_records": [],
        }
        existing = self._document(
            144,
            checksum=checksum,
            metadata_hash=self.env["usl.document"]._archive_metadata_hash(
                internal_context,
            ),
        )
        paperless = [
            self._paperless_v10_document(146, "a" * 64),
            self._paperless_v10_document(145, "b" * 64),
            self._paperless_v10_document(existing.paperless_id, checksum),
        ]
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(paperless),
            ),
            patch.object(
                PaperlessClient,
                "upload_multipart",
                return_value="task-separate-metadata",
            ) as upload,
        ):
            result = self.env["usl.document"].with_user(self.user).upload_from_odoo(
                "accounting.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
                company_id=self.company_a.id,
                confidentiality="accounting",
            )

        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(result["existing_document_id"], existing.id)
        operation = self.env["usl.document.operation"].browse(
            result["operation_id"],
        )
        self.assertNotEqual(operation.metadata_hash, existing.metadata_hash)
        upload.assert_not_called()

    def test_identical_file_only_in_paperless_is_not_archived_again(self):
        content = b"%PDF-1.4 synthetic supplier statement 2026-12"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        # Paperless lists newest first. The only copy of this file comes
        # third, and no Odoo document the user can see mirrors it.
        paperless = [
            self._paperless_v10_document(905, "a" * 64),
            self._paperless_v10_document(904, "b" * 64, later_checksums=("c" * 64,)),
            self._paperless_v10_document(903, checksum),
        ]
        documents = (
            self.env["usl.document"].with_user(self.user).with_context(lang="fr_FR")
        )
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(paperless),
            ),
            patch.object(
                PaperlessClient,
                "upload_multipart",
                return_value="task-second-copy",
            ) as upload,
        ):
            result = documents.upload_from_odoo(
                "releve-fournisseur.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
            )
            # The same file again, before an administrator has acted.
            retry = documents.upload_from_odoo(
                "releve-fournisseur.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
            )

        upload.assert_not_called()
        expected_message = (
            "Ce fichier n’a pas été archivé\u00a0: l’archive le contient déjà, "
            "dans un document que vous ne pouvez pas voir. Demandez à un "
            "administrateur de Documents de vous donner accès à ce document "
            "plutôt que d’importer ce fichier à nouveau."
        )
        self.assertEqual(
            {key: result[key] for key in ("state", "message", "status_label", "error")},
            {
                "state": "duplicate",
                "message": expected_message,
                "status_label": "Attention requise",
                "error": expected_message,
            },
        )
        self.assertEqual(retry["state"], "duplicate")
        operations = self.env["usl.document.operation"].with_user(self.user)
        held = operations.browse(retry["operation_id"])
        self.assertEqual(held.retry_of_id.id, result["operation_id"])
        self.assertFalse(held.sudo().document_id)
        self.assertEqual(
            [
                (item["id"], item["name"], item["error"])
                for item in operations.with_context(lang="fr_FR").workspace_failures()
            ],
            [(held.id, "releve-fournisseur.pdf", expected_message)],
        )

    def test_upload_held_from_a_record_is_not_a_failure_of_the_record(self):
        content = b"%PDF-1.4 synthetic file held from a contact"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        partner = self.partner_a
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(
                    [self._paperless_v10_document(911, checksum)],
                ),
            ),
            patch.object(
                PaperlessClient,
                "create_metadata",
                autospec=True,
                side_effect=self._remote_metadata_factory(),
            ),
            patch.object(PaperlessClient, "upload_multipart") as upload,
        ):
            result = (
                self.env["usl.document"]
                .with_user(self.user)
                .upload_from_odoo(
                    "held-from-contact.pdf",
                    base64.b64encode(content).decode(),
                    "application/pdf",
                    res_model=partner._name,
                    res_id=partner.id,
                )
            )

        upload.assert_not_called()
        held = self.env["usl.document.operation"].browse(result["operation_id"])
        self.assertEqual(
            (held.state, held.res_model, held.res_id),
            ("duplicate", partner._name, partner.id),
        )
        # Nobody but the uploader could clear a badge on the record, and
        # nothing is wrong with it: no reader of the record gets one.
        for reader in (self.user, self.manager):
            partner.invalidate_recordset()
            record = partner.with_user(reader)
            self.assertEqual(record.document_archive_failure_count, 0)
            self.assertEqual(record.document_archive_pending_count, 0)
        # The uploader still finds it, and can dismiss it, in Documents.
        operations = self.env["usl.document.operation"].with_user(self.user)
        self.assertIn(held.id, [item["id"] for item in operations.workspace_failures()])
        operations.browse(held.id).acknowledge()
        self.assertNotIn(
            held.id, [item["id"] for item in operations.workspace_failures()],
        )
        # A real failure on the same record still counts.
        held.sudo().copy({"state": "failed", "acknowledged": False})
        partner.invalidate_recordset()
        self.assertEqual(
            partner.with_user(self.user).document_archive_failure_count, 1,
        )

    def test_queued_attachment_waits_for_the_archive_sync(self):
        content = b"%PDF-1.4 synthetic attachment already in the archive"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        project = self.env["project.project"].create({"name": "Held attachments"})
        task = self.env["project.task"].create(
            {"name": "Held attachment", "project_id": project.id},
        )
        attachment = self.env["ir.attachment"].create(
            {
                "name": "held-attachment.pdf",
                "raw": content,
                "mimetype": "application/pdf",
                "res_model": task._name,
                "res_id": task.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(
                    [self._paperless_v10_document(912, checksum)],
                ),
            ),
            patch.object(
                PaperlessClient,
                "create_metadata",
                autospec=True,
                side_effect=self._remote_metadata_factory(),
            ),
            patch.object(
                PaperlessClient, "upload_multipart", return_value="task-after-sync",
            ) as upload,
        ):
            self.assertFalse(operation._process_native_attachment())
            upload.assert_not_called()
            self.assertEqual(operation.state, "pending")
            self.assertGreater(operation.next_attempt_at, fields.Datetime.now())
            self.assertIn("tries again automatically", operation.error_message)
            self.assertNotIn("administrator", operation.error_message)
            self.assertEqual(attachment.usl_documents_ledger_state, "pending")
            self.assertEqual(task.document_archive_failure_count, 0)
            self.assertEqual(task.document_archive_pending_count, 1)

            # The archive synchronization mirrors the copy, unclassified.
            mirrored = self._document(
                912,
                company_id=False,
                review_state="needs_attention",
                checksum=checksum,
            )
            operation.next_attempt_at = fields.Datetime.now()
            self.env["usl.document.operation"].cron_process_attachment_queue()

            # A person decides now; the file is never sent a second time.
            upload.assert_not_called()
            self.assertEqual(operation.state, "duplicate")
            operation.with_user(self.manager).action_attach_existing()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id, mirrored)
        self.assertEqual(mirrored.company_id, operation.company_id)
        self.assertFalse(operation.error_message)

    def test_elevated_upload_held_asks_to_try_again_after_the_sync(self):
        content = b"%PDF-1.4 synthetic generated file already in the archive"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(
                    [self._paperless_v10_document(913, checksum)],
                ),
            ),
            patch.object(PaperlessClient, "upload_multipart") as upload,
        ):
            result = (
                self.env["usl.document"]
                .sudo()
                .upload_from_odoo(
                    "generated.pdf",
                    base64.b64encode(content).decode(),
                    "application/pdf",
                    source="odoo_generated",
                )
            )
        upload.assert_not_called()
        self.assertEqual(result["state"], "duplicate")
        self.assertIn("Try again in a few minutes", result["message"])
        self.assertNotIn("administrator", result["message"])

    def _upload_file_held_by_other_company(self, uploader, allowed_companies):
        """Upload a file whose only Paperless copy is mirrored in company B.

        The uploader works for company A. Return the upload result, the
        ``upload_multipart`` mock and the message asking for access.
        """
        content = b"%PDF-1.4 synthetic statement held by another company"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        paperless = [
            self._paperless_v10_document(908, "a" * 64),
            self._paperless_v10_document(907, checksum),
        ]
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(paperless),
            ),
            patch.object(
                PaperlessClient,
                "upload_multipart",
                return_value="task-company-a-copy",
            ) as upload,
        ):
            result = (
                self.env["usl.document"]
                .with_user(uploader)
                .with_context(
                    lang="fr_FR",
                    allowed_company_ids=[company.id for company in allowed_companies],
                )
                .upload_from_odoo(
                    "releve-societe.pdf",
                    base64.b64encode(content).decode(),
                    "application/pdf",
                    company_id=self.company_a.id,
                )
            )
        return result, upload

    def test_copy_held_by_another_company_never_blocks_the_upload(self):
        both = mail_new_test_user(
            self.env,
            login="documents-two-companies",
            name="Documents Two Companies",
            company_id=self.company_a.id,
            company_ids=[Command.set((self.company_a | self.company_b).ids)],
            groups="usl_documents.group_documents_user",
        )
        self._document(907, company_id=self.company_b.id)
        cases = {
            # Belongs to company A only: company B's document is invisible.
            "single-company user": (self.user, self.company_a),
            # Belongs to both, company B switched off.
            "company B switched off": (both, self.company_a),
            # Belongs to both, company B switched on: the outcome is the same.
            "company B switched on": (both, self.company_a | self.company_b),
        }
        for label, (uploader, allowed) in cases.items():
            with self.subTest(label), self.env.cr.savepoint():
                result, upload = self._upload_file_held_by_other_company(
                    uploader, allowed,
                )
                # Company A's own copy is archived; the other company's
                # document is neither reused nor mentioned.
                self.assertEqual(result["state"], "processing")
                self.assertNotIn("administrateur", result["message"])
                upload.assert_called_once()
                operation = self.env["usl.document.operation"].browse(
                    result["operation_id"],
                )
                self.assertEqual(operation.company_id, self.company_a)
                self.assertFalse(operation.document_id)
                # Each case starts without an upload in progress.
                operation.sudo().unlink()

    def _upload_with_document_date(self, document_date):
        content = b"synthetic document date payload"
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient,
                "upload_multipart",
                return_value="task-document-date",
            ),
        ):
            result = self.env["usl.document"].with_user(self.user).upload_from_odoo(
                "dated.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
                company_id=self.company_a.id,
                document_date=document_date,
            )
        operation = self.env["usl.document.operation"].browse(result["operation_id"])
        return operation.context_json.get("document_date")

    def test_upload_accepts_iso_string_document_date(self):
        # JSON-RPC callers (the Documents MCP) can only send a string.
        self.assertEqual(self._upload_with_document_date("2026-12-03"), "2026-12-03")

    def test_upload_accepts_date_object_document_date(self):
        self.assertEqual(
            self._upload_with_document_date(date(2026, 12, 3)),
            "2026-12-03",
        )

    def test_upload_rejects_unparseable_document_date_readably(self):
        with self.assertRaisesRegex(ValidationError, "YYYY-MM-DD"):
            self._upload_with_document_date("not-a-date")

    def test_duplicate_context_uses_strictest_confidentiality_without_review_error(self):
        accounting_document = self._document(
            140,
            confidentiality="accounting",
            accounting_evidence=True,
            access_scope="linked_record",
        )
        accounting_document._apply_archive_context(
            {
                "company_id": self.company_a.id,
                "confidentiality": "internal",
                "accounting_evidence": False,
                "access_scope": "company",
                "related_records": [],
            },
        )
        self.assertEqual(accounting_document.confidentiality, "accounting")
        self.assertTrue(accounting_document.accounting_evidence)
        self.assertEqual(accounting_document.access_scope, "linked_record")
        self.assertEqual(accounting_document.review_state, "classified")
        self.assertFalse(accounting_document.last_error)

        hr_document = self._document(
            141,
            confidentiality="hr",
            access_scope="linked_record",
        )
        hr_document._apply_archive_context(
            {
                "company_id": self.company_a.id,
                "confidentiality": "accounting",
                "accounting_evidence": True,
                "access_scope": "linked_record",
                "related_records": [],
            },
        )
        self.assertEqual(hr_document.confidentiality, "hr")
        self.assertTrue(hr_document.accounting_evidence)
        self.assertEqual(hr_document.review_state, "classified")
        self.assertFalse(hr_document.last_error)

    def test_portal_submitter_never_receives_documents_access(self):
        portal_user = mail_new_test_user(
            self.env,
            login="documents-portal-submitter",
            name="Documents Portal Submitter",
            groups="base.group_portal",
        )
        document = self._document(142, access_scope="linked_record")

        document._apply_archive_context(
            {
                "company_id": self.company_a.id,
                "confidentiality": "internal",
                "accounting_evidence": False,
                "access_scope": "linked_record",
                "related_records": [
                    {"model": "res.partner", "id": portal_user.partner_id.id},
                ],
            },
            submitted_by=portal_user,
        )

        self.assertEqual(document.link_ids.linked_by_id, portal_user)
        self.assertNotIn(portal_user, document.permitted_user_ids)
        with self.assertRaises(AccessError):
            document.with_user(portal_user).check_access("read")

    def _verified_mapping(self, values):
        return (
            self.env["usl.paperless.user.mapping"]
            .sudo()
            .with_context(usl_documents_mapping_no_sync=True)
            .create(values)
        )

    def _enable_pocket_provider(self):
        provider = self.env.ref("usl_pocketid.provider_pocketid")
        provider._usl_pocketid_environment_write(
            {
                "enabled": True,
                "client_id": "odoo-documents-client",
                "auth_endpoint": "https://identity.example.test/authorize",
                "token_endpoint": "https://identity.example.test/token",
                "jwks_uri": "https://identity.example.test/jwks",
                "usl_oidc_issuer": "https://identity.example.test",
                "usl_public_base_url": "https://odoo.example.test",
                "usl_required_group": "documents-users",
            },
        )
        return provider

    def _pocket_identity(self, user=None, subject="documents-user-subject"):
        user = user or self.user
        provider = self._enable_pocket_provider()
        user.sudo().with_context(
            usl_documents_user_access_no_sync=True,
        ).write(
            {
                "usl_identity_classification": "active",
                "usl_pocketid_access": True,
            },
        )
        return self.env["usl.oidc.identity"].create(
            {
                "provider_id": provider.id,
                "issuer": provider.usl_oidc_issuer,
                "subject": subject,
                "user_id": user.id,
            },
        )

    def test_duplicate_in_trash_requires_restore_instead_of_new_binary(self):
        content = b"trashed supplier evidence"
        checksum = __import__("hashlib").sha256(content).hexdigest()
        self._document(
            140,
            checksum=checksum,
            metadata_hash=self._archive_metadata_hash(self.partner_a),
            availability_state="trashed",
        )
        with (
            patch.object(PaperlessClient, "upload_multipart") as upload,
            self.assertRaisesRegex(UserError, "already in Trash"),
        ):
            self.env["usl.document"].with_user(self.user).upload_from_odoo(
                "supplier-in-trash.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
                res_model="res.partner",
                res_id=self.partner_a.id,
                company_id=self.company_a.id,
            )
        upload.assert_not_called()

    def test_unfiltered_remote_checksum_response_does_not_false_duplicate(self):
        content = b"genuinely new evidence"
        # A server that honours no checksum filter answers with unrelated
        # documents. Only an exact checksum match may stop the upload.
        paperless = [
            self._paperless_v10_document(999, "e" * 64, later_checksums=("f" * 64,)),
        ]
        with (
            patch.object(
                PaperlessClient,
                "_request",
                autospec=True,
                side_effect=self._paperless_351_document_list(
                    paperless,
                    ignore_filters=True,
                ),
            ),
            patch.object(
                PaperlessClient, "upload_multipart", return_value="task-new",
            ) as upload,
        ):
            result = self.env["usl.document"].upload_from_odoo(
                "new.pdf",
                base64.b64encode(content).decode(),
                "application/pdf",
                confidentiality="accounting",
            )
        self.assertEqual(result["state"], "processing")
        self.assertEqual(
            self.env["usl.document.operation"].browse(
                result["operation_id"],
            ).confidentiality,
            "accounting",
        )
        upload.assert_called_once()

    def test_upload_applies_archive_metadata_during_ingestion(self):
        document_type = self._document_type(41, "Signing history")
        tag = self._tag(52, "Odoo Online (External)")
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient, "upload_multipart", return_value="task-metadata",
            ) as upload,
        ):
            self.env["usl.document"].upload_from_odoo(
                "history.pdf",
                base64.b64encode(b"history").decode(),
                "application/pdf",
                document_date=fields.Date.to_date("2026-02-11"),
                document_type_id=document_type.id,
                tag_ids=tag.ids,
            )

        self.assertEqual(upload.call_args.kwargs["created"], "2026-02-11")
        self.assertEqual(upload.call_args.kwargs["document_type_id"], 41)
        self.assertEqual(upload.call_args.kwargs["tag_ids"], [52])

    def _linked_hr_document(self, record, paperless_id=1207):
        document = self._document(
            paperless_id,
            name="Restricted staff file",
            confidentiality="hr",
            access_scope="linked_record",
            checksum="c" * 64,
        )
        self.env["usl.document.version"].sudo().create(
            {
                "document_id": document.id,
                "paperless_version_id": str(paperless_id),
                "label": "Restricted version",
                "is_current": True,
            },
        )
        document.link_to_record(record._name, record.id)
        self.env.flush_all()
        self.env.invalidate_all()
        return document

    def _assert_not_listed(self, document, record, user):
        documents = self.env["usl.document"].with_user(user)
        with self.subTest("documents"):
            self.assertFalse(documents.search([("id", "=", document.id)]))
            self.assertFalse(documents.search_count([("name", "=", document.name)]))
        with self.subTest("versions"):
            self.assertFalse(
                self.env["usl.document.version"].with_user(user).search(
                    [("document_id", "=", document.id)],
                ),
            )
        with self.subTest("workspace"):
            workspace = documents.workspace_data(workspace="all")
            self.assertNotIn(
                document.id, [item["id"] for item in workspace["documents"]],
            )
        with self.subTest("search of Home and of the connector"), patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [{"id": document.paperless_id, "rank": 1}],
                "truncated": False,
            },
        ):
            found = documents.mcp_search("Restricted staff", mode="exact")
            self.assertNotIn(document.id, [item["id"] for item in found["results"]])
        with self.subTest("detail"), self.assertRaises(AccessError):
            documents.browse(document.id).document_detail(document.id)
        if record.with_user(user).has_access("read"):
            with self.subTest("counter"):
                self.assertEqual(
                    record.with_user(user).archived_document_count, 0,
                )

    def test_hr_document_of_an_employee_needs_the_hr_archive_role(self):
        employee = self.env["hr.employee"].create(
            {"name": "Synthetic employee", "company_id": self.company_a.id},
        )
        document = self._linked_hr_document(employee)
        self.assertNotIn(self.user, document.permitted_user_ids)
        self._assert_not_listed(document, employee, self.user)

    def test_hr_document_of_a_readable_record_needs_the_hr_archive_role(self):
        document = self._linked_hr_document(self.partner_a)
        self.assertTrue(self.partner_a.with_user(self.user).has_access("read"))
        self._assert_not_listed(document, self.partner_a, self.user)

        self.user.group_ids += self.env.ref("usl_documents.group_documents_hr")
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertTrue(document.with_user(self.user).has_access("read"))
        self.assertEqual(
            self.partner_a.with_user(self.user).archived_document_count, 1,
        )

    def test_upgrade_sends_the_readers_of_hr_documents_again(self):
        self._verified_mapping([
            {
                "user_id": self.user.id,
                "paperless_user_id": 21,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
            {
                "user_id": self.manager.id,
                "paperless_user_id": 22,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        ])
        with patch.object(
            PaperlessClient, "set_document_permissions", return_value={},
        ):
            restricted = self._linked_hr_document(self.partner_a)
            ordinary = self._document(1208, access_scope="linked_record")
            ordinary.link_to_record("res.partner", self.partner_a.id)
            (restricted | ordinary).with_user(self.manager).action_sync_permissions()
        rule = self.env.ref("usl_documents.rule_document_user_policy")
        installed = rule.domain_force
        rule.domain_force = installed.replace(
            "('confidentiality', '!=', 'hr')", "(1, '=', 1)",
        )
        self.assertTrue(restricted.with_user(self.user).has_access("read"))

        path = (
            f"{get_module_path('usl_documents')}/migrations/saas~19.3.1.12.0/"
            "end-restricted-linked-readers.py"
        )
        load_script(path, "restricted_linked_readers_test").migrate(self.env.cr, "")

        self.env.invalidate_all()
        self.assertEqual("".join(rule.domain_force.split()), "".join(installed.split()))
        self.assertFalse(restricted.with_user(self.user).has_access("read"))
        self.assertTrue(ordinary.with_user(self.user).has_access("read"))
        self.assertEqual(ordinary.permission_sync_state, "synchronized")
        with patch.object(
            PaperlessClient, "set_document_permissions", return_value={},
        ) as sync:
            self.env["usl.document"].with_user(
                self.manager,
            )._retry_failed_permission_syncs()
        sync.assert_called_once_with(
            restricted.paperless_id, view_users=[22], change_users=[22],
        )
        self.assertEqual(restricted.permission_sync_state, "synchronized")

    def test_a_module_load_keeps_the_readers_of_a_later_module(self):
        documents = self._document(1209, access_scope="linked_record") | (
            self._document(
                1210, access_scope="linked_record", availability_state="trashed",
            )
        )
        project = self.env["project.project"].create({"name": "Later module"})
        for document in documents:
            self.env["usl.document.link"].sudo().create(
                {
                    "document_id": document.id,
                    "res_model": "project.project",
                    "res_id": project.id,
                    "record_name": project.name,
                    "company_id": self.company_a.id,
                },
            )
        documents._recompute_linked_record_access()
        readers = [set(document.permitted_user_ids.ids) for document in documents]
        self.assertTrue(all(readers))

        registry = self.env.registry
        with (
            patch.object(registry, "loaded", False),
            patch.dict(registry.models),
        ):
            del registry.models["project.project"]
            documents._recompute_linked_record_access()
        self.assertEqual(
            [set(document.permitted_user_ids.ids) for document in documents], readers,
        )

        # The access is set again when every module is loaded.
        documents.with_context(
            usl_documents_policy_write=True, skip_permission_invalidation=True,
        ).sudo().write({"permitted_user_ids": [Command.clear()]})
        self.env["usl.document"]._register_hook()
        self.assertEqual(
            [set(document.permitted_user_ids.ids) for document in documents], readers,
        )

    def test_company_and_accountant_permissions_do_not_leak_metadata(self):
        internal = self._document(103)
        evidence = self._document(
            104, confidentiality="accounting", accounting_evidence=True,
        )
        restricted = self._document(105, company_id=self.company_b.id)
        hr_document = self._document(106, confidentiality="hr")

        user_documents = self.env["usl.document"].with_user(self.user).search([])
        self.assertIn(internal, user_documents)
        self.assertIn(evidence, user_documents)
        self.assertNotIn(restricted, user_documents)
        self.assertNotIn(hr_document, user_documents)

        accountant_documents = (
            self.env["usl.document"].with_user(self.accountant).search([])
        )
        self.assertEqual(accountant_documents, evidence)
        with self.assertRaises(AccessError):
            internal.with_user(self.accountant).check_access("read")

        internal_link = internal.link_to_record("res.partner", self.partner_a.id)
        evidence_link = evidence.link_to_record("res.partner", self.partner_b.id)
        with self.assertRaises(AccessError):
            self.env["usl.document.link"].with_user(self.accountant).search([])
        accountant_detail = evidence.with_user(self.accountant).document_detail(
            evidence.id,
        )
        self.assertEqual(
            [item["id"] for item in accountant_detail["links"]],
            [evidence_link.id],
        )
        with self.assertRaises(AccessError):
            evidence.with_user(self.accountant).link_to_record(
                "res.partner",
                self.partner_a.id,
            )
        with self.assertRaises(AccessError):
            evidence.with_user(self.accountant).unlink_from_record(
                "res.partner",
                self.partner_b.id,
            )
        self.assertNotEqual(internal_link, evidence_link)

    def test_link_preview_shows_readable_facts_and_open_returns_the_native_action(self):
        document = self._document(1421)
        self.partner_a.city = "Lyon"
        link = document.link_to_record("res.partner", self.partner_a.id)
        doc = document.with_user(self.user)
        snapshot = doc.action_open_linked_record(link.id, preview=True)
        self.assertEqual(snapshot["name"], self.partner_a.display_name)
        self.assertIn({"label": "City", "value": "Lyon"}, snapshot["fields"])
        self.assertNotIn("type", snapshot)
        action = doc.action_open_linked_record(link.id)
        self.assertEqual(action["type"], "ir.actions.act_window")
        self.assertEqual(action["res_model"], "res.partner")
        self.assertEqual(action["res_id"], self.partner_a.id)
        self.assertNotIn("fields", action)

    def test_linked_record_metadata_is_hidden_without_target_record_access(self):
        document = self._document(1420)
        employee = self.env["hr.employee"].create(
            {"name": "Restricted Employee", "company_id": self.company_a.id},
        )
        link = document.link_to_record("hr.employee", employee.id)
        with self.assertRaises(AccessError):
            document.with_user(self.user).action_open_linked_record(link.id, preview=True)

        detail = document.with_user(self.user).document_detail(document.id)
        workspace = self.env["usl.document"].with_user(self.user).workspace_data(
            workspace="all",
        )

        self.assertFalse(detail["links"])
        self.assertEqual(detail["link_count"], 0)
        self.assertNotIn(
            f"hr.employee:{employee.id}",
            [item["key"] for item in workspace["link_facets"]],
        )
        self.assertNotIn(
            document,
            self.env["usl.document"].with_user(self.user).search(
                [("has_linked_record", "=", True)],
            ),
        )
        self.assertIn(
            document,
            self.env["usl.document"].with_user(self.user).search(
                [("has_linked_record", "=", False)],
            ),
        )

    def test_cross_company_relationship_is_rejected(self):
        document = self._document(107, company_id=self.company_a.id)
        partner = self.env["res.partner"].create({
            "name": "Restricted target",
            "company_id": self.company_b.id,
        })
        with self.assertRaises(ValidationError):
            document.link_to_record("res.partner", partner.id)

    def test_manager_changes_company_with_active_company_and_permission_refresh(self):
        self.manager.write({"company_ids": [Command.link(self.company_b.id)]})
        document = self._document(1407, company_id=self.company_a.id)
        manager_document = document.with_user(self.manager).with_context(
            allowed_company_ids=[self.company_a.id, self.company_b.id],
        )

        manager_detail = manager_document.document_detail(document.id)
        user_detail = document.with_user(self.user).document_detail(document.id)
        self.assertTrue(manager_detail["can_change_company"])
        self.assertFalse(user_detail["can_change_company"])
        with self.assertRaises(AccessError):
            document.with_user(self.user).set_company(self.company_a.id)
        with self.assertRaisesRegex(AccessError, "company switcher"):
            document.with_user(self.manager).with_context(
                allowed_company_ids=[self.company_a.id],
            ).set_company(self.company_b.id)

        with patch.object(
            UslDocument,
            "action_sync_permissions",
            return_value=True,
        ) as sync_permissions:
            detail = manager_document.set_company(self.company_b.id)

        self.assertEqual(document.company_id, self.company_b)
        self.assertEqual(detail["company_id"], self.company_b.id)
        self.assertEqual(document.permission_sync_state, "pending")
        sync_permissions.assert_called_once()

    def test_review_completion_is_available_in_detail_and_fails_closed(self):
        no_company = self._document(
            1409,
            company_id=False,
            review_state="needs_attention",
        )
        no_company_detail = no_company.with_user(self.manager).document_detail(
            no_company.id,
        )
        self.assertFalse(no_company_detail["can_mark_reviewed"])
        self.assertIn("legal company", no_company_detail["review_blocker"])
        with self.assertRaisesRegex(ValidationError, "legal company"):
            no_company.with_user(self.manager).action_mark_reviewed()

        ready = self._document(1410, review_state="needs_attention")
        self.assertTrue(
            ready.with_user(self.manager).document_detail(ready.id)[
                "can_mark_reviewed"
            ],
        )
        self.assertFalse(
            ready.with_user(self.user).document_detail(ready.id)[
                "can_mark_reviewed"
            ],
        )
        with self.assertRaisesRegex(AccessError, "Documents administrators"):
            ready.with_user(self.user).action_mark_reviewed()

        unsafe_access = self._document(
            1411,
            review_state="needs_attention",
            permission_sync_state="failed",
        )
        unsafe_detail = unsafe_access.with_user(self.manager).document_detail(
            unsafe_access.id,
        )
        self.assertFalse(unsafe_detail["can_mark_reviewed"])
        self.assertIn("archive access", unsafe_detail["review_blocker"])
        with self.assertRaisesRegex(UserError, "archive access"):
            unsafe_access.with_user(self.manager).action_mark_reviewed()

        detail = ready.with_user(self.manager).action_mark_reviewed()
        self.assertEqual(ready.review_state, "reviewed")
        self.assertEqual(detail["review_state"], "reviewed")
        self.assertFalse(detail["can_mark_reviewed"])

    def test_authoritative_links_do_not_duplicate_business_review(self):
        tag = self._tag(14101, "Accounting")
        authoritative = self._document(
            14102,
            review_state="needs_attention",
            tag_ids=[Command.set(tag.ids)],
        )
        authoritative.link_to_record(
            "res.partner",
            self.partner_a.id,
            archive_mode="mandatory",
            policy_role="evidence",
            attachment_origin="direct_record",
            policy_reason="authoritative_test_evidence",
        )
        manual = self._document(
            14103,
            review_state="needs_attention",
            tag_ids=[Command.set(tag.ids)],
        )
        manual.link_to_record("res.partner", self.partner_a.id)

        self.env["usl.document"].reconcile_linked_classification(limit=0)

        self.assertEqual(authoritative.review_state, "reviewed")
        self.assertEqual(manual.review_state, "classified")

    def test_manual_needs_attention_survives_link_reconciliation(self):
        tag = self._tag(14105, "Accounting evidence")
        document = self._document(
            14106,
            review_state="needs_attention",
            tag_ids=[Command.set(tag.ids)],
        )
        document.link_to_record(
            "res.partner",
            self.partner_a.id,
            archive_mode="mandatory",
            policy_role="evidence",
            attachment_origin="direct_record",
            policy_reason="authoritative_test_evidence",
        )
        self.assertEqual(document.review_state, "reviewed")
        self.assertFalse(document.manual_review_hold)

        # A reviewer can reopen an automatically reviewed document.
        document.with_user(self.manager).write(
            {"review_state": "needs_attention"},
        )
        self.assertTrue(document.manual_review_hold)

        self.env["usl.document"].reconcile_linked_classification(limit=0)
        self.assertEqual(document.review_state, "needs_attention")

        # The Paperless cache refresh must not erase a reviewer exception.
        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"name": "Synced archive title"},
        )
        self.env["usl.document"].reconcile_linked_classification(limit=0)
        self.assertEqual(document.review_state, "needs_attention")
        self.assertTrue(document.manual_review_hold)

        document.with_user(self.manager).action_mark_reviewed()
        self.assertEqual(document.review_state, "reviewed")
        self.assertFalse(document.manual_review_hold)

    def test_service_reviewed_write_clears_manual_review_hold(self):
        document = self._document(14107, review_state="reviewed")
        document.with_user(self.manager).write(
            {"review_state": "needs_attention"},
        )
        self.assertTrue(document.manual_review_hold)

        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"review_state": "reviewed"},
        )
        self.assertEqual(document.review_state, "reviewed")
        self.assertFalse(document.manual_review_hold)

    def test_company_change_cannot_conflict_with_an_active_business_link(self):
        self.manager.write({"company_ids": [Command.link(self.company_b.id)]})
        document = self._document(1408, company_id=self.company_a.id)
        document.link_to_record("res.partner", self.partner_a.id)
        manager_document = document.with_user(self.manager).with_context(
            allowed_company_ids=[self.company_a.id, self.company_b.id],
        )

        with self.assertRaisesRegex(
            ValidationError,
            "Remove links to records from another company",
        ):
            manager_document.set_company(self.company_b.id)

        self.assertEqual(document.company_id, self.company_a)

    def test_incremental_sync_is_idempotent_and_preserves_relationships(self):
        payload = {
            "count": 1,
            "next": None,
            "results": [{
                "id": 108,
                "title": "Externally ingested contract",
                "created": "2026-07-28",
                "added": "2026-07-28T10:00:00Z",
                "modified": "2026-07-28T10:05:00Z",
                "checksum": "b" * 64,
                "original_file_name": "contract.pdf",
                "mime_type": "application/pdf",
                "tags": [],
                "custom_fields": [],
                "versions": [{"id": 1, "version_label": "Received original"}],
            }],
        }
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
            patch.object(PaperlessClient, "list_documents", return_value=payload),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
        ):
            first = (
                self.env["usl.document"]
                .with_user(self.manager)
                .sync_from_paperless()
            )
            document = self.env["usl.document"].search(
                [("paperless_id", "=", 108)],
            )
            document.link_to_record("res.partner", self.partner_a.id)
            second = (
                self.env["usl.document"]
                .with_user(self.manager)
                .sync_from_paperless()
            )
        self.assertEqual(first["synchronized"], 1)
        self.assertEqual(second["synchronized"], 1)
        self.assertEqual(
            self.env["usl.document"].search_count([("paperless_id", "=", 108)]), 1,
        )
        self.assertEqual(document.link_count, 1)
        self.assertEqual(document.review_state, "classified")
        self.assertEqual(document.company_id, self.company_a)

    def test_full_sync_does_not_rewrite_synchronized_permissions(self):
        document = self._document(
            1840,
            name="Already synchronized evidence",
            permission_sync_state="synchronized",
        )
        payload = {
            "count": 1,
            "next": None,
            "results": [
                {
                    "id": 1840,
                    "title": document.name,
                    "created": "2026-07-28",
                    "added": "2026-07-28T10:00:00Z",
                    "modified": "2026-07-28T10:05:00Z",
                    "checksum": "c" * 64,
                    "original_file_name": "evidence.pdf",
                    "mime_type": "application/pdf",
                    "tags": [],
                    "custom_fields": [],
                    "versions": [],
                },
            ],
        }
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(PaperlessClient, "list_documents", return_value=payload),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
            patch.object(
                PaperlessClient,
                "set_document_permissions",
            ) as sync_permissions,
        ):
            self.env["usl.document"].with_user(self.manager).sync_from_paperless(
                full=True,
            )

        self.assertEqual(document.permission_sync_state, "synchronized")
        sync_permissions.assert_not_called()

    def test_sync_cron_preserves_its_authorized_system_identity(self):
        root = self.env.ref("base.user_root")
        manager_group = self.env.ref("usl_documents.group_documents_manager")
        self.env.ref("base.user_admin").write(
            {"group_ids": [Command.unlink(manager_group.id)]},
        )
        payload = {"count": 0, "next": None, "results": []}

        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(PaperlessClient, "list_documents", return_value=payload),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
        ):
            result = (
                self.env["usl.document"]
                .with_user(root)
                .cron_sync_from_paperless()
            )

        self.assertEqual(result["synchronized"], 0)
        with self.assertRaisesRegex(AccessError, "Documents administrators"):
            self.env["usl.document"].with_user(self.user).cron_sync_from_paperless()

    def test_full_sync_confirms_recent_odoo_upload_before_marking_it_missing(self):
        document = self._document(
            178,
            name="Just archived filing",
            checksum="a" * 64,
            source="odoo_attachment",
        )
        direct_payload = {
            "id": 178,
            "title": "Just archived filing",
            "checksum": "a" * 64,
            "modified": "2026-08-04T07:00:00Z",
            "tags": [],
            "versions": [{"id": 1, "checksum": "a" * 64}],
        }
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(
                PaperlessClient,
                "list_documents",
                return_value={"next": None, "results": []},
            ),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
            patch.object(
                PaperlessClient,
                "get_document",
                return_value=direct_payload,
            ) as get_document,
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            self.env["usl.document"].with_user(self.manager).sync_from_paperless(
                full=True,
            )

        get_document.assert_called_once_with(178)
        self.assertEqual(document.availability_state, "available")
        self.assertFalse(document.last_error)

    def test_full_sync_marks_odoo_upload_missing_after_direct_404(self):
        document = self._document(177, source="odoo_upload")
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(
                PaperlessClient,
                "list_documents",
                return_value={"next": None, "results": []},
            ),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
            patch.object(
                PaperlessClient,
                "get_document",
                side_effect=PaperlessNotFound("Gone"),
            ),
        ):
            self.env["usl.document"].with_user(self.manager).sync_from_paperless(
                full=True,
            )

        self.assertEqual(document.availability_state, "missing")

    def test_sync_hydrates_integer_paperless_metadata_identifiers(self):
        payload = {
            "count": 1,
            "next": None,
            "results": [{
                "id": 179,
                "title": "Typed supplier invoice",
                "correspondent": 7,
                "document_type": 9,
                "tags": [11, 12],
                "modified": "2026-07-29T10:00:00Z",
                "versions": [],
            }],
        }
        catalog = {
            "correspondents": {7: "Example Supplier"},
            "document_types": {9: "Invoice"},
            "tags": {11: "Accounting", 12: "Reviewed"},
        }
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(PaperlessClient, "list_documents", return_value=payload),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
            patch.object(
                PaperlessClient, "metadata_catalog", return_value=catalog,
            ) as metadata_catalog,
        ):
            self.env["usl.document"].with_user(self.manager).sync_from_paperless()
        document = self.env["usl.document"].search(
            [("paperless_id", "=", 179)],
        )
        self.assertEqual(document.correspondent_name, "Example Supplier")
        self.assertEqual(document.document_type_name, "Invoice")
        metadata_catalog.assert_called_once()

    def test_supported_paperless_metadata_write_contract(self):
        client = PaperlessClient(self.env)
        client.owner_user_id = 3
        with patch.object(
            client,
            "_request",
            side_effect=[
                ({"results": []}, {}),
                ({"id": 9, "name": "Contract"}, {}),
                ({"id": 179, "document_type": 9}, {}),
            ],
        ) as request:
            document_type = client.ensure_document_type("Contract")
            result = client.update_document_metadata(
                179, {"document_type": document_type["id"]},
            )
        self.assertEqual(document_type["id"], 9)
        self.assertEqual(result["document_type"], 9)
        self.assertEqual(
            request.call_args_list[1].args[:2],
            ("POST", "/api/document_types/"),
        )
        self.assertEqual(
            request.call_args_list[2].args[:2], ("PATCH", "/api/documents/179/"),
        )

    def test_catalog_sync_preserves_stable_ids_hierarchy_and_relations(self):
        client = PaperlessClient(self.env)
        client.owner_user_id = 3
        payloads = [
            {
                "id": 301,
                "name": "Finance",
                "owner": 3,
                "color": "#112233",
                "text_color": "#ffffff",
                "matching_algorithm": 6,
                "document_count": 2,
                "parent": None,
            },
            {
                "id": 302,
                "name": "Banking",
                "owner": None,
                "color": "#445566",
                "text_color": "#ffffff",
                "matching_algorithm": 3,
                "match": "bank statement",
                "document_count": 1,
                "parent": 301,
            },
        ]
        migrated_parent = {**payloads[0], "owner": None}
        with (
            patch.object(client, "list_metadata", return_value=payloads),
            patch.object(
                client,
                "update_metadata",
                return_value=migrated_parent,
            ) as update_metadata,
        ):
            self.env["usl.paperless.tag"].synchronize_catalog(client=client)
        update_metadata.assert_called_once_with("tags", 301, {"owner": None})
        parent = self.env["usl.paperless.tag"].search(
            [("paperless_id", "=", 301)],
        )
        child = self.env["usl.paperless.tag"].search(
            [("paperless_id", "=", 302)],
        )
        self.assertEqual(child.parent_id, parent)
        self.assertEqual(child.matching_algorithm, "3")
        self.assertEqual(child.match, "bank statement")

        values = self.env["usl.document"]._paperless_values(
            {
                "id": 303,
                "title": "Bank statement",
                "tags": [302],
                "versions": [],
            },
        )
        document = self.env["usl.document"].create(
            {
                **values,
                "company_id": self.company_a.id,
                "review_state": "classified",
            },
        )
        self.assertEqual(document.tag_ids, child)

    def test_tag_catalog_sync_uses_one_consistent_remote_snapshot(self):
        payloads = [
            {
                "id": 307,
                "name": "Parent",
                "owner": None,
                "matching_algorithm": 6,
                "document_count": 1,
                "parent": None,
            },
            {
                "id": 308,
                "name": "Child",
                "owner": None,
                "matching_algorithm": 6,
                "document_count": 1,
                "parent": 307,
            },
        ]
        client = PaperlessClient(self.env)
        client.owner_user_id = 3
        with patch.object(
            client,
            "list_metadata",
            side_effect=[payloads, payloads[:1]],
        ) as list_metadata:
            count = self.env["usl.paperless.tag"].synchronize_catalog(client=client)

        self.assertEqual(count, 2)
        self.assertEqual(list_metadata.call_count, 1)
        parent = self.env["usl.paperless.tag"].search(
            [("paperless_id", "=", 307)],
        )
        child = self.env["usl.paperless.tag"].search(
            [("paperless_id", "=", 308)],
        )
        self.assertTrue(parent.active)
        self.assertTrue(child.active)
        self.assertEqual(child.parent_id, parent)

    def test_catalog_sync_reactivates_cached_identity_after_archive_reset(self):
        tag = self.env["usl.paperless.tag"].sudo().with_context(
            usl_documents_cache_write=True,
        ).create(
            {
                "name": "Previous archive tag",
                "paperless_id": 305,
                "active": False,
            },
        )
        payload = {
            "id": 305,
            "name": "Current archive tag",
            "owner": None,
            "matching_algorithm": 6,
            "document_count": 1,
        }
        client = PaperlessClient(self.env)
        client.owner_user_id = 3
        with patch.object(client, "list_metadata", return_value=[payload]):
            count = self.env["usl.paperless.tag"].synchronize_catalog(client=client)

        self.assertEqual(count, 1)
        self.assertTrue(tag.active)
        self.assertEqual(tag.name, "Current archive tag")
        self.assertEqual(
            self.env["usl.paperless.tag"].with_context(active_test=False).search_count(
                [("paperless_id", "=", 305)],
            ),
            1,
        )

    def test_metadata_create_adopts_recycled_identity_after_archive_reset(self):
        previous = self.env["usl.paperless.tag"].sudo().with_context(
            usl_documents_cache_write=True,
        ).create(
            {
                "name": "Previous contextual tag",
                "paperless_id": 306,
                "active": False,
            },
        )
        response = {
            "id": 306,
            "name": "Accounting",
            "owner": None,
            "matching_algorithm": 6,
            "document_count": 0,
        }
        with patch.object(PaperlessClient, "create_metadata", return_value=response):
            current = self.env["usl.paperless.tag"].create(
                {"name": "Accounting", "matching_algorithm": "6"},
            )

        self.assertEqual(current, previous)
        self.assertTrue(current.active)
        self.assertEqual(current.name, "Accounting")
        self.assertEqual(
            self.env["usl.paperless.tag"].with_context(active_test=False).search_count(
                [("paperless_id", "=", 306)],
            ),
            1,
        )

    def test_document_users_manage_metadata_but_cannot_delete_it(self):
        response = {
            "id": 304,
            "name": "Contracts",
            "color": "#775599",
            "text_color": "#ffffff",
            "matching_algorithm": 6,
            "document_count": 0,
        }
        with patch.object(
            PaperlessClient, "create_metadata", return_value=response,
        ) as create_metadata:
            tag = self.env["usl.paperless.tag"].with_user(self.user).create(
                {
                    "name": "Contracts",
                    "color": "#775599",
                    "matching_algorithm": "6",
                },
            )
        create_metadata.assert_called_once()
        self.assertIsNone(create_metadata.call_args.args[1]["owner"])
        self.assertEqual(create_metadata.call_args.args[1]["match"], "")
        self.assertEqual(tag.paperless_id, 304)
        with patch.object(
            PaperlessClient,
            "update_metadata",
            return_value={**response, "name": "Contracts & legal"},
        ):
            tag.with_user(self.user).write({"name": "Contracts & legal"})
        self.assertEqual(tag.name, "Contracts & legal")
        with self.assertRaises(AccessError):
            tag.with_user(self.user).unlink()
        with patch.object(PaperlessClient, "delete_metadata", return_value={}):
            tag.with_user(self.manager).unlink()

    def test_metadata_create_retry_adopts_committed_shared_paperless_item(self):
        remote = {
            "id": 9199,
            "name": "Retry-safe tag",
            "owner": None,
            "match": "",
            "matching_algorithm": 0,
        }
        with (
            patch.object(
                PaperlessClient,
                "create_metadata",
                side_effect=PaperlessError("already exists"),
            ),
            patch.object(
                PaperlessClient,
                "list_metadata",
                return_value=[remote],
            ),
        ):
            tag = self.env["usl.paperless.tag"].with_user(self.user).create(
                {"name": "Retry-safe tag"},
            )
        self.assertEqual(tag.paperless_id, 9199)
        self.assertEqual(tag.name, "Retry-safe tag")

    def test_metadata_create_normalizes_empty_match_and_compiles_rule_lines(self):
        correspondent_response = {
            "id": 1304,
            "name": "Test Correspondent",
            "match": "",
            "matching_algorithm": 0,
        }
        with patch.object(
            PaperlessClient,
            "create_metadata",
            return_value=correspondent_response,
        ) as create_metadata:
            self.env["usl.paperless.correspondent"].with_user(self.user).create(
                {"name": "Test Correspondent"},
            )
        payload = create_metadata.call_args.args[1]
        self.assertEqual(payload["match"], "")
        self.assertNotIn(False, payload.values())

        tag_response = {
            "id": 1305,
            "name": "Tax evidence",
            "match": '"tax return" VAT',
            "matching_algorithm": 1,
            "color": "#225588",
        }
        with patch.object(
            PaperlessClient,
            "create_metadata",
            return_value=tag_response,
        ) as create_tag:
            tag = self.env["usl.paperless.tag"].with_user(self.user).create(
                {
                    "name": "Tax evidence",
                    "matching_algorithm": "1",
                    "rule_lines": "tax return\nVAT",
                },
            )
        self.assertEqual(
            create_tag.call_args.args[1]["match"],
            '"tax return" VAT',
        )
        self.assertEqual(tag.rule_lines, "tax return\nVAT")

    def test_metadata_count_and_open_action_only_use_accessible_documents(self):
        tag = self._tag(1306, "Daily shortcut")
        self._document(1307, tag_ids=[Command.set(tag.ids)])
        self._document(
            1308,
            company_id=self.company_b.id,
            tag_ids=[Command.set(tag.ids)],
        )
        restricted_tag = tag.with_user(self.user)
        self.assertEqual(restricted_tag.accessible_document_count, 1)
        action = restricted_tag.action_open_documents()
        self.assertEqual(action["params"]["initial_workspace"], "all")
        self.assertEqual(
            action["context"]["search_default_tag_ids"],
            tag.ids,
        )

    def test_tag_count_matches_archive_search_not_home_subset(self):
        tag = self._tag(1310, "Payroll")
        self._document(
            1311,
            intake_role="library",
            original_created_at="2025-01-01 10:00:00",
            tag_ids=[Command.set(tag.ids)],
        )
        self._document(
            1312,
            intake_role="library",
            original_created_at=fields.Datetime.now(),
            tag_ids=[Command.set(tag.ids)],
        )
        user_tag = tag.with_user(self.user)

        self.assertEqual(user_tag.accessible_document_count, 2)
        archive = self.env["usl.document"].with_user(self.user).workspace_data(
            workspace="archive_search",
            search_domain=[["tag_ids", "in", tag.ids]],
            include_workspace_metadata=False,
        )
        home = self.env["usl.document"].with_user(self.user).workspace_data(
            workspace="home",
            search_domain=[["tag_ids", "in", tag.ids]],
            include_workspace_metadata=False,
        )

        self.assertEqual(archive["count"], user_tag.accessible_document_count)
        self.assertEqual(home["count"], 1)

    def test_document_metadata_updates_paperless_then_refreshes_cache(self):
        tag = self._tag(305, "Reviewed")
        correspondent = self._correspondent(306, "Example Supplier")
        document_type = self._document_type(307, "Supplier invoice")
        document = self._document(308)
        refreshed = {
            "id": 308,
            "title": "July supplier invoice",
            "created": "2026-07-01",
            "correspondent": 306,
            "document_type": 307,
            "tags": [305],
            "versions": [],
        }
        with (
            patch.object(
                PaperlessClient, "update_document_metadata", return_value=refreshed,
            ) as update,
            patch.object(PaperlessClient, "get_document", return_value=refreshed),
        ):
            document.with_user(self.user).update_archive_metadata(
                {
                    "name": "July supplier invoice",
                    "document_date": "2026-07-01",
                    "correspondent_id": correspondent.id,
                    "document_type_id": document_type.id,
                    "tag_ids": [tag.id],
                },
            )
        update.assert_called_once_with(
            308,
            {
                "title": "July supplier invoice",
                "created": "2026-07-01",
                "correspondent": 306,
                "document_type": 307,
                "tags": [305],
            },
        )
        self.assertEqual(document.name, "July supplier invoice")
        self.assertEqual(document.correspondent_id, correspondent)
        self.assertEqual(document.document_type_id, document_type)
        self.assertEqual(document.tag_ids, tag)

    def test_document_metadata_failure_keeps_authoritative_cached_value(self):
        document = self._document(2308, name="Original title")
        with (
            patch.object(
                PaperlessClient,
                "update_document_metadata",
                side_effect=PaperlessUnavailable("Archive offline"),
            ),
            self.assertRaises(PaperlessUnavailable),
        ):
            document.with_user(self.user).update_archive_metadata(
                {"name": "Title that was not saved"},
            )
        self.assertEqual(document.name, "Original title")

    def test_unchanged_document_metadata_does_not_rewrite_paperless(self):
        tag = self._tag(2309, "Reviewed")
        correspondent = self._correspondent(2310, "Example Supplier")
        document_type = self._document_type(2311, "Supplier invoice")
        document = self._document(
            2312,
            name="July supplier invoice",
            document_date="2026-07-01",
            correspondent_id=correspondent.id,
            document_type_id=document_type.id,
            tag_ids=[Command.set(tag.ids)],
        )
        with (
            patch.object(PaperlessClient, "update_document_metadata") as update,
            patch.object(PaperlessClient, "get_document") as refresh,
        ):
            document.with_user(self.user).update_archive_metadata(
                {
                    "name": "July supplier invoice",
                    "document_date": "2026-07-01",
                    "correspondent_id": correspondent.id,
                    "document_type_id": document_type.id,
                    "tag_ids": [tag.id],
                },
            )
        update.assert_not_called()
        refresh.assert_not_called()

    def test_smart_views_and_advanced_filters_use_stable_metadata_ids(self):
        banking = self._tag(309, "Banking")
        supplier = self._correspondent(310, "Example Bank")
        statement = self._document_type(311, "Statement")
        matching = self._document(
            312,
            name="July statement",
            tag_ids=[Command.set(banking.ids)],
            correspondent_id=supplier.id,
            correspondent_name=supplier.name,
            document_type_id=statement.id,
            document_type_name=statement.name,
            document_date="2026-07-15",
            source="paperless",
        )
        self._document(313, name="Other document")
        view = self.env.ref("usl_documents.smart_view_banking")
        view.with_context(usl_documents_archive_view_sync=True).write(
            {"tag_ids": [Command.set(banking.ids)]},
        )

        result = self.env["usl.document"].workspace_data(
            workspace="banking",
            tag_ids=[banking.id],
            correspondent_id=supplier.id,
            document_type_id=statement.id,
            date_from="2026-07-01",
            date_to="2026-07-31",
            source="paperless",
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["documents"][0]["id"], matching.id)
        banking.with_context(usl_documents_cache_write=True).write(
            {"name": "Bank records"},
        )
        renamed = self.env["usl.document"].workspace_data(workspace="banking")
        self.assertEqual(renamed["count"], 1)
        self.assertEqual(view.tag_ids.paperless_id, 309)

    def test_smart_view_created_from_configuration_is_shared_and_visible(self):
        tag = self._tag(1314, "Executive review")
        view = (
            self.env["usl.document.smart.view"]
            .with_user(self.manager)
            .with_context(default_scope="shared")
            .create(
                {
                    "name": "Executive documents",
                    "system_rule": "metadata",
                    "tag_ids": [Command.set(tag.ids)],
                },
            )
        )

        self.assertEqual(view.scope, "shared")
        self.assertFalse(view.user_id)
        self.assertTrue(view.key.startswith("view_"))
        workspace = (
            self.env["usl.document"]
            .with_user(self.user)
            .workspace_data(workspace=view.key)
        )
        self.assertIn(
            view.key,
            [item["key"] for item in workspace["smart_views"]],
        )
        action = view.with_user(self.manager).action_open_documents()
        self.assertEqual(action["params"]["initial_workspace"], view.key)

        personal = self.env["usl.document.smart.view"].with_user(self.user).create(
            {"name": "Private documents"},
        )
        self.assertEqual(personal.scope, "personal")
        self.assertEqual(personal.user_id, self.user)
        self.assertFalse(personal.key)

    def test_personal_saved_view_is_private_and_replays_filters(self):
        tag = self._tag(314, "Tax")
        matching = self._document(
            315,
            name="Tax package",
            tag_ids=[Command.set(tag.ids)],
        )
        view_values = (
            self.env["usl.document.smart.view"]
            .with_user(self.user)
            .save_personal_view("My tax files", {"tag_ids": [tag.id]})
        )
        result = (
            self.env["usl.document"]
            .with_user(self.user)
            .workspace_data(workspace=view_values["key"])
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["documents"][0]["id"], matching.id)
        personal = self.env["usl.document.smart.view"].browse(view_values["id"])
        self.assertEqual(personal.user_id, self.user)
        self.assertNotIn(
            personal,
            self.env["usl.document.smart.view"].with_user(self.accountant).search([]),
        )

    def test_correspondent_contact_mapping_is_optional_and_does_not_link(self):
        correspondent = self._correspondent(330, "Archive Supplier")
        document = self._document(
            331,
            correspondent_id=correspondent.id,
            correspondent_name=correspondent.name,
        )
        with patch.object(PaperlessClient, "update_metadata") as update_metadata:
            correspondent.with_user(self.user).write(
                {"partner_id": self.partner_a.id},
            )
        update_metadata.assert_not_called()
        self.assertEqual(correspondent.partner_id, self.partner_a)
        self.assertFalse(document.link_ids)
        values = self.env["usl.document"]._workspace_document_values(document)
        self.assertEqual(values["correspondent"], self.partner_a.display_name)
        self.assertEqual(
            values["correspondent_archive_name"], "Archive Supplier",
        )

    def test_workspace_hides_inaccessible_correspondent_contact_mapping(self):
        restricted_user = mail_new_test_user(
            self.env,
            login="documents-restricted-workspace",
            name="Documents Restricted Workspace User",
            company_id=self.company_b.id,
            company_ids=[Command.set(self.company_b.ids)],
            groups="usl_documents.group_documents_user",
        )
        correspondent = self._correspondent(
            337,
            "Archive-only safe name",
            partner_id=self.partner_a.id,
        )
        document = self._document(
            338,
            company_id=self.company_b.id,
            correspondent_id=correspondent.id,
            correspondent_name=correspondent.name,
        )

        result = (
            self.env["usl.document"]
            .with_user(restricted_user)
            .workspace_data(workspace="all")
        )

        self.assertEqual(result["count"], 1)
        self.assertEqual(result["documents"][0]["id"], document.id)
        self.assertEqual(
            result["documents"][0]["correspondent"],
            "Archive-only safe name",
        )
        self.assertFalse(result["documents"][0]["correspondent_partner_id"])
        catalog = next(
            item
            for item in result["correspondents"]
            if item["id"] == correspondent.id
        )
        self.assertEqual(catalog["name"], "Archive-only safe name")
        self.assertFalse(catalog["partner_id"])
        self.assertFalse(
            correspondent.with_user(restricted_user).partner_visible_id,
        )
        self.assertEqual(
            correspondent.with_user(self.user).partner_visible_id,
            self.partner_a,
        )
        with self.assertRaises(AccessError):
            correspondent.with_user(restricted_user).write(
                {"partner_visible_id": False},
            )
        self.assertEqual(correspondent.partner_id, self.partner_a)

    def test_visible_correspondent_contact_mapping_can_be_edited(self):
        correspondent = self._correspondent(339, "Visible Contact Mapping")

        correspondent.with_user(self.user).write(
            {"partner_visible_id": self.partner_a.id},
        )

        self.assertEqual(correspondent.partner_id, self.partner_a)
        self.assertEqual(
            correspondent.with_user(self.user).partner_visible_id,
            self.partner_a,
        )

    def test_create_correspondent_from_contact_reuses_then_creates_safely(self):
        exact = self._correspondent(1339, self.partner_a.display_name)
        first = (
            self.env["usl.paperless.correspondent"]
            .with_user(self.user)
            .create_from_partner(self.partner_a.id)
        )
        second = (
            self.env["usl.paperless.correspondent"]
            .with_user(self.user)
            .create_from_partner(self.partner_a.id)
        )
        self.assertEqual(first["id"], exact.id)
        self.assertEqual(second["id"], exact.id)
        self.assertEqual(exact.partner_id, self.partner_a)

        new_partner = self.env["res.partner"].create(
            {"name": "New archive correspondent"},
        )
        remote = {
            "id": 1340,
            "name": new_partner.display_name,
            "match": "",
            "matching_algorithm": 0,
            "owner": None,
        }
        with patch.object(
            PaperlessClient,
            "create_metadata",
            return_value=remote,
        ) as create_metadata:
            created = (
                self.env["usl.paperless.correspondent"]
                .with_user(self.user)
                .create_from_partner(new_partner.id)
            )
        correspondent = self.env["usl.paperless.correspondent"].browse(
            created["id"],
        )
        self.assertEqual(correspondent.partner_id, new_partner)
        self.assertEqual(correspondent.paperless_id, 1340)
        create_metadata.assert_called_once()

    def test_contact_documents_combine_mapping_and_explicit_links_without_duplicates(self):
        correspondent = self._correspondent(
            334,
            self.partner_a.name,
            partner_id=self.partner_a.id,
        )
        mapped = self._document(
            335,
            correspondent_id=correspondent.id,
            correspondent_name=correspondent.name,
        )
        explicitly_linked = self._document(336)
        explicitly_linked.link_to_record("res.partner", self.partner_a.id)
        self.partner_a.invalidate_recordset(["archived_document_count"])

        self.assertEqual(self.partner_a.archived_document_count, 2)
        action = self.partner_a.action_open_documents_workspace()
        self.assertTrue(action["params"]["linked_filter"])
        self.assertEqual(
            action["params"]["mapped_partner_id"], self.partner_a.id,
        )
        result = self.env["usl.document"].workspace_data(
            workspace="all",
            linked_model="res.partner",
            linked_id=self.partner_a.id,
            mapped_partner_id=self.partner_a.id,
        )
        self.assertEqual(
            {item["id"] for item in result["documents"]},
            {mapped.id, explicitly_linked.id},
        )

    def test_record_workspace_activates_its_authorized_company(self):
        self.manager.write({"company_ids": [Command.link(self.company_b.id)]})
        partner = self.env["res.partner"].create(
            {
                "name": "Company B document target",
                "company_id": self.company_b.id,
            },
        )
        record = partner.with_user(self.manager).with_context(
            allowed_company_ids=[self.company_a.id],
        )

        action = record.action_open_documents_workspace()

        self.assertEqual(
            action["context"]["allowed_company_ids"],
            [self.company_a.id, self.company_b.id],
        )
        self.assertEqual(action["params"]["res_model"], "res.partner")
        self.assertEqual(action["params"]["res_id"], partner.id)

    def test_documents_user_opens_the_workspace_from_a_record(self):
        """Opening Documents needs no right on the client action itself."""
        self.assertFalse(self.user.has_group("base.group_system"))
        document = self._document(339)
        document.link_to_record("res.partner", self.partner_a.id)

        action = self.partner_a.with_user(
            self.user,
        ).action_open_documents_workspace()

        self.assertEqual(action["type"], "ir.actions.client")
        self.assertEqual(action["tag"], "usl_documents.workspace")
        self.assertEqual(action["params"]["res_model"], "res.partner")
        self.assertEqual(action["params"]["res_id"], self.partner_a.id)
        self.assertEqual(
            action["context"]["allowed_company_ids"], self.company_a.ids,
        )

    def test_documents_user_lists_the_documents_of_a_contact(self):
        """The contact mapping filters the list without a right on the mapping."""
        mapped_correspondent = self._correspondent(
            91, "Mapped supplier", partner_id=self.partner_a.id,
        )
        other_correspondent = self._correspondent(
            92, "Other supplier", partner_id=self.partner_b.id,
        )
        unmapped_correspondent = self._correspondent(93, "Unmapped supplier")
        mapped = self._document(341, correspondent_id=mapped_correspondent.id)
        linked = self._document(342)
        linked.link_to_record("res.partner", self.partner_a.id)
        other = self._document(343, correspondent_id=other_correspondent.id)
        unmapped = self._document(344, correspondent_id=unmapped_correspondent.id)
        every = mapped | linked | other | unmapped
        documents = self.env["usl.document"].with_user(self.user)
        scope = ("id", "in", every.ids)

        # The two forms the Documents app sends from a contact.
        for filters in (
            {
                "linked_model": "res.partner",
                "linked_id": self.partner_a.id,
                "mapped_partner_id": self.partner_a.id,
            },
            {
                "search_domain": [
                    "|",
                    ("mapped_contact_id", "=", self.partner_a.id),
                    ("linked_record_ref", "=", f"res.partner:{self.partner_a.id}"),
                ],
            },
        ):
            with self.subTest(filters=sorted(filters)):
                result = documents.workspace_data(workspace="all", **filters)
                self.assertFalse(result.get("error"))
                self.assertEqual(
                    {item["id"] for item in result["documents"]},
                    {mapped.id, linked.id},
                )

        for linked_state, expected in (
            ("linked", {linked.id}),
            ("unlinked", {mapped.id, other.id, unmapped.id}),
        ):
            with self.subTest(linked_state=linked_state):
                result = documents.workspace_data(
                    workspace="all", linked_state=linked_state, search_domain=[scope],
                )
                self.assertEqual(
                    {item["id"] for item in result["documents"]}, expected,
                )

        for operator, value, expected in (
            ("=", self.partner_a.id, mapped),
            ("in", [self.partner_a.id, self.partner_b.id], mapped | other),
            ("!=", self.partner_a.id, linked | other | unmapped),
            ("=", False, linked | unmapped),
            ("!=", False, mapped | other),
        ):
            with self.subTest(operator=operator, value=value):
                for reader in (self.user, self.manager):
                    found = documents.with_user(reader).search(
                        [scope, ("mapped_contact_id", operator, value)],
                    )
                    self.assertEqual(set(found.ids), set(expected.ids))
        self.assertEqual(
            self.env["usl.paperless.correspondent"]
            .with_user(self.user)
            .search([("partner_visible_id", "=", self.partner_a.id)]),
            mapped_correspondent,
        )

        # A contact the user cannot read finds nothing, and says nothing.
        self.partner_b.company_id = self.company_b
        self.assertFalse(
            documents.search([("mapped_contact_id", "=", self.partner_b.id)]),
        )
        with self.assertRaises(AccessError):
            documents.workspace_data(
                workspace="all", mapped_partner_id=self.partner_b.id,
            )

    def test_archived_contact_keeps_its_mapped_documents(self):
        correspondent = self._correspondent(
            94, "Former supplier", partner_id=self.partner_a.id,
        )
        mapped = self._document(345, correspondent_id=correspondent.id)
        self.partner_a.active = False
        for reader in (self.user, self.manager):
            with self.subTest(reader=reader.login):
                result = (
                    self.env["usl.document"]
                    .with_user(reader)
                    .workspace_data(
                        workspace="all",
                        linked_model="res.partner",
                        linked_id=self.partner_a.id,
                        mapped_partner_id=self.partner_a.id,
                    )
                )
                self.assertFalse(result.get("error"))
                self.assertEqual(
                    [item["id"] for item in result["documents"]], mapped.ids,
                )

    def test_workspace_from_a_record_keeps_company_and_record_checks(self):
        foreign = self.env["res.partner"].create(
            {"name": "Company B only", "company_id": self.company_b.id},
        )
        with self.assertRaisesRegex(AccessError, "for this company"):
            foreign.with_user(self.user).action_open_documents_workspace()

        project = self.env["project.project"].create(
            {
                "name": "Followers only",
                "company_id": self.company_a.id,
                "privacy_visibility": "followers",
            },
        )
        self.assertFalse(project.with_user(self.user).has_access("read"))
        with self.assertRaises(AccessError):
            project.with_user(self.user).action_open_documents_workspace()

    def test_documents_user_opens_an_archived_attachment(self):
        """The attachment and its document stay the only access conditions."""
        self.assertFalse(self.user.has_group("base.group_system"))
        attachment = (
            self.env["ir.attachment"]
            .with_context(usl_documents_skip_attachment_queue=True)
            .create(
                {
                    "name": "archived-evidence.pdf",
                    "raw": b"%PDF-1.4 archived evidence",
                    "mimetype": "application/pdf",
                    "res_model": "res.partner",
                    "res_id": self.partner_a.id,
                },
            )
        )
        document = self._document(340)
        self.env["usl.document.operation"].sudo().create(
            {
                "name": attachment.name,
                "state": "archived",
                "checksum": "a" * 64,
                "company_id": self.company_a.id,
                "source_attachment_id": attachment.id,
                "source_attachment_checksum": attachment.checksum,
                "document_id": document.id,
            },
        )

        action = attachment.with_user(self.user).action_open_in_documents()

        self.assertEqual(action["tag"], "usl_documents.workspace")
        self.assertEqual(action["params"]["initial_document_id"], document.id)
        self.assertEqual(action["params"]["res_id"], self.partner_a.id)

        document.sudo().with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr"},
        )
        with self.assertRaises(AccessError):
            attachment.with_user(self.user).action_open_in_documents()

    def test_company_smart_button_and_linked_workspace_include_trash(self):
        available = self._document(337, name="Available company evidence")
        trashed = self._document(338, name="Company evidence in Trash")
        available.link_to_record("res.company", self.company_a.id)
        trashed.link_to_record("res.company", self.company_a.id)
        trashed.sudo().with_context(usl_documents_cache_write=True).write(
            {"availability_state": "trashed"},
        )
        self.company_a.invalidate_recordset(["archived_document_count"])

        self.assertEqual(self.company_a.archived_document_count, 2)
        result = self.env["usl.document"].workspace_data(
            workspace="all",
            search_domain=[
                ("linked_record_ref", "=", f"res.company:{self.company_a.id}"),
            ],
            linked_model="res.company",
            linked_id=self.company_a.id,
        )
        self.assertEqual(result["count"], 2)
        self.assertEqual(
            {item["id"] for item in result["documents"]},
            {available.id, trashed.id},
        )
        self.assertEqual(
            next(
                item["availability_state"]
                for item in result["documents"]
                if item["id"] == trashed.id
            ),
            "trashed",
        )

    def test_configurable_shortcut_uses_synced_metadata_without_rewriting_view(self):
        base_tag = self._tag(340, "Contracts")
        optional_tag = self._tag(341, "Board approved")
        view = self.env["usl.document.smart.view"].create(
            {
                "name": "Legal review",
                "scope": "shared",
                "system_rule": "metadata",
                "tag_ids": [Command.set(base_tag.ids)],
            },
        )
        native_filter = self.env["ir.filters"].create(
            {
                "name": "Board-approved documents",
                "model_id": "usl.document",
                "action_id": self.env.ref(
                    "usl_documents.action_documents_workspace",
                ).id,
                "domain": repr([("tag_ids", "in", optional_tag.ids)]),
                "context": "{}",
                "sort": "[]",
                "user_ids": [],
            },
        )
        shortcut = self.env["usl.document.quick.filter"].create(
            {
                "name": "Board-approved documents",
                "ir_filter_id": native_filter.id,
                "smart_view_ids": [Command.set(view.ids)],
            },
        )

        self.assertTrue(shortcut.key.startswith("shortcut_"))
        self.assertEqual(
            shortcut.workspace_values()["domain"],
            [("tag_ids", "in", optional_tag.ids)],
        )
        self.assertIn(shortcut, view.quick_filter_ids)
        self.assertEqual(
            view._paperless_filter_rules(),
            [{"rule_type": 6, "value": str(base_tag.paperless_id)}],
        )

    def test_starred_shortcut_is_permanent_and_first_in_every_workspace(self):
        for view in self.env["usl.document.smart.view"].accessible_views():
            shortcuts = view.workspace_values()["quick_filters"]
            self.assertTrue(shortcuts)
            self.assertEqual(shortcuts[0]["key"], "starred")
            self.assertEqual(shortcuts[0]["icon"], "fa-star")
            self.assertEqual(
                shortcuts[0]["domain"],
                [["is_starred", "=", True]],
            )

    def test_ready_for_review_shortcut_targets_classified_documents(self):
        shortcut = self.env.ref("usl_documents.quick_filter_needs_review")

        self.assertEqual(shortcut.name, "Ready for review")
        self.assertEqual(
            shortcut.with_context(lang="fr_FR").name,
            "Prêt pour vérification",
        )
        self.assertEqual(shortcut.icon, "fa-check-square-o")
        self.assertEqual(
            shortcut.workspace_values()["domain"],
            [("review_state", "=", "classified")],
        )

    def test_native_shortcut_capture_preserves_domain_grouping_order_and_permissions(self):
        view = self.env.ref("usl_documents.smart_view_accounting")
        values = {
            "domain": repr([("review_state", "=", "needs_attention")]),
            "context": {"group_by": ["company_id", "document_date:month"]},
            "sort": ["name", "document_date desc"],
        }
        shortcut_values = self.env["usl.document.quick.filter"].save_from_search(
            "Evidence to review",
            values,
            icon="fa-check-square-o",
            sequence=17,
            smart_view_ids=view.ids,
        )
        shortcut = self.env["usl.document.quick.filter"].browse(
            shortcut_values["id"],
        )
        self.assertEqual(shortcut.ir_filter_id.model_id, "usl.document")
        self.assertEqual(
            shortcut.ir_filter_id.action_id.id,
            self.env.ref("usl_documents.action_documents_workspace").id,
        )
        self.assertFalse(shortcut.ir_filter_id.user_ids)
        self.assertEqual(
            shortcut_values["domain"],
            [("review_state", "=", "needs_attention")],
        )
        self.assertEqual(
            shortcut_values["group_by"],
            ["company_id", "document_date:month"],
        )
        self.assertEqual(
            shortcut_values["order_by"],
            [
                {"name": "name", "asc": True},
                {"name": "document_date", "asc": False},
            ],
        )
        self.assertIn(shortcut, view.quick_filter_ids)
        with self.assertRaises(AccessError):
            self.env["usl.document.quick.filter"].with_user(
                self.user,
            ).save_from_search("Unsafe shared control", values)

    def test_shortcut_definition_is_created_and_edited_from_one_form(self):
        view = self.env.ref("usl_documents.smart_view_accounting")
        shortcut = self.env["usl.document.quick.filter"].create(
            {
                "name": "Current company review",
                "filter_domain": "[('submitted_by_id', '=', uid)]",
                "group_by_1": "company_id",
                "group_by_2": "document_date:month",
                "sort_by_1": "document_date",
                "sort_direction_1": "desc",
                "sort_by_2": "name",
                "sort_direction_2": "asc",
                "smart_view_ids": [Command.set(view.ids)],
            },
        )

        self.assertTrue(shortcut.ir_filter_id)
        self.assertTrue(shortcut.key.startswith("shortcut_"))
        self.assertEqual(shortcut.ir_filter_id.name, shortcut.name)
        self.assertEqual(
            shortcut.ir_filter_id.domain,
            "[('submitted_by_id', '=', uid)]",
        )
        self.assertEqual(
            shortcut._filter_group_by(),
            ["company_id", "document_date:month"],
        )
        self.assertEqual(
            shortcut._filter_order_by(),
            [
                {"name": "document_date", "asc": False},
                {"name": "name", "asc": True},
            ],
        )

        shortcut.write(
            {
                "name": "Unlinked by correspondent",
                "filter_domain": "[('has_linked_record', '=', False)]",
                "group_by_1": "correspondent_id",
                "group_by_2": False,
                "sort_by_1": "correspondent_id",
                "sort_direction_1": "asc",
                "sort_by_2": False,
            },
        )

        self.assertEqual(shortcut.ir_filter_id.name, shortcut.name)
        self.assertEqual(
            shortcut._filter_domain(),
            [("has_linked_record", "=", False)],
        )
        self.assertEqual(shortcut._filter_group_by(), ["correspondent_id"])
        self.assertEqual(
            shortcut._filter_order_by(),
            [{"name": "correspondent_id", "asc": True}],
        )
        with self.assertRaises(AccessError):
            shortcut.with_user(self.user).write({"group_by_1": "company_id"})

    def test_archive_native_saved_view_uses_stable_paperless_identity(self):
        tag = self._tag(332, "Contracts")
        view = self.env.ref("usl_documents.smart_view_contracts")
        view.with_context(usl_documents_archive_view_sync=True).write(
            {
                "archive_native": True,
                "paperless_id": 52,
                "tag_ids": [Command.set(tag.ids)],
            },
        )
        self.env["usl.document.smart.view"].search(
            [
                ("archive_native", "=", True),
                ("id", "!=", view.id),
            ],
        ).with_context(usl_documents_archive_view_sync=True).write(
            {"archive_native": False},
        )
        remote = {
            "id": 52,
            "name": "Signed agreements",
            "owner": 3,
            "filter_rules": [{"rule_type": 6, "value": "332"}],
        }
        client = PaperlessClient(self.env)
        client.owner_user_id = 3
        shared_remote = {**remote, "owner": None}
        with (
            patch.object(client, "list_saved_views", return_value=[remote]),
            patch.object(
                client,
                "update_saved_view",
                return_value=shared_remote,
            ) as update_saved_view,
        ):
            count = self.env["usl.document.smart.view"].synchronize_archive_views(
                client=client,
            )
        update_saved_view.assert_called_once_with(52, {"owner": None})
        self.assertEqual(count, 1)
        self.assertEqual(view.paperless_id, 52)
        self.assertEqual(view.name, "Signed agreements")
        self.assertEqual(view.tag_ids, tag)
        self.assertEqual(view.paperless_sync_state, "synchronized")

    def test_private_paperless_saved_view_is_not_imported_as_shared(self):
        client = PaperlessClient(self.env)
        client.owner_user_id = 3
        self.env["usl.document.smart.view"].search(
            [("archive_native", "=", True)],
        ).sudo().with_context(usl_documents_archive_view_sync=True).write(
            {"archive_native": False},
        )
        remote = {
            "id": 98,
            "name": "Archive administrator private view",
            "owner": 42,
            "filter_rules": [],
        }
        local = self.env["usl.document.smart.view"]
        with (
            patch.object(client, "list_saved_views", return_value=[remote]),
            patch.object(client, "create_saved_view") as create_saved_view,
        ):
            local.synchronize_archive_views(client=client)
        self.assertFalse(local.search([("paperless_id", "=", 98)]))
        create_saved_view.assert_not_called()

    def test_only_manager_can_reconcile_shared_paperless_saved_views(self):
        with self.assertRaises(AccessError):
            self.env["usl.document.smart.view"].with_user(
                self.user,
            ).synchronize_archive_views(client=PaperlessClient(self.env))

    def test_archive_sync_can_use_a_migration_scoped_client(self):
        client = MagicMock(spec=PaperlessClient)
        client.compatibility.return_value = {"ok": True}
        client.list_documents.return_value = {"next": None, "results": []}
        client.list_trashed_documents.return_value = []

        with (
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(
                UslDocument,
                "_paperless",
                side_effect=AssertionError("runtime client must not be used"),
            ),
        ):
            result = (
                self.env["usl.document"]
                .with_user(self.manager)
                .sync_from_paperless(full=True, client=client)
            )

        self.assertTrue(result["complete"])
        client.list_trashed_documents.assert_called_once_with()

    def test_trash_reconciliation_and_restore_preserve_identity_and_links(self):
        document = self._document(333, name="Signed contract")
        document.link_to_record("res.partner", self.partner_a.id)
        trash_payload = {
            "id": 333,
            "title": "Signed contract",
            "created": "2026-07-01",
            "modified": "2026-07-29T10:00:00Z",
            "tags": [],
            "versions": [{"id": 1, "version_label": "Received original"}],
        }
        empty_page = {"next": None, "results": []}
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(PaperlessClient, "list_documents", return_value=empty_page),
            patch.object(
                PaperlessClient,
                "list_trashed_documents",
                return_value=[trash_payload],
            ),
        ):
            result = (
                self.env["usl.document"]
                .with_user(self.manager)
                .sync_from_paperless(full=True)
            )
        self.assertEqual(result["trashed"], 1)
        self.assertEqual(document.availability_state, "trashed")
        self.assertEqual(document.permission_sync_state, "pending")
        self.assertEqual(
            self.env["usl.document"].workspace_data(workspace="all")["count"],
            0,
        )
        linked = self.env["usl.document"].workspace_data(
            workspace="all",
            linked_model="res.partner",
            linked_id=self.partner_a.id,
        )
        self.assertEqual(linked["documents"][0]["availability_state"], "trashed")
        detail = self.env["usl.document"].with_user(self.manager).document_detail(
            document.id,
        )
        self.assertFalse(detail["can_edit"])
        self.assertTrue(detail["can_restore"])
        with self.assertRaises(UserError):
            document.link_to_record("res.partner", self.partner_b.id)

        restored_payload = {**trash_payload, "modified": "2026-07-29T11:00:00Z"}
        with (
            patch.object(
                PaperlessClient,
                "restore_trashed_documents",
                return_value={"result": "OK", "doc_ids": [333]},
            ),
            patch.object(
                PaperlessClient, "get_document", return_value=restored_payload,
            ),
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            restored = document.restore_from_trash()
        self.assertEqual(restored["state"], "restored")
        self.assertIn("Signed contract", restored["message"])
        self.assertEqual(document.availability_state, "available")
        self.assertEqual(document.paperless_id, 333)
        self.assertEqual(document.link_count, 1)

    def test_direct_restore_clears_old_trash_attribution_before_retrash(self):
        document = self._document(343, name="Archive policy")
        document.with_context(usl_documents_cache_write=True).write(
            {
                "availability_state": "trashed",
                "trashed_at": "2026-07-29 09:00:00",
                "trashed_by_id": self.manager.id,
                "trashed_by_label": self.manager.display_name,
                "retention_until": "2026-08-28 09:00:00",
                "deletion_approved_by_id": self.manager.id,
                "deletion_approved_at": "2026-07-29 09:05:00",
                "deletion_reason": "Superseded",
            },
        )
        active_payload = {
            "id": 343,
            "title": "Archive policy",
            "created": "2026-07-01",
            "modified": "2026-07-29T10:00:00Z",
            "tags": [],
            "versions": [],
        }
        active_page = {"next": None, "results": [active_payload]}
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(PaperlessClient, "list_documents", return_value=active_page),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            self.env["usl.document"].with_user(self.manager).sync_from_paperless(
                full=True,
            )
        self.assertEqual(document.availability_state, "available")
        self.assertFalse(document.trashed_at)
        self.assertFalse(document.trashed_by_id)
        self.assertFalse(document.trashed_by_label)
        self.assertFalse(document.retention_until)
        self.assertFalse(document.deletion_approved_by_id)
        self.assertFalse(document.deletion_approved_at)
        self.assertFalse(document.deletion_reason)

        retrash_payload = {
            **active_payload,
            "deleted_at": "2026-07-29T11:00:00Z",
        }
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(
                PaperlessClient,
                "list_documents",
                return_value={"next": None, "results": []},
            ),
            patch.object(
                PaperlessClient,
                "list_trashed_documents",
                return_value=[retrash_payload],
            ),
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            self.env["usl.document"].with_user(self.manager).sync_from_paperless(
                full=True,
            )
        self.assertEqual(document.availability_state, "trashed")
        self.assertEqual(document.permission_sync_state, "pending")
        self.assertFalse(document.trashed_by_id)
        self.assertEqual(
            document.trashed_by_label,
            "Moved in Paperless (user not provided by its API)",
        )

    def test_interrupted_incremental_sync_resumes_from_saved_checkpoint(self):
        page_one = {
            "next": "http://paperless/api/documents/?page=2",
            "results": [
                {
                    "id": 180,
                    "title": "First page",
                    "modified": "2026-07-29T10:00:00Z",
                    "versions": [],
                },
            ],
        }
        page_two = {
            "next": None,
            "results": [
                {
                    "id": 181,
                    "title": "Second page",
                    "modified": "2026-07-29T10:01:00Z",
                    "versions": [],
                },
            ],
        }
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(
                PaperlessClient,
                "list_documents",
                side_effect=[page_one, page_two],
            ) as list_documents,
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
        ):
            previous_sync = (
                self.env["ir.config_parameter"]
                .sudo()
                .get_str("usl_documents.last_sync")
            )
            first = self.env["usl.document"].with_user(self.manager).sync_from_paperless(
                limit_pages=1,
            )
            self.assertFalse(first["complete"])
            self.assertEqual(
                self.env["ir.config_parameter"]
                .sudo()
                .get_str("usl_documents.sync_cursor_page"),
                "2",
            )
            self.assertEqual(
                self.env["ir.config_parameter"]
                .sudo()
                .get_str("usl_documents.last_sync"),
                previous_sync,
            )
            second = self.env["usl.document"].with_user(
                self.manager,
            ).sync_from_paperless(limit_pages=1)
        self.assertTrue(second["complete"])
        self.assertEqual(
            self.env["usl.document"].search_count(
                [("paperless_id", "in", [180, 181])],
            ),
            2,
        )
        self.assertEqual(list_documents.call_args_list[1].kwargs["page"], 2)
        self.assertEqual(
            list_documents.call_args_list[0].kwargs["modified_before"],
            list_documents.call_args_list[1].kwargs["modified_before"],
        )

    def test_search_uses_one_bounded_paperless_request_before_odoo_pagination(self):
        first = self._document(182, name="First OCR match")
        second = self._document(183, name="Second OCR match")
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [
                    {"id": first.paperless_id},
                    {"id": second.paperless_id},
                ],
                "truncated": False,
            },
        ) as search:
            result = self.env["usl.document"].workspace_data(
                query="OCR-only phrase", workspace="all", page=1, page_size=1,
            )
        self.assertEqual(result["count"], 2)
        self.assertEqual(len(result["documents"]), 1)
        self.assertEqual(
            [item["id"] for item in result["result_window"]],
            [second.id, first.id],
        )
        self.assertTrue(result["result_window_complete"])
        search.assert_called_once()
        self.assertEqual(search.call_args.kwargs["document_ids"], [182, 183])

    def test_trusted_linked_documents_are_classified_without_claiming_review(self):
        document_type = self._document_type(9182, "Linked evidence")
        document = self._document(
            9182,
            review_state="needs_attention",
            document_type_id=document_type.id,
        )
        self._verified_mapping(
            {
                "user_id": self.manager.id,
                "paperless_user_id": 99182,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        )
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            return_value={},
        ):
            document._apply_archive_context(
                {
                    "company_id": self.company_a.id,
                    "confidentiality": "internal",
                    "accounting_evidence": False,
                    "access_scope": "linked_record",
                    "attachment_origin": "backfill",
                    "policy_reason": "business_record_default",
                    "related_records": [
                        {"model": "res.partner", "id": self.partner_a.id},
                    ],
                },
                submitted_by=self.manager,
                access_user=self.env.ref("base.user_root"),
            )

        self.assertEqual(document.review_state, "classified")
        self.assertTrue(
            document.link_ids.filtered(
                lambda link: (
                    link.res_model == "res.partner"
                    and link.res_id == self.partner_a.id
                ),
            ),
        )

    def test_classification_cron_is_only_a_twice_daily_safety_net(self):
        sync_cron = self.env.ref(
            "usl_documents.ir_cron_usl_documents_sync",
        )
        cron = self.env.ref(
            "usl_documents.ir_cron_usl_documents_classification",
        )

        self.assertEqual(sync_cron.interval_number, 5)
        self.assertEqual(sync_cron.interval_type, "minutes")
        self.assertEqual(cron.interval_number, 12)
        self.assertEqual(cron.interval_type, "hours")

    def test_archive_automation_preserves_rules_and_enables_learning(self):
        learnable = self._document_type(
            9282,
            "Repeated evidence",
            matching_algorithm="0",
            document_count=2,
        )
        explicit = self._document_type(
            9283,
            "Explicit evidence",
            matching_algorithm="3",
            match="EXPLICIT",
            document_count=20,
        )
        client = MagicMock()
        models_by_kind = {
            "tags": "usl.paperless.tag",
            "correspondents": "usl.paperless.correspondent",
            "document_types": "usl.paperless.document.type",
        }

        def automatic_payload(kind, paperless_id, _values):
            record = self.env[models_by_kind[kind]].search(
                [("paperless_id", "=", paperless_id)],
                limit=1,
            )
            return {
                "id": paperless_id,
                "name": record.name,
                "matching_algorithm": 6,
                "match": "",
                "is_insensitive": True,
                "document_count": record.document_count,
            }

        client.update_metadata.side_effect = automatic_payload

        configured = self.env["usl.document"]._configure_archive_automation(client)

        self.assertGreaterEqual(configured, 1)
        self.assertEqual(learnable.matching_algorithm, "6")
        self.assertEqual(explicit.matching_algorithm, "3")
        calls = [call.args[:2] for call in client.update_metadata.call_args_list]
        self.assertIn(("document_types", learnable.paperless_id), calls)
        self.assertNotIn(("document_types", explicit.paperless_id), calls)
        self.assertTrue(
            all(
                call.args[2]
                == {
                    "matching_algorithm": 6,
                    "match": "",
                    "is_insensitive": True,
                }
                for call in client.update_metadata.call_args_list
            ),
        )

    def test_repeated_search_can_omit_invariant_workspace_metadata(self):
        self._document(1181, name="Metadata-light result")

        result = self.env["usl.document"].workspace_data(
            workspace="all",
            include_workspace_metadata=False,
        )

        self.assertFalse(result["metadata_included"])
        for key in (
            "companies",
            "tags",
            "correspondents",
            "document_types",
            "custom_fields",
            "smart_views",
            "link_facets",
        ):
            self.assertNotIn(key, result)

    def test_native_search_domain_combines_ocr_and_structured_filters(self):
        visible = self._document(1182, name="Visible OCR match")
        self._document(1183, company_id=self.company_b.id)
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [{"id": 1182}, {"id": 1183}],
                "truncated": False,
            },
        ) as search:
            result = self.env["usl.document"].with_user(self.user).workspace_data(
                workspace="all",
                search_domain=[
                    ["archive_text", "ilike", "embedded cobalt phrase"],
                    ["company_id", "=", self.company_a.id],
                ],
            )
        self.assertEqual([item["id"] for item in result["documents"]], [visible.id])
        search.assert_called_once()
        self.assertEqual(search.call_args.args[0], "embedded cobalt phrase")
        self.assertEqual(search.call_args.kwargs["fields"], "content")

    def test_search_everywhere_uses_paperless_relevance_and_odoo_authorization(self):
        first = self._document(2182, name="First authorized result")
        second = self._document(2183, name="Second authorized result")
        self._document(2184, company_id=self.company_b.id)
        first.link_to_record("res.partner", self.partner_a.id)
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [{"id": 2183}, {"id": 2184}, {"id": 2182}],
                "truncated": False,
            },
        ) as search:
            result = self.env["usl.document"].with_user(self.user).workspace_data(
                workspace="all",
                search_domain=[
                    ["all_text", "ilike", "quarterly archive phrase"],
                ],
            )
        self.assertEqual(
            [item["id"] for item in result["documents"]],
            [second.id, first.id],
        )
        search.assert_called_once()
        self.assertEqual(search.call_args.args[0], "quarterly archive phrase")
        self.assertEqual(search.call_args.kwargs["fields"], "all")

        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={"results": [], "truncated": False},
        ):
            linked_label = (
                self.env["usl.document"]
                .with_user(self.user)
                .workspace_data(
                    workspace="all",
                    search_domain=[
                        ["all_text", "ilike", self.partner_a.display_name],
                    ],
                )
            )
        self.assertEqual(
            [item["id"] for item in linked_label["documents"]],
            [first.id],
        )

    def test_exact_local_title_search_remains_available_in_trash(self):
        trashed = self._document(
            2186,
            name="Retained trash search title",
            availability_state="trashed",
        )
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={"results": [], "truncated": False},
        ):
            result = self.env["usl.document"].workspace_data(
                workspace="trash",
                search_mode="exact",
                search_domain=[
                    ["all_text", "ilike", "Retained trash search title"],
                ],
            )

        self.assertEqual(
            [item["id"] for item in result["documents"]],
            [trashed.id],
        )

    def test_hybrid_search_scopes_semantics_before_retrieval_and_fuses_ranks(self):
        first = self._document(2282, name="Lexical only")
        overlap = self._document(2283, name="Both retrieval paths")
        semantic = self._document(2284, name="Semantic only")
        self._document(2285, name="Other company", company_id=self.company_b.id)
        with (
            patch.object(
                PaperlessClient,
                "scoped_search",
                return_value={
                    "results": [{"id": 2282}, {"id": 2283}],
                    "truncated": False,
                },
            ) as lexical_search,
            patch.object(
                PaperlessClient,
                "semantic_search",
                return_value={
                    "results": [
                        {"id": 2284, "similarity": 0.9},
                        {"id": 2283, "similarity": 0.8},
                    ],
                    "warnings": [],
                },
            ) as semantic_search,
        ):
            ids, truncated, warnings = (
                self.env["usl.document"]
                .with_user(self.user)
                ._hybrid_search_ids("renewal obligations")
            )

        self.assertEqual(
            ids,
            [first.paperless_id, overlap.paperless_id, semantic.paperless_id],
        )
        self.assertFalse(truncated)
        self.assertEqual(warnings, [])
        scope = semantic_search.call_args.kwargs["document_ids"]
        self.assertEqual(set(scope), {2282, 2283, 2284})
        self.assertNotIn(2285, scope)
        self.assertEqual(lexical_search.call_args.kwargs["document_ids"], scope)

    def test_empty_authorized_scope_never_queries_paperless_search(self):
        documents = self.env["usl.document"]
        with patch.object(PaperlessClient, "scoped_search") as search:
            ids, truncated = documents._permission_scoped_paperless_search_ids(
                "private",
                [],
            )
        self.assertEqual(ids, [])
        self.assertFalse(truncated)
        search.assert_not_called()

    def test_large_lexical_scope_is_sent_in_one_bounded_post(self):
        documents = self.env["usl.document"]
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [{"id": 1}, {"id": 501}, {"id": 1001}],
                "truncated": False,
            },
        ) as search:
            ids, truncated = documents._permission_scoped_paperless_search_ids(
                "evidence",
                range(1, 1002),
            )

        search.assert_called_once()
        self.assertEqual(len(search.call_args.kwargs["document_ids"]), 1001)
        self.assertEqual(ids, [1, 501, 1001])
        self.assertFalse(truncated)

    def test_exact_identifier_search_preserves_lexical_order(self):
        documents = self.env["usl.document"]
        fused = documents._fuse_search_rankings(
            [2301, 2302, 2303],
            [2303, 2304, 2302],
        )
        self.assertEqual(fused, [2301, 2302, 2303, 2304])

    def test_embedding_outage_returns_lexical_results_with_warning(self):
        first = self._document(2311, name="Lexical fallback")
        with (
            patch.object(
                PaperlessClient,
                "scoped_search",
                return_value={
                    "results": [{"id": first.paperless_id}],
                    "truncated": False,
                },
            ),
            patch.object(
                PaperlessClient,
                "semantic_search",
                side_effect=PaperlessUnavailable("offline"),
            ),
        ):
            result = self.env["usl.document"].workspace_data(
                workspace="all",
                search_domain=[["all_text", "ilike", "fallback concept"]],
            )

        self.assertEqual([item["id"] for item in result["documents"]], [first.id])
        self.assertFalse(result["degraded"])
        self.assertEqual(result["warnings"][0]["code"], "semantic_unavailable")

    def test_semantic_only_mode_does_not_call_lexical_search(self):
        document = self._document(2321, name="Semantic mode")
        with (
            patch.object(PaperlessClient, "scoped_search") as lexical_search,
            patch.object(
                PaperlessClient,
                "semantic_search",
                return_value={
                    "results": [{"id": document.paperless_id, "similarity": 0.9}],
                    "warnings": [],
                },
            ),
        ):
            ids, truncated, warnings = self.env[
                "usl.document"
            ]._hybrid_search_ids("approximate meaning", mode="semantic")

        self.assertEqual(ids, [document.paperless_id])
        self.assertFalse(truncated)
        self.assertEqual(warnings, [])
        lexical_search.assert_not_called()

    def test_semantic_search_field_uses_only_meaning_path(self):
        document = self._document(2322, name="Meaning suggestion result")
        with (
            patch.object(PaperlessClient, "scoped_search") as lexical_search,
            patch.object(
                PaperlessClient,
                "semantic_search",
                return_value={
                    "results": [{"id": document.paperless_id, "similarity": 0.9}],
                    "warnings": [],
                },
            ) as semantic_search,
        ):
            result = self.env["usl.document"].workspace_data(
                workspace="all",
                search_domain=[
                    ["semantic_text", "ilike", "renewal obligation"],
                ],
            )

        self.assertEqual(
            [item["id"] for item in result["documents"]],
            [document.id],
        )
        lexical_search.assert_not_called()
        semantic_search.assert_called_once()

    def test_semantic_scores_are_returned_and_can_order_workspace_results(self):
        lower = self._document(2323, name="Lower semantic match")
        higher = self._document(2324, name="Higher semantic match")
        with (
            patch.object(
                PaperlessClient,
                "scoped_search",
                return_value={
                    "results": [
                        {"id": lower.paperless_id},
                        {"id": higher.paperless_id},
                    ],
                    "truncated": False,
                },
            ),
            patch.object(
                PaperlessClient,
                "semantic_search",
                return_value={
                    "results": [
                        {"id": higher.paperless_id, "similarity": 0.876},
                        {"id": lower.paperless_id, "similarity": 0.514},
                    ],
                    "warnings": [],
                },
            ),
        ):
            result = self.env["usl.document"].workspace_data(
                workspace="all",
                search_domain=[
                    ["all_text", "ilike", "renewal obligation"],
                ],
                sort="semantic",
                page_size=400,
            )

        self.assertTrue(result["semantic_scores_loaded"])
        self.assertEqual(result["page_size"], 400)
        self.assertEqual(
            [item["id"] for item in result["documents"]],
            [higher.id, lower.id],
        )
        self.assertEqual(
            [item["semantic_match_percent"] for item in result["documents"]],
            [88, 51],
        )
        self.assertEqual(
            [item["semantic_similarity"] for item in result["documents"]],
            [0.876, 0.514],
        )

    def test_workspace_validates_and_applies_every_native_list_order(self):
        tag_a = self._tag(2190, "Alpha")
        tag_z = self._tag(2191, "Zulu")
        correspondent_a = self._correspondent(2192, "Alpha sender")
        correspondent_z = self._correspondent(2193, "Zulu sender")
        type_a = self._document_type(2194, "Alpha type")
        type_z = self._document_type(2195, "Zulu type")
        documents = self.env["usl.document"]
        documents |= self._document(
            2196,
            name="Zulu document",
            document_date="2026-07-02",
            correspondent_id=correspondent_z.id,
            document_type_id=type_z.id,
            tag_ids=[Command.set(tag_z.ids)],
            review_state="reviewed",
        )
        documents |= self._document(
            2197,
            name="Alpha document",
            document_date="2026-07-01",
            correspondent_id=correspondent_a.id,
            document_type_id=type_a.id,
            tag_ids=[Command.set(tag_a.ids)],
            review_state="needs_attention",
        )
        order_fields = [
            "name",
            "document_date",
            "correspondent_id",
            "document_type_id",
            "company_id",
            "tag_sort_key",
            "status_sort_key",
        ]
        for field_name in order_fields:
            result = self.env["usl.document"].workspace_data(
                workspace="all",
                search_domain=[["id", "in", documents.ids]],
                order_by=[{"name": field_name, "asc": True}],
                page_size=1,
            )
            expected = self.env["usl.document"].search(
                [("id", "in", documents.ids)],
                order=f"{field_name} asc, id asc",
                limit=1,
            )
            self.assertEqual(
                [item["id"] for item in result["documents"]],
                expected.ids,
                field_name,
            )
            self.assertEqual(result["count"], 2)
        with self.assertRaises(ValidationError):
            self.env["usl.document"].workspace_data(
                workspace="all",
                order_by=[{"name": "checksum", "asc": True}],
            )

    def test_native_search_bar_searches_paperless_custom_field_values(self):
        visible = self._document(1184, name="Invoice reference match")
        self._document(1185, company_id=self.company_b.id)
        self.env["ir.config_parameter"].sudo().set_str(
            "usl_documents.paperless_custom_fields",
            '[{"id": 7, "name": "Invoice reference", "data_type": "string"}]',
        )
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [{"id": 1184}, {"id": 1185}],
                "truncated": False,
            },
        ) as search:
            result = self.env["usl.document"].with_user(self.user).workspace_data(
                workspace="all",
                search_domain=[
                    ["custom_field_text", "ilike", "INV-QA-2026-0042"],
                    ["company_id", "=", self.company_a.id],
                ],
            )
        self.assertEqual([item["id"] for item in result["documents"]], [visible.id])
        search.assert_called_once()
        self.assertEqual(search.call_args.args[0], "INV-QA-2026-0042")
        self.assertEqual(search.call_args.kwargs["fields"], "custom_fields")

    def test_archive_id_and_custom_field_filters_keep_odoo_authorization(self):
        visible = self._document(420)
        self._document(421, company_id=self.company_b.id)
        self.env["ir.config_parameter"].sudo().set_str(
            "usl_documents.paperless_custom_fields",
            '[{"id": 7, "name": "Invoice reference", "data_type": "string"}]',
        )
        with patch.object(
            PaperlessClient,
            "scoped_search",
            return_value={
                "results": [{"id": 420}, {"id": 421}],
                "truncated": False,
            },
        ) as search:
            result = self.env["usl.document"].with_user(self.user).workspace_data(
                workspace="all",
                custom_field_id=7,
                custom_field_value="INV-QA",
            )
        self.assertEqual([item["id"] for item in result["documents"]], [visible.id])
        self.assertEqual(
            search.call_args.kwargs["custom_field_query"],
            '["Invoice reference", "icontains", "INV-QA"]',
        )
        by_id = self.env["usl.document"].with_user(self.user).workspace_data(
            workspace="all",
            paperless_id=420,
        )
        self.assertEqual(by_id["count"], 1)

    def test_async_success_creates_relationship_only_after_confirmation(self):
        operation = self.env["usl.document.operation"].sudo().create({
            "name": "pending.pdf",
            "state": "processing",
            "checksum": "c" * 64,
            "mime_type": "application/pdf",
            "company_id": self.company_a.id,
            "confidentiality": "accounting",
            "paperless_task_id": "task-1",
            "res_model": "res.partner",
            "res_id": self.partner_a.id,
            "source": "odoo_upload",
            "user_id": self.user.id,
            "original_created_at": "2025-02-03 09:15:00",
            "original_modified_at": "2025-06-07 18:30:00",
        })
        payload = {
            "id": 109,
            "title": "Confirmed archive",
            "created": "2026-07-29",
            "added": "2026-07-29T10:00:00Z",
            "modified": "2026-07-29T10:00:00Z",
            "original_file_name": "pending.pdf",
            "mime_type": "application/pdf",
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        self.assertFalse(operation.document_id)
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={"status": "success", "related_document_ids": [109]},
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            status = operation.with_user(self.user).poll()
        self.assertEqual(status[operation.id]["state"], "archived")
        self.assertEqual(
            status[operation.id]["document_name"],
            "Confirmed archive",
        )
        self.assertTrue(operation.document_id)
        self.assertEqual(operation.document_id.confidentiality, "accounting")
        self.assertEqual(operation.document_id.link_count, 1)
        self.assertEqual(operation.document_id.checksum, "c" * 64)
        self.assertEqual(
            operation.document_id.original_created_at,
            fields.Datetime.to_datetime("2025-02-03 09:15:00"),
        )
        self.assertEqual(
            operation.document_id.original_modified_at,
            fields.Datetime.to_datetime("2025-06-07 18:30:00"),
        )

    def test_async_workspace_upload_synchronizes_permissions_before_completion(self):
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "workspace-upload.pdf",
                "state": "processing",
                "checksum": "7" * 64,
                "metadata_hash": "8" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-workspace-upload",
                "source": "odoo_upload",
                "context_json": {
                    "company_id": self.company_a.id,
                    "confidentiality": "internal",
                    "access_scope": "company",
                    "archive_mode": "automatic",
                    "document_role": "library",
                    "attachment_origin": "documents_workspace",
                    "policy_reason": "generic_documents_upload",
                    "related_records": [],
                },
                "user_id": self.user.id,
            },
        )
        payload = {
            "id": 1514,
            "title": "Workspace upload",
            "created": "2026-09-02",
            "added": "2026-09-02T03:07:40Z",
            "modified": "2026-09-02T03:07:43Z",
            "original_file_name": "workspace-upload.pdf",
            "mime_type": "application/pdf",
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={"status": "success", "related_document_ids": [1514]},
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
            patch.object(
                PaperlessClient,
                "set_document_permissions",
                return_value={},
            ) as permission_call,
        ):
            operation.poll()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id.permission_sync_state, "synchronized")
        self.assertTrue(operation.document_id.permission_checked_at)
        permission_call.assert_called_once_with(
            1514,
            view_users=[],
            change_users=[],
        )

    def test_deleted_source_settles_operation_and_keeps_archive_for_review(self):
        employee = self.env["hr.employee"].create(
            {"name": "Deleted expense owner", "company_id": self.company_a.id},
        )
        expense = self.env["hr.expense"].create({"employee_id": employee.id})
        expense_id = expense.id
        expense.unlink()
        document = self._document(
            1515,
            checksum="9" * 64,
            metadata_hash="a" * 64,
        )
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "orphaned-expense.pdf",
                "state": "processing",
                "checksum": "9" * 64,
                "metadata_hash": "a" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-orphaned-expense",
                "res_model": "hr.expense",
                "res_id": expense_id,
                "source": "odoo_upload",
                "context_json": {
                    "company_id": self.company_a.id,
                    "confidentiality": "accounting",
                    "access_scope": "linked_record",
                    "archive_mode": "mandatory",
                    "document_role": "evidence",
                    "attachment_origin": "direct_record",
                    "policy_reason": "expense_evidence",
                    "related_records": [
                        {"model": "hr.expense", "id": expense_id},
                    ],
                },
                "user_id": self.user.id,
            },
        )
        payload = {
            "id": 1515,
            "title": document.name,
            "created": "2026-09-02",
            "added": "2026-09-02T03:07:40Z",
            "modified": "2026-09-02T03:07:43Z",
            "original_file_name": "orphaned-expense.pdf",
            "mime_type": "application/pdf",
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={"status": "success", "related_document_ids": [1515]},
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            operation.poll()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id, document)
        self.assertEqual(operation.review_reason, "missing_source")
        self.assertEqual(document.review_state, "needs_attention")
        self.assertFalse(document.link_ids)
        self.assertFalse(operation.error_message)
        self.assertIn("was deleted before Documents finished", document.last_error)

        with patch.object(PaperlessClient, "task") as task_call:
            operation.poll()
        task_call.assert_not_called()
        self.assertEqual(operation.state, "archived")

    def test_processing_operation_without_task_result_fails_after_deadline(self):
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "lost-task.pdf",
                "state": "processing",
                "checksum": "8" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-no-longer-reported",
                "user_id": self.user.id,
            },
        )
        operation.sudo().write(
            {
                "processing_started_at": fields.Datetime.now()
                - timedelta(hours=7),
            },
        )

        with patch.object(PaperlessClient, "task", return_value=None):
            operation.poll()

        self.assertEqual(operation.state, "failed")
        self.assertFalse(operation.processing_started_at)
        self.assertIn(
            "instead of remaining queued indefinitely",
            operation.error_message,
        )

    def test_processing_operation_waits_for_task_within_deadline(self):
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "active-task.pdf",
                "state": "processing",
                "checksum": "7" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-still-starting",
                "user_id": self.user.id,
            },
        )

        with patch.object(PaperlessClient, "task", return_value=None):
            operation.poll()

        self.assertEqual(operation.state, "processing")
        self.assertTrue(operation.processing_started_at)

    def test_unnamed_draft_expense_uses_document_filename_as_link_name(self):
        employee = self.env["hr.employee"].create(
            {"name": "Expense owner", "company_id": self.company_a.id},
        )
        expense = self.env["hr.expense"].create({"employee_id": employee.id})
        self.assertFalse(expense.display_name)
        document = self._document(
            1516,
            name="2608 - Valentin VIENNOT - TESE.pdf",
            original_filename="2608 - Valentin VIENNOT - TESE.pdf",
        )

        link = document.link_to_record("hr.expense", expense.id)

        self.assertEqual(link.record_name, "2608 - Valentin VIENNOT - TESE.pdf")

    def test_poll_cron_isolates_user_errors_and_continues(self):
        operations = self.env["usl.document.operation"].sudo().create(
            [
                {
                    "name": "invalid-source.pdf",
                    "state": "processing",
                    "checksum": "b" * 64,
                    "mime_type": "application/pdf",
                    "company_id": self.company_a.id,
                    "paperless_task_id": "task-invalid-source",
                    "user_id": self.user.id,
                },
                {
                    "name": "valid-source.pdf",
                    "state": "processing",
                    "checksum": "c" * 64,
                    "mime_type": "application/pdf",
                    "company_id": self.company_a.id,
                    "paperless_task_id": "task-valid-source",
                    "user_id": self.user.id,
                },
                {
                    "name": "unexpected-failure.pdf",
                    "state": "processing",
                    "checksum": "d" * 64,
                    "mime_type": "application/pdf",
                    "company_id": self.company_a.id,
                    "paperless_task_id": "task-unexpected-failure",
                    "user_id": self.user.id,
                },
            ],
        )

        def poll(operation):
            if operation == operations[0]:
                raise UserError("The source record is incomplete.")
            if operation == operations[2]:
                raise RuntimeError("internal implementation detail")
            operation.sudo().write({"state": "archived"})
            return {operation.id: operation._workspace_values()}

        with patch.object(type(operations), "poll", autospec=True, side_effect=poll):
            result = self.env["usl.document.operation"].with_user(
                self.manager,
            ).cron_poll_operations()

        self.assertEqual(operations[0].state, "failed")
        self.assertIn("source record is incomplete", operations[0].error_message)
        self.assertEqual(operations[1].state, "archived")
        self.assertEqual(operations[2].state, "failed")
        self.assertNotIn("internal implementation detail", operations[2].error_message)
        self.assertIn("could not finish this file safely", operations[2].error_message)
        self.assertEqual(set(result), set(operations.ids))

    def test_async_success_with_inaccessible_document_needs_review(self):
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "inaccessible.pdf",
                "state": "processing",
                "checksum": "d" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-inaccessible",
                "user_id": self.user.id,
            },
        )
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={"status": "success", "related_document_ids": [110]},
            ),
            patch.object(
                PaperlessClient,
                "get_document",
                side_effect=PaperlessNotFound("hidden"),
            ),
        ):
            operation.poll()

        self.assertEqual(operation.state, "failed")
        self.assertIn("archive owner and permissions", operation.error_message)

    def test_async_failure_preserves_paperless_error_detail(self):
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "missing.pdf",
                "state": "processing",
                "checksum": "a" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-missing",
                "user_id": self.user.id,
            },
        )
        with patch.object(
            PaperlessClient,
            "task",
            return_value={
                "status": "failure",
                "result_data": {
                    "error_type": "ConsumerError",
                    "error_message": "The temporary upload file is missing.",
                },
            },
        ):
            operation.poll()

        self.assertEqual(operation.state, "failed")
        self.assertEqual(
            operation.error_message,
            "The temporary upload file is missing.",
        )

    def test_async_failure_reuses_later_exact_archive(self):
        checksum = "b" * 64
        metadata_hash = "c" * 64
        document = self._document(
            146,
            checksum=checksum,
            metadata_hash=metadata_hash,
        )
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "retried.pdf",
                "state": "processing",
                "checksum": checksum,
                "metadata_hash": metadata_hash,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-retried",
                "user_id": self.user.id,
            },
        )
        with patch.object(
            PaperlessClient,
            "task",
            return_value={
                "status": "failure",
                "result_data": {"error_message": "The first upload was lost."},
            },
        ):
            operation.poll()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id, document)
        self.assertFalse(operation.error_message)

    def test_poll_cron_processes_oldest_operations_first(self):
        operations = self.env["usl.document.operation"].sudo().create(
            [
                {
                    "name": f"queued-{index}.pdf",
                    "state": "processing",
                    "checksum": f"{index:064x}",
                    "mime_type": "application/pdf",
                    "company_id": self.company_a.id,
                    "paperless_task_id": f"task-{index}",
                    "user_id": self.user.id,
                }
                for index in range(101)
            ],
        )
        with patch.object(PaperlessClient, "task", return_value=None):
            result = (
                self.env["usl.document.operation"]
                .with_user(self.manager)
                .cron_poll_operations()
            )

        self.assertIn(operations[0].id, result)
        self.assertNotIn(operations[-1].id, result)

    def test_poll_cron_uses_trusted_context_only_for_backfill_operations(self):
        backfill = self.env["usl.document.operation"].sudo().create(
            {
                "name": "historical.pdf",
                "state": "processing",
                "checksum": "a" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-backfill",
                "attachment_origin": "backfill",
                "user_id": self.user.id,
            },
        )
        live = self.env["usl.document.operation"].sudo().create(
            {
                "name": "live.pdf",
                "state": "processing",
                "checksum": "b" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-live",
                "attachment_origin": "documents_workspace",
                "user_id": self.user.id,
            },
        )
        seen = {}

        def poll(operations):
            trusted = bool(
                operations.env.context.get("usl_documents_trusted_backfill_access"),
            )
            for operation in operations:
                seen[operation.id] = trusted
            return {operation.id: {"state": operation.state} for operation in operations}

        with patch.object(type(backfill), "poll", autospec=True, side_effect=poll):
            result = (
                self.env["usl.document.operation"]
                .with_user(self.manager)
                .cron_poll_operations()
            )

        self.assertEqual(seen, {live.id: False, backfill.id: True})
        self.assertEqual(set(result), {live.id, backfill.id})

    def test_backfill_validates_links_as_system_and_keeps_source_author(self):
        project = self.env["project.project"].create(
            {
                "name": "Restricted historical project",
                "privacy_visibility": "followers",
            },
        )
        with self.assertRaises(AccessError):
            project.with_user(self.user).check_access("read")
        attachment = self.env["ir.attachment"].with_context(
            usl_documents_skip_attachment_queue=True,
        ).create(
            {
                "name": "historical.pdf",
                "raw": b"historical project evidence",
                "mimetype": "application/pdf",
                "res_model": project._name,
                "res_id": project.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": attachment.name,
                "state": "processing",
                "checksum": "d" * 64,
                "metadata_hash": "e" * 64,
                "mime_type": attachment.mimetype,
                "company_id": self.company_a.id,
                "paperless_task_id": "task-backfill",
                "res_model": project._name,
                "res_id": project.id,
                "source": "odoo_attachment",
                "source_attachment_id": attachment.id,
                "source_attachment_checksum": attachment.checksum,
                "attachment_origin": "backfill",
                "context_json": {
                    "company_id": self.company_a.id,
                    "confidentiality": "internal",
                    "access_scope": "linked_record",
                    "archive_mode": "automatic",
                    "document_role": "background",
                    "attachment_origin": "backfill",
                    "policy_reason": "project_direct_attachment",
                    "related_records": [
                        {"model": project._name, "id": project.id},
                    ],
                },
                "user_id": self.user.id,
            },
        )
        self.assertEqual(operation._archive_context_access_user(), self.user)
        self.assertEqual(
            operation.with_context(
                usl_documents_trusted_backfill_access=True,
            )._archive_context_access_user(),
            self.env.ref("base.user_root"),
        )
        payload = {
            "id": 147,
            "title": attachment.name,
            "checksum": operation.checksum,
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={
                    "status": "success",
                    "related_document_ids": [147],
                },
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            operation.with_context(
                usl_documents_trusted_backfill_access=True,
            ).poll()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id.link_ids.res_model, project._name)
        self.assertEqual(operation.document_id.link_ids.res_id, project.id)
        self.assertEqual(operation.document_id.link_ids.linked_by_id, self.user)

    def test_async_remote_match_refuses_different_metadata_fingerprint(self):
        document = self._document(
            145,
            checksum="e" * 64,
            metadata_hash="a" * 64,
        )
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "different-classification.pdf",
                "state": "processing",
                "checksum": "e" * 64,
                "metadata_hash": "b" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-classification-collision",
                "res_model": "res.partner",
                "res_id": self.partner_a.id,
                "source": "odoo_upload",
                "user_id": self.user.id,
            },
        )
        payload = {
            "id": document.paperless_id,
            "title": document.name,
            "checksum": document.checksum,
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={
                    "status": "success",
                    "related_document_ids": [document.paperless_id],
                },
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            operation.poll()

        self.assertEqual(operation.state, "duplicate")
        self.assertFalse(operation.document_id)
        self.assertEqual(operation._held_document(), document)
        self.assertIn("already contains it", operation.error_message)
        self.assertEqual(document.metadata_hash, "a" * 64)
        self.assertFalse(document.link_ids)

    def test_async_link_uses_submitter_operation_company_not_poller_companies(self):
        self.manager.write({"company_ids": [Command.link(self.company_b.id)]})
        operation = self.env["usl.document.operation"].sudo().create({
            "name": "single-company-submitter.pdf",
            "state": "processing",
            "checksum": "d" * 64,
            "mime_type": "application/pdf",
            "company_id": self.company_a.id,
            "confidentiality": "accounting",
            "paperless_task_id": "task-company-scope",
            "res_model": "res.partner",
            "res_id": self.partner_a.id,
            "source": "odoo_upload",
            "user_id": self.user.id,
        })
        payload = {
            "id": 110,
            "title": "Single-company archive",
            "created": "2026-08-25",
            "added": "2026-08-25T10:00:00Z",
            "modified": "2026-08-25T10:00:00Z",
            "original_file_name": "single-company-submitter.pdf",
            "mime_type": "application/pdf",
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        broad_poller = operation.with_user(self.manager).with_context(
            allowed_company_ids=[self.company_a.id, self.company_b.id],
        )

        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={"status": "success", "related_document_ids": [110]},
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            broad_poller.poll()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id.company_id, self.company_a)
        self.assertEqual(operation.document_id.link_ids.linked_by_id, self.user)

    def test_async_archive_context_ignores_broader_poller_company_scope(self):
        self.manager.write({"company_ids": [Command.link(self.company_b.id)]})
        archive_context = self.partner_a._document_archive_context()
        operation = self.env["usl.document.operation"].sudo().create({
            "name": "scoped-archive-context.pdf",
            "state": "processing",
            "checksum": "f" * 64,
            "metadata_hash": self.env["usl.document"]._archive_metadata_hash(
                archive_context,
            ),
            "mime_type": "application/pdf",
            "company_id": self.company_a.id,
            "paperless_task_id": "task-archive-context-company-scope",
            "res_model": self.partner_a._name,
            "res_id": self.partner_a.id,
            "source": "odoo_attachment",
            "context_json": archive_context,
            "user_id": self.user.id,
        })
        payload = {
            "id": 111,
            "title": "Scoped archive context",
            "created": "2026-08-25",
            "added": "2026-08-25T10:00:00Z",
            "modified": "2026-08-25T10:00:00Z",
            "original_file_name": "scoped-archive-context.pdf",
            "mime_type": "application/pdf",
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        broad_poller = operation.with_user(self.manager).with_context(
            allowed_company_ids=[self.company_a.id, self.company_b.id],
        )

        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={"status": "success", "related_document_ids": [111]},
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            broad_poller.poll()

        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id.company_id, self.company_a)
        self.assertEqual(operation.document_id.link_ids.linked_by_id, self.user)

    def test_workspace_restores_active_and_failed_operations_by_role(self):
        active = self.env["usl.document.operation"].sudo().create(
            {
                "name": "processing.pdf",
                "state": "processing",
                "checksum": "4" * 64,
                "company_id": self.company_a.id,
                "user_id": self.user.id,
            },
        )
        failed = self.env["usl.document.operation"].sudo().create(
            {
                "name": "corrupted.pdf",
                "state": "failed",
                "checksum": "5" * 64,
                "company_id": self.company_a.id,
                "error_message": "Corrupted file",
                "user_id": self.user.id,
            },
        )
        workspace = self.env["usl.document"].with_user(self.user).workspace_data(
            workspace="attention",
        )
        self.assertTrue(workspace["can_upload"])
        self.assertEqual(workspace["active_operation"]["id"], active.id)
        self.assertEqual(workspace["failed_operations"][0]["id"], failed.id)

        def on_home(user):
            home = self.env["usl.document"].with_user(user).workspace_data(
                workspace="home",
            )
            return [item["id"] for item in home["failed_operations"]]

        # Home shows them too: nobody has to know the address of a hidden view.
        self.assertIn(failed.id, on_home(self.user))
        self.assertIn(failed.id, on_home(self.manager))
        colleague = self.user.copy({"login": "documents-colleague"})
        self.assertFalse(on_home(colleague))
        self.assertFalse(on_home(self.accountant))
        failed.with_user(self.user).acknowledge()
        self.assertNotIn(failed.id, on_home(self.user))
        more = self.env["usl.document.operation"].sudo().create(
            [
                {
                    "name": f"unreadable-{index}.pdf",
                    "state": "failed",
                    "checksum": f"{index:064d}",
                    "company_id": self.company_a.id,
                    "user_id": self.user.id,
                }
                for index in range(28)
            ],
        )
        home = self.env["usl.document"].with_user(self.user).workspace_data(
            workspace="home",
        )
        self.assertEqual(home["failed_operations_count"], 28)
        first = [item["id"] for item in home["failed_operations"]]
        self.assertEqual(len(first), 20)
        others = self.env["usl.document.operation"].with_user(
            self.user,
        ).workspace_failures(exclude_ids=first)
        self.assertEqual({*first, *(item["id"] for item in others)}, set(more.ids))
        more.with_user(self.user).acknowledge()
        self.assertFalse(
            self.env["usl.document.operation"]
            .with_user(self.user)
            .workspace_failures(),
        )
        accountant_workspace = self.env["usl.document"].with_user(
            self.accountant,
        ).workspace_data(workspace="attention")
        self.assertFalse(accountant_workspace["can_upload"])
        self.assertFalse(accountant_workspace["failed_operations"])

    def test_ingestion_operations_never_cross_allowed_company_boundary(self):
        operation = self.env["usl.document.operation"].sudo().create({
            "name": "other-company.pdf",
            "state": "failed",
            "checksum": "6" * 64,
            "company_id": self.company_b.id,
            "user_id": self.user.id,
            "error_message": "Must remain isolated",
        })
        restricted_operations = self.env["usl.document.operation"].with_user(
            self.user,
        ).with_context(allowed_company_ids=self.company_a.ids)

        self.assertNotIn(operation, restricted_operations.search([]))
        with self.assertRaises(AccessError):
            restricted_operations.browse(operation.id).check_access("read")
        self.assertFalse(
            self.env["usl.document"].with_user(self.user).with_context(
                allowed_company_ids=self.company_a.ids,
            ).workspace_data(workspace="attention")["failed_operations"],
        )

    def test_structured_versions_are_stable_and_version_downloads_are_scoped(self):
        document = self._document(184)
        document._synchronize_versions(
            [
                {
                    "id": 71,
                    "version_label": "Replacement",
                    "checksum": "8" * 64,
                    "mime_type": "application/pdf",
                },
                {
                    "id": 70,
                    "is_root": True,
                    "checksum": "7" * 64,
                    "mime_type": "application/pdf",
                },
            ],
        )
        self.assertEqual(len(document.version_ids), 2)
        self.assertEqual(document.version_ids.filtered("is_current").paperless_version_id, "71")
        self.assertEqual(
            document.version_ids.filtered("is_received_original").paperless_version_id,
            "70",
        )
        self.assertEqual(
            document.version_ids.filtered("is_received_original").label,
            "Received original",
        )
        action = document.version_ids.filtered("is_current").action_download_original()
        self.assertIn("version=71", action["url"])
        document._synchronize_versions(
            [
                {
                    "id": 71,
                    "version_label": "Final replacement",
                    "checksum": "8" * 64,
                },
                {
                    "id": 70,
                    "is_root": True,
                    "checksum": "7" * 64,
                },
            ],
        )
        self.assertEqual(len(document.version_ids), 2)
        self.assertEqual(
            document.version_ids.filtered("is_current").label, "Final replacement",
        )

    def test_restore_old_file_queues_new_current_version_without_losing_history(self):
        document = self._document(316)
        document._synchronize_versions(
            [
                {
                    "id": 91,
                    "version_label": "Current replacement",
                    "checksum": "9" * 64,
                    "mime_type": "application/pdf",
                },
                {
                    "id": 90,
                    "is_root": True,
                    "checksum": "8" * 64,
                    "mime_type": "application/pdf",
                    "original_file_name": "received.pdf",
                },
            ],
        )
        with (
            patch.object(
                PaperlessClient,
                "download",
                return_value=(b"received file", {"Content-Type": "application/pdf"}),
            ) as download,
            patch.object(
                PaperlessClient, "update_version", return_value="restore-task",
            ) as update,
        ):
            result = document.with_user(self.user).restore_version("90")
        self.assertEqual(result["state"], "processing")
        self.assertEqual(result["task_id"], "restore-task")
        self.assertIn(document.name, result["message"])
        self.assertEqual(len(document.version_ids), 2)
        download.assert_called_once_with(316, version_id="90", original=True)
        self.assertEqual(update.call_args.args[:4], (316, b"received file", "received.pdf", "application/pdf"))
        self.assertIn("Restored from", update.call_args.kwargs["version_label"])
        operation = self.env["usl.document.operation"].browse(
            result["operation_id"],
        )
        self.assertEqual(operation.target_document_id, document)

    def test_replacement_version_preserves_root_policy_and_relationships(self):
        document = self._document(
            187, confidentiality="accounting", accounting_evidence=True,
        )
        document.link_to_record("res.partner", self.partner_a.id)
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "replacement.pdf",
                "state": "processing",
                "checksum": "9" * 64,
                "mime_type": "application/pdf",
                "company_id": self.company_a.id,
                "paperless_task_id": "task-version",
                "source": "odoo_upload",
                "target_document_id": document.id,
            },
        )
        payload = {
            "id": document.paperless_id,
            "title": document.name,
            "created": "2026-07-29",
            "modified": "2026-07-29T11:00:00Z",
            "versions": [
                {"id": 81, "version_label": "Replacement", "checksum": "9" * 64},
                {"id": 80, "is_root": True, "checksum": "1" * 64},
            ],
        }
        with (
            patch.object(
                PaperlessClient,
                "task",
                return_value={
                    "status": "success",
                    "related_document_ids": [document.paperless_id],
                },
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
        ):
            operation.poll()
        self.assertEqual(operation.state, "archived")
        self.assertEqual(operation.document_id, document)
        self.assertEqual(document.confidentiality, "accounting")
        self.assertTrue(document.accounting_evidence)
        self.assertEqual(document.link_count, 1)
        self.assertEqual(len(document.version_ids), 2)
        self.assertEqual(
            document.version_ids.filtered("is_current").submitted_by_id,
            operation.user_id,
        )

    def test_permission_sync_uses_individual_authorized_identities(self):
        document = self._document(
            110,
            permission_sync_state="pending",
        )
        self.env["usl.paperless.user.mapping"].search([
            ("user_id", "in", [self.user.id, self.manager.id]),
        ]).unlink()
        self._verified_mapping([
            {
                "user_id": self.user.id,
                "paperless_user_id": 21,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
            {
                "user_id": self.manager.id,
                "paperless_user_id": 22,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        ])
        with patch.object(
            PaperlessClient, "set_document_permissions", return_value={},
        ) as permission_call:
            document.with_user(self.manager).action_sync_permissions()
        self.assertEqual(document.permission_sync_state, "synchronized")
        self.assertTrue(document.permission_checked_at)
        permission_call.assert_called_once_with(
            110, view_users=[21, 22], change_users=[22],
        )

    def test_company_selection_preserves_native_readers_during_permission_sync(self):
        companies = self.company_a | self.company_b
        operator = mail_new_test_user(
            self.env, login="archive-two-company-operator", groups="usl_documents.group_documents_manager",
            company_id=self.company_a.id, company_ids=[Command.set(companies.ids)],
        )
        other_reader = mail_new_test_user(
            self.env, login="archive-other-company", groups="usl_documents.group_documents_user",
            company_id=self.company_b.id, company_ids=[Command.set(self.company_b.ids)],
        )
        document = self._document(6810, access_scope="linked_record")
        unselected = self._document(6811, company_id=self.company_b.id)
        document.with_context(usl_documents_defer_access_sync=True).link_to_record("res.partner", self.partner_a.id)
        self.assertTrue(self.partner_a.with_user(self.user).with_context(allowed_company_ids=self.company_a.ids).has_access("read"))
        self.assertFalse(self.partner_a.with_user(other_reader).with_context(allowed_company_ids=self.company_b.ids).has_access("read"))
        self._verified_mapping([
            {"user_id": self.user.id, "paperless_user_id": 86, "paperless_username": self.user.login, "sync_state": "synchronized"},
            {"user_id": other_reader.id, "paperless_user_id": 87, "paperless_username": other_reader.login, "sync_state": "synchronized"},
        ])
        with patch.object(PaperlessClient, "set_document_permissions", return_value={}) as sync:
            for selected in (self.company_a.ids, companies.ids, self.company_b.ids + self.company_a.ids):
                with self.subTest(selected=selected):
                    dispatched = document.with_user(operator).with_context(allowed_company_ids=selected)
                    dispatched._recompute_linked_record_access(sync_permissions=False)
                    self.assertIn(self.user, document.permitted_user_ids)
                    self.assertNotIn(other_reader, document.permitted_user_ids)
                    dispatched.action_sync_permissions()
                    sync.assert_called_once_with(document.paperless_id, view_users=[86], change_users=[])
                    sync.reset_mock()
            # Repair an old cached reader list with the ordinary sync action.
            document.with_context(usl_documents_policy_write=True).write({"permitted_user_ids": [Command.clear()]})
            self.assertNotIn(self.user, document.permitted_user_ids)
            dispatched.action_sync_permissions()
            self.assertIn(self.user, document.permitted_user_ids)
            sync.assert_called_once_with(document.paperless_id, view_users=[86], change_users=[])
            sync.reset_mock()
            with self.assertRaises(AccessError):
                document.with_user(self.user).action_sync_permissions()
            with self.assertRaises(AccessError):
                unselected.with_user(operator).with_context(allowed_company_ids=self.company_a.ids).action_sync_permissions()
            sync.assert_not_called()

    def test_permission_sync_batches_documents_with_the_same_acl(self):
        documents = (
            self._document(1510)
            | self._document(1511)
            | self._document(1512)
            | self._document(1513)
        )
        self.env["usl.paperless.user.mapping"].search([
            ("user_id", "in", [self.user.id, self.manager.id]),
        ]).unlink()
        self._verified_mapping([
            {
                "user_id": self.user.id,
                "paperless_user_id": 21,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
            {
                "user_id": self.manager.id,
                "paperless_user_id": 22,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        ])
        with (
            patch.dict(
                UslDocument.action_sync_permissions.__globals__,
                {"PERMISSION_SYNC_BATCH_SIZE": 2},
            ),
            patch.object(
                PaperlessClient,
                "set_documents_permissions",
                return_value={},
            ) as batch_permission_call,
            patch.object(PaperlessClient, "set_document_permissions") as single_call,
        ):
            documents.with_user(self.manager).action_sync_permissions()
        self.assertEqual(batch_permission_call.call_count, 2)
        self.assertEqual(
            [call.args[0] for call in batch_permission_call.call_args_list],
            [[1510, 1511], [1512, 1513]],
        )
        for call in batch_permission_call.call_args_list:
            self.assertEqual(call.kwargs["view_users"], [21, 22])
            self.assertEqual(call.kwargs["change_users"], [22])
        single_call.assert_not_called()
        self.assertFalse(
            documents.filtered(
                lambda document: (
                    document.permission_sync_state != "synchronized"
                    or not document.permission_checked_at
                ),
            ),
        )

    def test_permission_sync_batch_fails_closed_together(self):
        documents = self._document(1512) | self._document(1513)
        self.env["usl.paperless.user.mapping"].search([
            ("user_id", "in", [self.user.id, self.manager.id]),
        ]).unlink()
        self._verified_mapping([
            {
                "user_id": self.manager.id,
                "paperless_user_id": 22,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        ])
        with patch.object(
            PaperlessClient,
            "set_documents_permissions",
            side_effect=PaperlessUnavailable("Archive offline"),
        ):
            documents.with_user(self.manager).action_sync_permissions()
        self.assertFalse(
            documents.filtered(
                lambda document: (
                    document.permission_sync_state != "failed"
                    or document.availability_state != "permission_error"
                    or document.permission_sync_error != "Archive offline"
                ),
            ),
        )

    def test_sync_cron_retries_documents_whose_access_push_failed(self):
        """A failed access push is retried on the next sync pass by itself.

        The incremental sync only revisits documents Paperless reports as
        modified, so a push that failed while Paperless was paused stayed
        failed until someone edited the document. Ten payroll records did.
        """
        document = self._document(
            1514,
            permission_sync_state="failed",
            availability_state="permission_error",
        )
        self.env["usl.paperless.user.mapping"].search([
            ("user_id", "in", [self.user.id, self.manager.id]),
        ]).unlink()
        self._verified_mapping([
            {
                "user_id": self.manager.id,
                "paperless_user_id": 22,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        ])
        payload = {"count": 0, "next": None, "results": []}
        with (
            patch.object(PaperlessClient, "compatibility", return_value={"ok": True}),
            patch.object(UslDocumentSync, "_sync_metadata_catalogs", return_value=None),
            patch.object(PaperlessClient, "list_documents", return_value=payload),
            patch.object(PaperlessClient, "list_trashed_documents", return_value=[]),
            patch.object(
                type(self.env["usl.paperless.user.mapping"]),
                "_reconcile_remote_identity_state",
                autospec=True,
                return_value=None,
            ),
            patch.object(PaperlessClient, "set_document_permissions") as push,
        ):
            result = (
                self.env["usl.document"]
                .with_user(self.env.ref("base.user_root"))
                .cron_sync_from_paperless()
            )

        self.assertEqual(result["permission_retries"], 1)
        push.assert_called_once()
        self.assertIn(1514, push.call_args.args)
        self.assertEqual(document.permission_sync_state, "synchronized")
        self.assertEqual(document.availability_state, "available")

    def test_document_whose_access_push_failed_still_accepts_a_link(self):
        document = self._document(
            1515,
            permission_sync_state="failed",
            availability_state="permission_error",
        )
        trashed = self._document(1516, availability_state="trashed")
        with patch.object(PaperlessClient, "set_document_permissions"):
            link = self.env["usl.document.link"].with_user(
                self.manager,
            ).create_for_record(document, "res.partner", self.partner_a.id)
            with self.assertRaisesRegex(UserError, "available archived document"):
                self.env["usl.document.link"].with_user(
                    self.manager,
                ).create_for_record(trashed, "res.partner", self.partner_a.id)

        self.assertTrue(link.active)
        self.assertEqual(link.document_id, document)

    def test_identity_mapping_cannot_bypass_verification_state(self):
        mapping = self.env["usl.paperless.user.mapping"].create(
            {
                "user_id": self.user.id,
                "paperless_user_id": 29,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        self.assertEqual(mapping.sync_state, "pending")
        with self.assertRaises(AccessError):
            mapping.write({"sync_state": "synchronized"})
        with (
            patch.object(
                PaperlessClient,
                "get_user",
                return_value={
                    "id": 29,
                    "username": "documents-user",
                    "is_active": True,
                },
            ),
            patch.object(PaperlessClient, "set_document_permissions"),
        ):
            mapping.with_user(self.manager).action_mark_verified()
        self.assertEqual(mapping.sync_state, "synchronized")
        self.assertTrue(mapping.last_verified_at)

    def test_inactive_paperless_user_cannot_be_verified(self):
        mapping = self.env["usl.paperless.user.mapping"].create(
            {
                "user_id": self.user.id,
                "paperless_user_id": 30,
                "paperless_username": "documents-user",
            },
        )
        with patch.object(
            PaperlessClient,
            "get_user",
            return_value={
                "id": 30,
                "username": "documents-user",
                "is_active": False,
            },
        ):
            action = mapping.with_user(self.manager).action_mark_verified()

        self.assertEqual(mapping.sync_state, "failed")
        self.assertIn("inactive", mapping.last_error)
        self.assertEqual(action["params"]["type"], "danger")

    def test_scheduled_reconciliation_revokes_drifted_inactive_identity(self):
        self._document(1431)
        mapping = self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 31,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with (
            patch.object(
                PaperlessClient,
                "list_users",
                return_value=[
                    {
                        "id": 31,
                        "username": "documents-user",
                        "is_active": False,
                    },
                ],
            ),
            patch.object(
                UslDocument,
                "action_sync_permissions",
                return_value=True,
            ) as synchronize_permissions,
        ):
            failures = self.env[
                "usl.paperless.user.mapping"
            ]._reconcile_remote_identity_state()

        self.assertEqual(failures, 1)
        self.assertEqual(mapping.sync_state, "failed")
        self.assertIn("inactive", mapping.last_error)
        synchronize_permissions.assert_called_once()

    def test_pocket_profile_assigns_document_roles_without_copying_idp_groups(self):
        definitions = self.env["res.users"]._usl_pocketid_profile_definitions()

        self.assertIn(
            "usl_documents.group_documents_manager",
            definitions["administrator"]["groups"],
        )
        self.assertIn(
            "usl_documents.group_documents_user",
            definitions["collaborator"]["groups"],
        )
        self.assertNotIn(
            "documents-users",
            definitions["collaborator"]["groups"],
        )

    def test_enabled_pocket_requires_durable_identity_before_verification(self):
        self._enable_pocket_provider()
        mapping = self.env["usl.paperless.user.mapping"].create(
            {
                "user_id": self.user.id,
                "paperless_user_id": 129,
                "paperless_username": "documents-user",
            },
        )

        action = mapping.with_user(self.manager).action_mark_verified()

        self.assertEqual(mapping.sync_state, "failed")
        self.assertIn("Pocket ID identity", mapping.last_error)
        self.assertEqual(action["params"]["type"], "danger")

    def test_verified_paperless_mapping_uses_same_pocket_identity(self):
        identity = self._pocket_identity()
        mapping = self.env["usl.paperless.user.mapping"].create(
            {
                "user_id": self.user.id,
                "paperless_user_id": 130,
                "paperless_username": "documents-user",
            },
        )

        with (
            patch.object(
                PaperlessClient,
                "get_user",
                return_value={
                    "id": 130,
                    "username": "documents-user",
                    "is_active": True,
                },
            ),
            patch.object(PaperlessClient, "set_document_permissions"),
        ):
            mapping.with_user(self.manager).action_mark_verified()

        self.assertEqual(mapping.oidc_identity_id, identity)
        self.assertEqual(
            mapping.oidc_subject_fingerprint,
            identity.subject_fingerprint,
        )
        self.assertEqual(mapping.sync_state, "synchronized")

    def test_disabling_pocket_identity_revokes_paperless_mapping(self):
        document = self._document(1415)
        identity = self._pocket_identity()
        mapping = self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 131,
                "paperless_username": "documents-user",
                "oidc_identity_id": identity.id,
                "sync_state": "synchronized",
            },
        )

        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            return_value={},
        ) as permission_call:
            identity.write({"active": False})

        self.assertEqual(mapping.sync_state, "failed")
        permission_call.assert_called_with(
            document.paperless_id,
            view_users=[],
            change_users=[],
        )

    def test_identity_verification_failure_remains_visible(self):
        mapping = self.env["usl.paperless.user.mapping"].create(
            {
                "user_id": self.user.id,
                "paperless_user_id": 29,
                "paperless_username": "documents-user",
            },
        )
        with patch.object(
            PaperlessClient,
            "get_user",
            side_effect=PaperlessError("Paperless rejected the identity"),
        ):
            action = mapping.with_user(self.manager).action_mark_verified()
        self.assertEqual(mapping.sync_state, "failed")
        self.assertEqual(mapping.last_error, "Paperless rejected the identity")
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "danger")

    def test_identity_change_returns_mapping_to_pending_and_revokes_access(self):
        document = self._document(415)
        mapping = self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 35,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            return_value={},
        ) as permission_call:
            mapping.with_user(self.manager).write(
                {"paperless_username": "renamed-user"},
            )
        self.assertEqual(mapping.sync_state, "pending")
        self.assertFalse(mapping.last_verified_at)
        permission_call.assert_called_with(
            document.paperless_id,
            view_users=[],
            change_users=[],
        )

    def test_company_access_loss_revokes_paperless_object_permission(self):
        document = self._document(410)
        self.env.ref("base.user_admin").write(
            {
                "group_ids": [
                    Command.unlink(
                        self.env.ref("usl_documents.group_documents_manager").id,
                    ),
                ],
            },
        )
        mapping = self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 31,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        self.assertTrue(mapping)
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            return_value={},
        ) as permission_call:
            self.user.write(
                {
                    "company_id": self.company_b.id,
                    "company_ids": [Command.set(self.company_b.ids)],
                },
            )
        permission_call.assert_called_with(
            document.paperless_id,
            view_users=[],
            change_users=[],
        )

    def test_synchronized_identity_without_documents_role_has_empty_access(self):
        user_without_access = mail_new_test_user(
            self.env,
            login="documents-no-role",
            name="Documents identity without role",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
            groups="base.group_user",
        )
        mapping = self._verified_mapping(
            {
                "user_id": user_without_access.id,
                "paperless_user_id": 41,
                "paperless_username": "documents-no-role",
                "sync_state": "synchronized",
            },
        )
        self.assertEqual(
            user_without_access._documents_visible_for_permission_sync(),
            {user_without_access.id: set()},
        )
        self.assertFalse(mapping._mapped_user_documents())
        user_without_access.write(
            {
                "group_ids": [
                    Command.link(self.env.ref("base.group_user").id),
                ],
            },
        )

    def test_noop_group_write_does_not_enqueue_permission_refresh(self):
        self._document(990413)
        self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 33,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            return_value={},
        ) as permission_call:
            self.user.write(
                {"group_ids": [Command.link(self.env.ref("base.group_user").id)]},
            )
        permission_call.assert_not_called()

    def test_manager_role_loss_revokes_paperless_change_permission(self):
        document = self._document(414)
        manager_group = self.env.ref("usl_documents.group_documents_manager")
        self.user.sudo().with_context(usl_documents_user_access_no_sync=True).write(
            {"group_ids": [Command.link(manager_group.id)]},
        )
        self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 34,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            return_value={},
        ) as permission_call:
            self.user.write(
                {"group_ids": [Command.unlink(manager_group.id)]},
            )
        permission_call.assert_called_with(
            document.paperless_id,
            view_users=[34],
            change_users=[],
        )

    def test_manager_role_loss_rolls_back_when_change_permission_revoke_fails(self):
        self._document(1414)
        manager_group = self.env.ref("usl_documents.group_documents_manager")
        self.user.sudo().with_context(usl_documents_user_access_no_sync=True).write(
            {"group_ids": [Command.link(manager_group.id)]},
        )
        self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 44,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with (
            patch.object(
                PaperlessClient,
                "set_document_permissions",
                side_effect=PaperlessUnavailable("offline"),
            ),
            self.assertRaisesRegex(UserError, "Access was not changed"),
        ):
            self.user.write({"group_ids": [Command.unlink(manager_group.id)]})

    def test_hr_role_loss_rolls_back_when_permission_revoke_fails(self):
        hr_group = self.env.ref("usl_documents.group_documents_hr")
        self.user.sudo().with_context(usl_documents_user_access_no_sync=True).write(
            {"group_ids": [Command.link(hr_group.id)]},
        )
        self._document(1415, confidentiality="hr", access_scope="company")
        self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 45,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with (
            patch.object(
                PaperlessClient,
                "set_document_permissions",
                side_effect=PaperlessUnavailable("offline"),
            ),
            self.assertRaisesRegex(UserError, "Access was not changed"),
        ):
            self.user.write({"group_ids": [Command.unlink(hr_group.id)]})

    def test_access_reduction_rolls_back_when_permission_revoke_fails(self):
        self._document(411)
        self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 32,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        with (
            patch.object(
                PaperlessClient,
                "set_document_permissions",
                side_effect=PaperlessUnavailable("offline"),
            ),
            self.assertRaisesRegex(UserError, "Access was not changed"),
        ):
            self.user.write(
                {
                    "company_id": self.company_b.id,
                    "company_ids": [Command.set(self.company_b.ids)],
                },
            )

    def test_retention_gates_permanent_trash_deletion_and_keeps_tombstone(self):
        document = self._document(
            412,
            availability_state="trashed",
        )
        document.with_user(self.manager).write(
            {
                "retention_hold": True,
                "deletion_reason": "Synthetic expired record",
            },
        )
        document.with_user(self.manager).action_approve_permanent_deletion()
        with self.assertRaisesRegex(UserError, "retention hold"):
            document.with_user(self.manager).permanently_delete_from_trash()
        document.with_user(self.manager).write({"retention_hold": False})
        with patch.object(
            PaperlessClient,
            "permanently_delete_trashed_documents",
            return_value={"result": "OK"},
        ) as deletion:
            document.with_user(self.manager).permanently_delete_from_trash()
        deletion.assert_called_once_with([412])
        self.assertEqual(document.availability_state, "permanently_deleted")
        self.assertTrue(document.permanently_deleted_at)
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
            side_effect=PaperlessUnavailable("already removed"),
        ):
            document.with_user(self.manager).action_sync_permissions()
        self.assertEqual(document.availability_state, "permanently_deleted")
        self.assertEqual(document.permission_sync_state, "pending")
        self.assertNotIn(
            document.id,
            [
                item["id"]
                for item in self.env["usl.document"].workspace_data(
                    workspace="all",
                )["documents"]
            ],
        )

    def test_trashed_document_defers_permission_sync_until_restore(self):
        document = self._document(
            1411,
            name="Archived contract in Trash",
            availability_state="trashed",
        )
        with patch.object(
            PaperlessClient,
            "set_document_permissions",
        ) as permission_call:
            document.with_user(self.manager).action_sync_permissions()
        permission_call.assert_not_called()
        self.assertEqual(document.permission_sync_state, "pending")
        self.assertFalse(document.permission_sync_error)
        self.assertFalse(document.permission_checked_at)

    def test_archive_binary_access_requires_synchronized_live_permissions(self):
        synchronized = self._document(1416)
        pending = self._document(1417, permission_sync_state="pending")
        failed = self._document(
            1418,
            availability_state="permission_error",
            permission_sync_state="failed",
        )
        trashed = self._document(
            1419,
            availability_state="trashed",
            permission_sync_state="pending",
        )
        inaccessible = self._document(1420, company_id=self.company_b.id)

        self.assertTrue(
            synchronized.with_user(self.user)._check_archive_binary_access(),
        )
        with self.assertRaisesRegex(AccessError, "still securing access"):
            pending.with_user(self.user)._check_archive_binary_access()
        with self.assertRaisesRegex(
            AccessError,
            "blocked until an administrator synchronizes",
        ):
            failed.with_user(self.user)._check_archive_binary_access()
        self.assertFalse(
            trashed.with_user(self.user)._check_archive_binary_access(),
        )

        user_model = self.env["usl.document"].with_user(self.user)
        by_id = {
            document.id: user_model._workspace_document_values(
                document.with_user(self.user),
            )
            for document in (pending, failed, trashed)
        }
        self.assertTrue(by_id[pending.id]["access_pending"])
        self.assertFalse(by_id[pending.id]["access_error"])
        self.assertFalse(by_id[failed.id]["access_pending"])
        self.assertTrue(by_id[failed.id]["access_error"])
        self.assertFalse(by_id[trashed.id]["access_pending"])
        self.assertFalse(by_id[trashed.id]["access_error"])

        controller = DocumentsController()
        with patch.object(
            documents_controller_module,
            "request",
            SimpleNamespace(env=self.env(user=self.user)),
        ):
            self.assertEqual(controller._document(synchronized.id), synchronized)
            for document in (pending, failed):
                with self.assertRaises(AccessError):
                    controller._document(document.id)
            self.assertIsNone(controller._document(inaccessible.id))
            self.assertIsNone(controller._document(trashed.id))
            self.assertIsNone(controller._document(999999999))

    def test_move_to_trash_records_actor(self):
        document = self._document(1412)
        with patch.object(
            PaperlessClient,
            "trash_document",
            return_value={},
        ) as trash:
            result = document.with_user(self.user).move_to_trash()
        trash.assert_called_once_with(1412)
        self.assertEqual(result["state"], "trashed")
        self.assertIn(document.name, result["message"])
        self.assertEqual(document.availability_state, "trashed")
        self.assertEqual(document.permission_sync_state, "pending")
        self.assertEqual(document.trashed_by_id, self.user)
        detail = document.with_user(self.manager).document_detail(document.id)
        self.assertEqual(detail["trashed_by"], self.user.display_name)

    def test_download_controller_uses_odoo_19_content_disposition_helper(self):
        disposition = documents_controller_module.content_disposition(
            "supplier invoice.pdf",
        )
        self.assertIn("attachment", disposition)
        self.assertIn("filename", disposition)

    def test_permission_sync_failure_blocks_paperless_deep_link(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "usl_documents.paperless_public_url", "https://documents.example.test",
        )
        document = self._document(
            111,
            permission_sync_state="failed",
        )
        self._verified_mapping(
            {
                "user_id": self.manager.id,
                "paperless_user_id": 84,
                "paperless_username": "admin",
                "sync_state": "synchronized",
            },
        )
        self.assertFalse(document.with_user(self.manager).paperless_url)
        with self.assertRaisesRegex(
            UserError, "access for this document needs attention",
        ):
            document.with_user(self.manager).action_open_paperless()

    def test_paperless_deep_link_explains_missing_personal_access(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "usl_documents.paperless_public_url", "https://documents.example.test",
        )
        document = self._document(184)

        self.assertFalse(document.with_user(self.user).paperless_url)
        with self.assertRaisesRegex(UserError, "not set up for your account"):
            document.with_user(self.user).action_open_paperless()
        form_arch = self.env.ref(
            "usl_documents.view_usl_document_form",
        ).arch_db
        self.assertIn('invisible="not paperless_url"', form_arch)

    def test_deep_link_requires_current_users_verified_individual_mapping(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "usl_documents.paperless_public_url", "https://documents.example.test",
        )
        document = self._document(185)
        self.assertFalse(document.with_user(self.user).paperless_url)
        self._verified_mapping(
            {
                "user_id": self.user.id,
                "paperless_user_id": 85,
                "paperless_username": "documents-user",
                "sync_state": "synchronized",
            },
        )
        document.invalidate_recordset(["paperless_url"])
        self.assertIn(
            "/accounts/login/?next=%2Fdocuments%2F185%2Fdetails",
            document.with_user(self.user).paperless_url,
        )
        action = document.with_user(self.user).action_open_paperless()
        self.assertEqual(action["target"], "new")
        self.assertEqual(action["url"], document.with_user(self.user).paperless_url)

    def test_cache_policy_and_direct_link_creation_are_not_client_writable(self):
        document = self._document(186)
        availability = self.env["usl.document"]._fields["availability_state"]
        self.assertTrue(availability.readonly)
        self.assertIn("Updated automatically", availability.help)
        self.assertIn(
            "supporting evidence",
            self.env["usl.document"]._fields["accounting_evidence"].help,
        )
        with self.assertRaises(AccessError):
            document.with_user(self.user).write({"name": "Spoofed Paperless title"})
        with self.assertRaises(AccessError):
            document.with_user(self.manager).write(
                {"availability_state": "processing"},
            )
        with self.assertRaises(AccessError):
            document.with_user(self.user).write({"confidentiality": "private"})
        with self.assertRaises(AccessError):
            document.with_user(self.user).with_context(
                usl_documents_cache_write=True,
            ).write({"name": "Spoofed through context"})
        with self.assertRaises(AccessError):
            document.with_user(self.user).with_context(
                usl_documents_policy_write=True,
            ).write({"confidentiality": "private"})
        with self.assertRaises(AccessError):
            self.env["usl.document.link"].with_user(self.user).create(
                {
                    "document_id": document.id,
                    "res_model": "res.partner",
                    "res_id": self.partner_a.id,
                    "record_name": self.partner_a.display_name,
                    "company_id": self.company_a.id,
                },
            )
        operation = self.env["usl.document.operation"].sudo().create(
            {
                "name": "trusted-operation.pdf",
                "state": "processing",
                "checksum": "1" * 64,
                "company_id": self.company_a.id,
                "user_id": self.user.id,
            },
        )
        with self.assertRaises(AccessError):
            self.env["usl.document.operation"].with_user(self.user).create(
                {
                    "name": "forged-operation.pdf",
                    "state": "processing",
                    "checksum": "2" * 64,
                    "company_id": self.company_a.id,
                },
            )
        with self.assertRaises(AccessError):
            operation.with_user(self.user).write({"state": "archived"})
        tag = self._tag(9186, "Protected cache identity")
        with self.assertRaises(AccessError):
            tag.with_user(self.user).with_context(
                usl_documents_cache_write=True,
            ).write({"paperless_id": 999999})
        personal = self.env["usl.document.smart.view"].with_user(self.user).create(
            {"name": "Private search"},
        )
        with self.assertRaises(AccessError):
            personal.with_user(self.user).with_context(
                usl_documents_archive_view_sync=True,
            ).write({"paperless_id": 12345})

    def test_integrity_manifest_reports_versions_links_and_checksums(self):
        document = self._document(112, checksum="d" * 64)
        document.link_to_record("res.partner", self.partner_a.id)
        document.with_context(usl_documents_cache_write=True).write(
            {"availability_state": "trashed"},
        )
        self._document(
            113,
            checksum="e" * 64,
            availability_state="permanently_deleted",
            permission_sync_state="failed",
        )
        with (
            patch.object(
                PaperlessClient,
                "compatibility",
                return_value={
                    "server_version": "3.0.5",
                    "api_version": "10",
                    "document_count": 0,
                },
            ),
            patch.object(
                PaperlessClient,
                "list_documents",
                return_value={
                    "count": 0,
                    "next": None,
                    "results": [],
                },
            ),
            patch.object(
                PaperlessClient,
                "list_trashed_documents",
                return_value=[
                    {
                        "id": 112,
                        "checksum": "d" * 64,
                        "versions": [],
                    },
                ],
            ),
        ):
            manifest = self.env["usl.document"].integrity_manifest("qa-backup")
        self.assertEqual(manifest["schema"], "usl-documents-integrity-v1")
        self.assertEqual(manifest["backup_id"], "qa-backup")
        self.assertEqual(manifest["paperless_version"], "3.0.5")
        self.assertEqual(manifest["paperless_trash_count"], 1)
        self.assertEqual(manifest["paperless_total_count"], 1)
        self.assertEqual(manifest["permanent_deletion_tombstone_count"], 1)
        self.assertEqual(manifest["permanently_deleted_paperless_ids"], [113])
        self.assertFalse(manifest["missing_document_ids"])
        self.assertFalse(manifest["permission_sync_failures"])
        self.assertTrue(manifest["integrity_ok"])
        self.assertGreaterEqual(manifest["relationship_count"], 1)
        self.assertIn(
            "d" * 64,
            [item["checksum"] for item in manifest["representative_checksums"]],
        )


@tagged("post_install", "-at_install", "usl_documents")
class TestPaperlessClientContract(TransactionCase):
    def test_simple_text_search_does_not_use_advanced_query_syntax(self):
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            return_value=({"count": 0, "results": []}, {}),
        ) as request:
            client.search("actions avant la livraison d'octobre")

        self.assertEqual(
            request.call_args.kwargs["query"],
            {
                "page": 1,
                "page_size": 50,
                "text": "actions avant la livraison d'octobre",
            },
        )

    def test_semantic_search_never_sends_an_unscoped_service_request(self):
        client = PaperlessClient(self.env)
        with patch.object(client, "_request") as request:
            empty = client.semantic_search("meaning", document_ids=[])
        self.assertEqual(empty, {"results": [], "warnings": []})
        request.assert_not_called()

    def test_scoped_search_posts_scope_once_and_briefly_reuses_result(self):
        client = PaperlessClient(self.env)
        PaperlessClient._scoped_search_cache.clear()
        response = {
            "results": [{"id": 7, "rank": 1}],
            "truncated": False,
        }
        with patch.object(
            client,
            "_request",
            return_value=(response, {}),
        ) as request:
            first = client.scoped_search(
                "invoice reference",
                document_ids=range(1, 1002),
            )
            second = client.scoped_search(
                "invoice reference",
                document_ids=range(1, 1002),
            )

        self.assertEqual(first, second)
        request.assert_called_once()
        self.assertEqual(
            request.call_args.args,
            ("POST", "/api/documents/scoped_search/"),
        )
        self.assertEqual(len(request.call_args.kwargs["body"]["document_ids"]), 1001)

    def test_scoped_search_cache_isolated_by_authorization_scope(self):
        client = PaperlessClient(self.env)
        PaperlessClient._scoped_search_cache.clear()
        with patch.object(
            client,
            "_request",
            return_value=({"results": [], "truncated": False}, {}),
        ) as request:
            client.scoped_search("same words", document_ids=[1])
            client.scoped_search("same words", document_ids=[2])

        self.assertEqual(request.call_count, 2)

    def test_semantic_search_chunks_large_authorized_scopes(self):
        client = PaperlessClient(self.env)
        PaperlessClient._semantic_search_cache.clear()

        def response(_method, _path, *, body):
            document_id = body["document_ids"][0]
            return (
                {
                    "results": [
                        {
                            "id": document_id,
                            "rank": 1,
                            "similarity": float(document_id),
                        },
                    ],
                    "warnings": [],
                },
                {},
            )

        with patch.object(client, "_request", side_effect=response) as request:
            result = client.semantic_search(
                "meaning",
                document_ids=range(1, 10002),
                limit=5,
            )
        self.assertEqual(request.call_count, 2)
        self.assertEqual(
            len(request.call_args_list[0].kwargs["body"]["document_ids"]),
            10000,
        )
        self.assertEqual(
            request.call_args_list[1].kwargs["body"]["document_ids"],
            [10001],
        )
        self.assertEqual([item["id"] for item in result["results"]], [10001, 1])

    def test_semantic_search_briefly_reuses_the_exact_authorized_request(self):
        client = PaperlessClient(self.env)
        PaperlessClient._semantic_search_cache.clear()
        response = {
            "results": [{"id": 7, "rank": 1, "similarity": 0.8}],
            "warnings": [],
        }
        with patch.object(client, "_request", return_value=(response, {})) as request:
            first = client.semantic_search("meaning", document_ids=[7, 8])
            second = client.semantic_search("meaning", document_ids=[7, 8])

        self.assertEqual(first, second)
        request.assert_called_once()

    def test_semantic_search_cache_isolated_by_authorization_scope(self):
        client = PaperlessClient(self.env)
        PaperlessClient._semantic_search_cache.clear()
        with patch.object(
            client,
            "_request",
            return_value=({"results": [], "warnings": []}, {}),
        ) as request:
            client.semantic_search("same meaning", document_ids=[1])
            client.semantic_search("same meaning", document_ids=[2])

        self.assertEqual(request.call_count, 2)

    def test_semantic_facets_cannot_override_authorized_scope(self):
        client = PaperlessClient(self.env)
        with (
            patch.object(client, "_request") as request,
            self.assertRaises(PaperlessError),
        ):
            client.semantic_search(
                "meaning",
                document_ids=[1],
                facets={"document_ids": [2]},
            )
        request.assert_not_called()

    def test_multipart_headers_reject_filename_and_content_type_injection(self):
        self.assertEqual(
            PaperlessClient._multipart_filename('invoice"\r\nX-Evil: yes.pdf'),
            "invoice'__X-Evil: yes.pdf",
        )
        self.assertEqual(
            PaperlessClient._multipart_content_type(
                "application/pdf\r\nX-Evil: yes",
            ),
            "application/octet-stream",
        )
        self.assertEqual(
            PaperlessClient._multipart_content_type("application/pdf"),
            "application/pdf",
        )
        self.assertEqual(
            PaperlessClient._multipart_text("Invoice\r\nX-Evil: yes"),
            "Invoice  X-Evil: yes",
        )

    def test_multipart_upload_includes_context_metadata(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_str("usl_documents.paperless_url", "https://paperless.test")
        params.set_str("usl_documents.paperless_token", "test-token")
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps("task-42").encode()
        with patch(
            "odoo.addons.usl_documents.models.paperless_client.urllib.request.urlopen",
            return_value=response,
        ) as urlopen:
            task_id = PaperlessClient(self.env).upload_multipart(
                b"invoice",
                "invoice.pdf",
                "application/pdf",
                title="Supplier invoice",
                created="2026-08-13",
                correspondent_id=12,
                document_type_id=34,
                tag_ids=[8, 7, 8],
            )
        self.assertEqual(task_id, "task-42")
        body = urlopen.call_args.args[0].data
        self.assertIn(b'name="created"\r\n\r\n2026-08-13', body)
        self.assertIn(b'name="correspondent"\r\n\r\n12', body)
        self.assertIn(b'name="document_type"\r\n\r\n34', body)
        self.assertEqual(body.count(b'name="tags"'), 2)

    def test_multipart_upload_reports_bounded_paperless_error_detail(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_str("usl_documents.paperless_url", "https://paperless.test")
        params.set_str("usl_documents.paperless_token", "test-token")
        error = urllib.error.HTTPError(
            "https://paperless.test/api/documents/post_document/",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"document_type":["Invalid pk 15."]}'),
        )

        with (
            patch(
                "odoo.addons.usl_documents.models.paperless_client.urllib.request.urlopen",
                side_effect=error,
            ),
            self.assertRaisesRegex(
                PaperlessError,
                r'400.*"document_type".*Invalid pk 15',
            ),
        ):
            PaperlessClient(self.env).upload_multipart(
                b"invoice",
                "invoice.pdf",
                "application/pdf",
            )

    def test_invalid_json_response_fails_as_api_compatibility_error(self):
        with self.assertRaises(PaperlessCompatibilityError):
            PaperlessClient._decode_json(b"{not valid JSON")

    def test_api_v10_and_server_3_are_explicitly_qualified(self):
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            return_value=(
                {"count": 2},
                {"x-api-version": "10", "x-version": "3.0.5"},
            ),
        ):
            result = client.compatibility()
        self.assertEqual(result["api_version"], "10")
        self.assertEqual(result["server_version"], "3.0.5")

    def test_unsupported_api_or_major_version_fails_clearly(self):
        client = PaperlessClient(self.env)
        with (
            patch.object(
                client,
                "_request",
                return_value=(
                    {"count": 0},
                    {"X-Api-Version": "9", "X-Version": "3.0.5"},
                ),
            ),
            self.assertRaises(PaperlessCompatibilityError),
        ):
            client.compatibility()
        with (
            patch.object(
                client,
                "_request",
                return_value=(
                    {"count": 0},
                    {"X-Api-Version": "10", "X-Version": "4.0.0"},
                ),
            ),
            self.assertRaises(PaperlessCompatibilityError),
        ):
            client.compatibility()

    def test_unconfigured_client_fails_without_affecting_odoo(self):
        params = self.env["ir.config_parameter"].sudo()
        params.set_str("usl_documents.paperless_url", "")
        params.set_str("usl_documents.paperless_token", "")
        with self.assertRaises(PaperlessUnavailable):
            PaperlessClient(self.env).list_documents()

    def test_plain_text_previews_are_safe_inline_html(self):
        content, content_type = DocumentsController._browser_preview(
            b"<script>alert('unsafe')</script> Supplier evidence",
            "text/plain",
        )
        self.assertEqual(content_type, "text/html; charset=utf-8")
        self.assertIn(b"&lt;script&gt;", content)
        self.assertNotIn(b"<script>", content)
        self.assertIn(b"Supplier evidence", content)

    def test_image_previews_use_the_original_archive_binary(self):
        client = MagicMock()
        client.download.return_value = (b"jpeg", {"Content-Type": "image/jpeg"})

        content = DocumentsController._preview_content(
            client,
            82,
            "version-3",
            "image/jpeg",
        )

        self.assertEqual(content[0], b"jpeg")
        client.download.assert_called_once_with(
            82,
            version_id="version-3",
            original=True,
        )
        client.preview.assert_not_called()

    def test_active_preview_types_cannot_execute_in_odoo_origin(self):
        content, content_type = DocumentsController._browser_preview(
            b"<script>alert('unsafe')</script>",
            "application/xhtml+xml",
        )
        self.assertEqual(content_type, "text/html; charset=utf-8")
        self.assertIn(b"&lt;script&gt;", content)
        content, content_type = DocumentsController._browser_preview(
            b"<svg onload=\"alert('unsafe')\"/>",
            "image/svg+xml",
        )
        self.assertEqual(content_type, "application/octet-stream")

    def test_metadata_catalog_crud_uses_supported_endpoints(self):
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            side_effect=[
                (
                    {
                        "next": None,
                        "results": [
                            {
                                "id": 41,
                                "name": "Contracts",
                                "matching_algorithm": 6,
                            },
                        ],
                    },
                    {},
                ),
                ({"id": 42, "name": "Legal"}, {}),
                ({"id": 42, "name": "Legal records"}, {}),
                ({}, {}),
            ],
        ) as request:
            self.assertEqual(client.list_metadata("tags")[0]["id"], 41)
            client.create_metadata("tags", {"name": "Legal"})
            client.update_metadata("tags", 42, {"name": "Legal records"})
            client.delete_metadata("tags", 42)
        self.assertEqual(
            [call.args[:2] for call in request.call_args_list],
            [
                ("GET", "/api/tags/"),
                ("POST", "/api/tags/"),
                ("PATCH", "/api/tags/42/"),
                ("DELETE", "/api/tags/42/"),
            ],
        )

    def test_custom_fields_use_supported_catalog_endpoint(self):
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            side_effect=[
                (
                    {
                        "next": None,
                        "results": [
                            {
                                "id": 7,
                                "name": "Invoice reference",
                                "data_type": "string",
                            },
                        ],
                    },
                    {},
                ),
                (
                    {
                        "id": 8,
                        "name": "Gross amount",
                        "data_type": "monetary",
                    },
                    {},
                ),
                ({}, {}),
            ],
        ) as request:
            self.assertEqual(client.list_custom_fields()[0]["id"], 7)
            created = client.create_custom_field(
                {"name": "Gross amount", "data_type": "monetary"},
            )
            client.delete_custom_field(7)
        self.assertEqual(created["id"], 8)
        self.assertEqual(
            [call.args[:2] for call in request.call_args_list],
            [
                ("GET", "/api/custom_fields/"),
                ("POST", "/api/custom_fields/"),
                ("DELETE", "/api/custom_fields/7/"),
            ],
        )

    def test_saved_views_and_trash_use_supported_endpoints(self):
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            side_effect=[
                ({"next": None, "results": [{"id": 51, "name": "Contracts"}]}, {}),
                ({"id": 52, "name": "Tax"}, {}),
                ({"id": 52, "name": "Tax filings"}, {}),
                ({}, {}),
                ({"next": None, "results": [{"id": 333}]}, {}),
                ({"result": "OK", "doc_ids": [333]}, {}),
                ({"result": "OK", "doc_ids": [334]}, {}),
            ],
        ) as request:
            self.assertEqual(client.list_saved_views()[0]["id"], 51)
            client.create_saved_view({"name": "Tax", "filter_rules": []})
            client.update_saved_view(52, {"name": "Tax filings"})
            client.delete_saved_view(52)
            self.assertEqual(client.list_trashed_documents()[0]["id"], 333)
            restored = client.restore_trashed_documents([333])
            emptied = client.permanently_delete_trashed_documents([334])
        self.assertEqual(restored["result"], "OK")
        self.assertEqual(emptied["result"], "OK")
        self.assertEqual(
            [call.args[:2] for call in request.call_args_list],
            [
                ("GET", "/api/saved_views/"),
                ("POST", "/api/saved_views/"),
                ("PATCH", "/api/saved_views/52/"),
                ("DELETE", "/api/saved_views/52/"),
                ("GET", "/api/trash/"),
                ("POST", "/api/trash/"),
                ("POST", "/api/trash/"),
            ],
        )
        self.assertEqual(
            request.call_args_list[-1].kwargs["body"]["action"],
            "empty",
        )

    def test_fail_closed_workflow_uses_supported_api_for_every_channel(self):
        self.env["ir.config_parameter"].sudo().set_int(
            "usl_documents.paperless_service_user_id", 42,
        )
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            side_effect=[
                ({"results": []}, {}),
                (
                    {
                        "id": 7,
                        "name": client.FAIL_CLOSED_WORKFLOW_NAME,
                    },
                    {},
                ),
            ],
        ) as request:
            result = client.ensure_fail_closed_ingestion_policy()
        self.assertTrue(result["created"])
        self.assertFalse(result["updated"])
        method, path = request.call_args_list[1].args
        payload = request.call_args_list[1].kwargs["body"]
        self.assertEqual((method, path), ("POST", "/api/workflows/"))
        self.assertEqual(payload["triggers"][0]["sources"], [1, 2, 3, 4])
        self.assertEqual(payload["actions"][0]["assign_owner"], 42)
        self.assertEqual(payload["actions"][0]["assign_view_users"], [])

    def test_fail_closed_workflow_is_a_noop_when_policy_already_matches(self):
        self.env["ir.config_parameter"].sudo().set_int(
            "usl_documents.paperless_service_user_id", 42,
        )
        client = PaperlessClient(self.env)
        workflow = {
            "id": 7,
            "name": client.FAIL_CLOSED_WORKFLOW_NAME,
            "order": -1000,
            "enabled": True,
            "triggers": [
                {
                    "id": 11,
                    "type": 1,
                    "sources": [4, 2, 1, 3],
                    "filter_filename": "*",
                    "matching_algorithm": 0,
                },
            ],
            "actions": [
                {
                    "id": 12,
                    "type": 1,
                    "assign_owner": 42,
                    "assign_view_users": [],
                    "assign_view_groups": [],
                    "assign_change_users": [],
                    "assign_change_groups": [],
                    "remove_all_permissions": False,
                },
            ],
        }
        with patch.object(
            client,
            "_request",
            return_value=({"results": [workflow]}, {}),
        ) as request:
            result = client.ensure_fail_closed_ingestion_policy()

        self.assertFalse(result["created"])
        self.assertFalse(result["updated"])
        request.assert_called_once_with(
            "GET",
            "/api/workflows/",
            query={
                "name__iexact": client.FAIL_CLOSED_WORKFLOW_NAME,
                "page_size": 20,
            },
        )

    def test_fail_closed_workflow_repairs_drift(self):
        self.env["ir.config_parameter"].sudo().set_int(
            "usl_documents.paperless_service_user_id", 42,
        )
        client = PaperlessClient(self.env)
        with patch.object(
            client,
            "_request",
            side_effect=[
                (
                    {
                        "results": [
                            {
                                "id": 7,
                                "name": client.FAIL_CLOSED_WORKFLOW_NAME,
                                "order": 0,
                                "enabled": False,
                                "triggers": [],
                                "actions": [],
                            },
                        ],
                    },
                    {},
                ),
                (
                    {
                        "id": 7,
                        "name": client.FAIL_CLOSED_WORKFLOW_NAME,
                    },
                    {},
                ),
            ],
        ) as request:
            result = client.ensure_fail_closed_ingestion_policy()

        self.assertFalse(result["created"])
        self.assertTrue(result["updated"])
        self.assertEqual(
            request.call_args_list[1].args,
            ("PUT", "/api/workflows/7/"),
        )
        self.assertEqual(
            request.call_args_list[1].kwargs["body"]["actions"][0][
                "assign_owner"
            ],
            42,
        )
