"""One archived copy per file, one level per file, and no lost relationship."""

import base64
import hashlib
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

from odoo import Command, api
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.mail.tests.common import mail_new_test_user
from odoo.addons.usl_documents.models.paperless_client import PaperlessClient

CONTENT = b"%PDF-1.4 synthetic file that is archived once"
CHECKSUM = hashlib.sha256(CONTENT).hexdigest()


@tagged("post_install", "-at_install", "usl_documents")
class TestSingleCopy(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The assertions compare English text, whatever the default language is.
        cls.env = cls.env(context={**cls.env.context, "lang": "en_US"})
        cls.company = cls.env.company
        cls.manager = cls.env.ref("base.user_admin")
        cls.manager.lang = "en_US"
        cls.user = cls._person("copy-user", "project.group_project_user")
        cls.colleague = cls._person("copy-colleague", "project.group_project_user")
        cls.partner = cls.env["res.partner"].create(
            {"name": "Copy Supplier", "company_id": cls.company.id},
        )
        cls.project = cls.env["project.project"].create(
            {"name": "Copy Project", "privacy_visibility": "employees"},
        )
        cls.task = cls.env["project.task"].create(
            {"name": "Copy Task", "project_id": cls.project.id},
        )
        cls.hidden_task = cls.env["project.task"].create(
            {
                "name": "Hidden Task",
                "project_id": cls.env["project.project"].create(
                    {"name": "Hidden Project", "privacy_visibility": "followers"},
                ).id,
            },
        )

    @classmethod
    def _person(cls, login, *groups):
        return mail_new_test_user(
            cls.env,
            login=login,
            name=login,
            lang="en_US",
            company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)],
            groups=",".join(("usl_documents.group_documents_user", *groups)),
        )

    def _document(self, paperless_id=7001, **values):
        return self.env["usl.document"].create(
            {
                "name": "Existing statement",
                "paperless_id": paperless_id,
                "company_id": self.company.id,
                "confidentiality": "internal",
                "review_state": "classified",
                "permission_sync_state": "synchronized",
                "checksum": CHECKSUM,
                "metadata_hash": "0" * 64,
                **values,
            },
        )

    @contextmanager
    def _archive(self):
        """Replace Paperless; yield the call that sends a file to it."""
        ids = iter(range(8000, 9000))

        def create_metadata(_client, _endpoint, values):
            return {"id": next(ids), **values}

        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient, "create_metadata", autospec=True,
                side_effect=create_metadata,
            ),
            patch.object(
                PaperlessClient, "set_document_permissions", return_value={},
            ),
            patch.object(PaperlessClient, "trash_document", return_value={}),
            patch.object(
                PaperlessClient, "upload_multipart", return_value="task-copy",
            ) as upload,
        ):
            yield upload

    def _upload(self, user=None, record=None, *, env=None, **values):
        documents = (
            self.env["usl.document"].with_user(user or self.user)
            if env is None
            else env
        )
        if record is not None:
            values.update(res_model=record._name, res_id=record.id)
        return documents.upload_from_odoo(
            "statement.pdf",
            base64.b64encode(CONTENT).decode(),
            "application/pdf",
            **values,
        )

    def _operation(self, result, user=None):
        return self.env["usl.document.operation"].with_user(
            user or self.user,
        ).browse(result["operation_id"])

    def _queued_attachment(self, record, user=None):
        attachment = self.env["ir.attachment"].with_user(user or self.user).create(
            {
                "name": "attached.pdf",
                "raw": CONTENT,
                "mimetype": "application/pdf",
                "res_model": record._name,
                "res_id": record.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        return attachment, operation

    def _links(self, document):
        return {
            (link.res_model, link.res_id)
            for link in document.sudo().link_ids.filtered("active")
        }

    # One copy ---------------------------------------------------------------

    def test_visible_file_is_held_with_its_existing_document(self):
        document = self._document()
        with self._archive() as upload:
            result = self._upload(
                env=self.env["usl.document"]
                .with_user(self.user)
                .with_context(lang="fr_FR"),
                confidentiality="accounting",
            )

        upload.assert_not_called()
        self.assertEqual(result["state"], "duplicate")
        self.assertEqual(result["status_label"], "Attention requise")
        self.assertEqual(result["existing_document_id"], document.id)
        # Callers read document_id as "archived there".
        self.assertFalse(result["document_id"])
        self.assertEqual(
            result["message"],
            "Ce fichier n’a pas été archivé une deuxième fois\u00a0: "
            "«\u00a0Existing statement\u00a0» le contient déjà.",
        )
        self.assertFalse(result["can_attach"])
        self.assertEqual(document.confidentiality, "internal")

    def test_held_file_is_attached_to_its_record_on_request(self):
        document = self._document()
        with self._archive() as upload:
            result = self._upload(record=self.task, confidentiality="accounting")
            self.assertEqual(result["state"], "duplicate")
            self.assertTrue(result["can_attach"])
            self.assertFalse(self._links(document))
            self.assertEqual(
                [
                    item["id"]
                    for item in self.env["usl.document"]
                    .with_user(self.user)
                    .workspace_data(
                        linked_model="project.task", linked_id=self.task.id,
                    )["failed_operations"]
                ],
                [result["operation_id"]],
            )
            attached = self._operation(result).action_attach_existing()

        upload.assert_not_called()
        self.assertEqual(attached["document_id"], document.id)
        self.assertEqual(
            self._links(document),
            {
                ("project.task", self.task.id),
                ("project.project", self.project.id),
            },
        )
        # The stricter level of the two applies, and the receipt says so.
        self.assertEqual(document.confidentiality, "accounting")
        self.assertEqual(attached["confidentiality"], "accounting")
        operation = self._operation(result)
        self.assertEqual(
            (operation.state, operation.document_id), ("archived", document),
        )
        with self.assertRaises(UserError):
            operation.action_attach_existing()

    def test_a_link_made_by_hand_settles_the_held_upload(self):
        document = self._document()
        with self._archive():
            result = self._upload(record=self.task)
            document.with_user(self.user).link_to_record("project.task", self.task.id)
        self.assertEqual(self._operation(result).state, "archived")

    def test_only_the_uploader_or_an_administrator_attaches(self):
        self._document()
        with self._archive():
            result = self._upload(record=self.task)
            with self.assertRaises(AccessError):
                self._operation(result, self.colleague).action_attach_existing()
            self._operation(result, self.manager).action_attach_existing()
        self.assertEqual(self._operation(result).state, "archived")

    def test_hidden_document_is_never_named_and_an_administrator_can_attach_it(self):
        document = self._document(
            name="Secret name", access_scope="linked_record",
        )
        document.link_to_record("project.task", self.hidden_task.id)
        self.assertFalse(document.with_user(self.user).has_access("read"))
        with self._archive() as upload:
            result = self._upload(record=self.task)
            upload.assert_not_called()
            self.assertEqual(result["state"], "duplicate")
            self.assertNotIn("Secret name", str(result))
            self.assertFalse(result["existing_document_id"])
            self.assertIn("administrator", result["message"])
            self.assertFalse(self._operation(result).document_id)
            with self.assertRaises(UserError):
                self._operation(result).action_attach_existing()
            seen = self._operation(result, self.manager)._workspace_values()
            self.assertEqual(seen["existing_document_id"], document.id)
            self._operation(result, self.manager).action_attach_existing()
        self.assertIn(("project.task", self.task.id), self._links(document))
        self.assertTrue(document.with_user(self.user).has_access("read"))

    def test_administrator_uploads_are_held_too(self):
        document = self._document()
        with self._archive() as upload:
            result = self._upload(self.manager, confidentiality="accounting")
        upload.assert_not_called()
        self.assertEqual(result["existing_document_id"], document.id)

    def test_service_upload_is_held_and_says_what_to_do(self):
        self._document()
        with self._archive() as upload:
            result = self._upload(
                env=self.env["usl.document"].sudo(), confidentiality="accounting",
            )
        upload.assert_not_called()
        self.assertEqual(result["state"], "duplicate")
        self.assertFalse(result["document_id"])
        self.assertIn("must link that document", result["message"])

    def test_queued_attachment_is_held_until_the_uploader_attaches(self):
        document = self._document()
        self.user.lang = "fr_FR"
        attachment, operation = self._queued_attachment(self.task)
        with self._archive() as upload:
            operation._process_native_attachment()
            upload.assert_not_called()
            self.assertEqual(operation.state, "duplicate")
            # The queue explains it in the language of the uploader.
            self.assertIn("une deuxième fois", operation.error_message)
            self.assertNotIn(document.name, operation.error_message)

            def issues(user):
                self.task.invalidate_recordset()
                return self.task.with_user(user).document_archive_failure_count

            # Only those who can decide see an issue on the record.
            self.assertEqual(
                [issues(person) for person in (self.user, self.manager, self.colleague)],
                [1, 1, 0],
            )
            detail = (
                self.env["ir.attachment"]
                .with_user(self.user)
                .get_keep_in_documents_details(attachment.ids)[str(attachment.id)]
            )
            self.assertEqual(detail["document_id"], document.id)
            self.assertNotIn("can_remove_from_record", detail)
            action = attachment.with_user(self.user).action_open_in_documents()
            self.assertEqual(action["params"]["initial_document_id"], document.id)

            operation.with_user(self.user).action_attach_existing()
        self.assertEqual(operation.state, "archived")
        self.assertEqual(attachment.usl_documents_ledger_state, "archived_background")
        self.assertIn(("project.task", self.task.id), self._links(document))
        self.assertEqual(issues(self.user), 0)

    def test_held_attachment_never_names_the_document_to_another_reader(self):
        document = self._document(name="Secret name", confidentiality="hr")
        hr_person = self._person(
            "copy-hr",
            "project.group_project_user",
            "usl_documents.group_documents_hr",
        )
        attachment, operation = self._queued_attachment(self.task, hr_person)
        with self._archive():
            operation._process_native_attachment()
        own = (
            self.env["ir.attachment"]
            .with_user(hr_person)
            .get_keep_in_documents_details(attachment.ids)[str(attachment.id)]
        )
        self.assertEqual(own["document_id"], document.id)
        self.assertIn("Secret name", own["error"])
        detail = (
            self.env["ir.attachment"]
            .with_user(self.colleague)
            .get_keep_in_documents_details(attachment.ids)[str(attachment.id)]
        )
        self.assertEqual(detail["state"], "duplicate")
        self.assertNotIn("Secret name", str(detail))
        self.assertFalse(detail["document_id"])

    def test_file_already_on_the_record_needs_no_decision(self):
        document = self._document()
        document.link_to_record("project.task", self.task.id)
        with (
            self._archive() as upload,
            patch.object(
                PaperlessClient,
                "update_document_metadata",
                return_value={"id": document.paperless_id, "title": document.name},
            ),
        ):
            result = self._upload(record=self.task, confidentiality="accounting")
        upload.assert_not_called()
        self.assertEqual(result["document_id"], document.id)
        self.assertEqual(result["confidentiality"], "accounting")

    def test_second_upload_waits_for_the_first_one(self):
        with self._archive() as upload:
            first = self._upload()
            second = self._upload(self.colleague, confidentiality="accounting")
            _attachment, queued = self._queued_attachment(self.task)
            queued._process_native_attachment()
        upload.assert_called_once()
        self.assertEqual(first["state"], "processing")
        self.assertEqual(second["state"], "duplicate")
        self.assertIn("still in progress", second["message"])
        self.assertEqual(queued.state, "pending")
        # The first upload is archived now: the second one finds its document.
        document = self._document()
        self.assertEqual(
            self._operation(second, self.colleague)
            ._workspace_values()["existing_document_id"],
            document.id,
        )

    def test_a_held_upload_fails_when_the_first_one_fails(self):
        with self._archive():
            first = self._upload()
            second = self._upload(self.colleague, self.task)
        self.assertTrue(second["waiting"])
        self._operation(first).sudo().state = "failed"
        held = self._operation(second, self.colleague)
        self.assertEqual(held._workspace_values()["state"], "failed")
        held.sudo()._follow_first_upload()
        self.assertEqual(held.state, "failed")
        self.assertIn("Upload the file again", held.error_message)
        with self._archive() as upload:
            again = self._upload(self.colleague, self.task)
        upload.assert_called_once()
        self.assertEqual(again["state"], "processing")

    def test_file_in_trash_is_restored_instead_of_uploaded(self):
        self._document(availability_state="trashed")
        with self._archive() as upload, self.assertRaisesRegex(UserError, "in Trash"):
            self._upload()
        upload.assert_not_called()

    # What the uploader learns -----------------------------------------------

    def _stored(self, operation, user):
        """Read the raw fields in a new request, as any client can do."""
        self.env.invalidate_all()
        self.env.transaction.invalidate_access_cache()
        return operation.with_user(user).read(
            ["state", "document_id", "target_document_id", "error_message"],
        )[0]

    def _assert_settled_without_a_name(self, document, *held):
        self.env.invalidate_all()
        self.assertIn(("project.task", self.task.id), self._links(document))
        self.assertFalse(document.with_user(self.colleague).has_access("read"))
        for operation in held:
            stored = self._stored(operation, self.colleague)
            self.assertEqual(stored["state"], "archived")
            self.assertFalse(stored["document_id"])
            values = operation.with_user(self.colleague)._workspace_values()
            self.assertNotIn("Restricted", str(stored) + str(values))
            self.assertFalse(values["document_id"])
            self.assertEqual(values["confidentiality"], "internal")

    def _settle_by_hand(self, level):
        if level == "hr":
            self.user.group_ids += self.env.ref("usl_documents.group_documents_hr")
        document = self._restricted_document(level, self.user)
        with self._archive():
            result = self._upload(self.colleague, self.task)
            attachment, queued = self._queued_attachment(self.task, self.colleague)
            queued._process_native_attachment()
            document.with_user(self.user).link_to_record("project.task", self.task.id)
        self._assert_settled_without_a_name(
            document, self._operation(result, self.colleague), queued,
        )
        detail = (
            self.env["ir.attachment"]
            .with_user(self.colleague)
            .get_keep_in_documents_details(attachment.ids)[str(attachment.id)]
        )
        self.assertNotIn("Restricted", str(detail))
        with self.assertRaises(UserError):
            attachment.with_user(self.colleague).action_open_in_documents()
        self.assertNotIn(("project.project", self.project.id), self._links(document))

    def test_a_link_to_an_hr_document_keeps_the_rights_of_the_uploader(self):
        self._settle_by_hand("hr")

    def test_a_link_to_a_private_document_keeps_the_rights_of_the_uploader(self):
        self._settle_by_hand("private")

    def test_a_held_message_never_stores_the_name_of_the_document(self):
        document = self._document(name="Restricted later")
        with self._archive():
            result = self._upload(record=self.task)
            _attachment, queued = self._queued_attachment(self.task)
            queued._process_native_attachment()
        self.assertIn("Restricted later", result["message"])
        operations = self._operation(result) | queued.with_user(self.user)
        for operation in operations:
            self.assertIn("Restricted later", operation._workspace_values()["error"])
        document.with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr", "access_scope": "company"},
        )
        for operation in operations:
            stored = self._stored(operation, self.user)
            self.assertNotIn("Restricted later", str(stored))
            self.assertNotIn("Restricted later", str(operation._workspace_values()))

    def test_a_followed_upload_stores_no_name(self):
        with self._archive():
            self._upload()
            second = self._upload(self.colleague, self.task)
        self._document(name="Restricted later")
        held = self._operation(second, self.colleague)
        held.sudo()._follow_first_upload()
        self.assertFalse(held.sudo().context_json.get("waits_for_upload"))
        self.assertNotIn("Restricted later", str(self._stored(held, self.colleague)))
        self.assertIn("Restricted later", held._workspace_values()["error"])

    def test_a_file_in_trash_is_only_mentioned_to_its_readers(self):
        with self._archive():
            first = self._upload(confidentiality="private")
            _attachment, queued = self._queued_attachment(self.task, self.colleague)
        own = self._operation(first).sudo()
        fingerprint = own.metadata_hash
        own.unlink()
        document = self._restricted_document(
            "private",
            self.user,
            metadata_hash=fingerprint,
            availability_state="trashed",
        )
        with self._archive() as upload:
            with self.assertRaisesRegex(UserError, "in Trash"):
                self._upload(confidentiality="private")
            upload.assert_not_called()
            result = self._upload(self.colleague, confidentiality="private")
            upload.assert_called_once()
            self.assertEqual(result["state"], "processing")
        self._operation(result, self.colleague).sudo().unlink()
        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"metadata_hash": queued.metadata_hash},
        )
        with self._archive() as upload:
            queued._process_native_attachment()
            upload.assert_called_once()
        self.assertEqual(queued.state, "processing")
        self.assertFalse(queued.review_reason)

    def test_a_link_made_by_hand_links_the_project_too(self):
        document = self._document()
        with self._archive():
            self._upload(record=self.task)
            document.with_user(self.user).link_to_record("project.task", self.task.id)
        self.assertEqual(
            self._links(document),
            {
                ("project.task", self.task.id),
                ("project.project", self.project.id),
            },
        )

    # Waiting ----------------------------------------------------------------

    def test_an_upload_that_stopped_while_sending_blocks_nobody(self):
        with self._archive():
            first = self._upload()
            second = self._upload(self.colleague, self.task)
        stopped = self._operation(first).sudo()
        stopped.state = "uploading"
        stopped.flush_recordset()
        held = self._operation(second, self.colleague)
        self.assertTrue(held._workspace_values()["waiting"])
        self.env.cr.execute(
            "UPDATE usl_document_operation SET write_date = write_date"
            " - interval '7 hours' WHERE id = %s",
            [stopped.id],
        )
        self.env.invalidate_all()
        self.assertEqual(held._workspace_values()["state"], "failed")
        with self._archive() as upload:
            again = self._upload(self.colleague, self.task)
        upload.assert_called_once()
        self.assertEqual(again["state"], "processing")

    def test_one_bad_upload_does_not_stop_the_others(self):
        with self._archive():
            self._upload()
            broken = self._upload(self.colleague, self.task)
            good = self._upload(self.manager, self.task)
        self._document()
        Operation = type(self.env["usl.document.operation"])
        outcome = Operation._waiting_outcome

        def one_fails(operation):
            if operation.id == broken["operation_id"]:
                operation.env.cr.execute("SELECT 1 / 0")
            return outcome(operation)

        held = self.env["usl.document.operation"].sudo().browse(
            [broken["operation_id"], good["operation_id"]],
        )
        with (
            patch.object(Operation, "_waiting_outcome", one_fails),
            self.assertLogs("odoo.addons.usl_documents", "WARNING"),
            mute_logger("odoo.sql_db"),
        ):
            held._follow_first_upload()
        self.assertEqual(
            [bool(item.context_json.get("waits_for_upload")) for item in held],
            [True, False],
        )

    # Deletion ---------------------------------------------------------------

    def test_document_is_deleted_only_after_its_last_link(self):
        document = self._document()
        document.link_to_record("res.partner", self.partner.id)
        document.link_to_record("project.task", self.task.id)
        document.link_to_record("project.task", self.hidden_task.id)
        as_user = document.with_user(self.user)
        with self._archive():
            with self.assertRaises(UserError) as refusal:
                as_user.with_context(lang="fr_FR").move_to_trash()
            message = str(refusal.exception)
            self.assertIn("Copy Supplier", message)
            self.assertIn("Copy Task", message)
            self.assertIn("d’autres enregistrements que vous ne pouvez pas voir", message)
            self.assertNotRegex(message, r"\d")
            self.assertNotIn("Hidden", message)
            self.assertEqual(document.availability_state, "available")
            detail = as_user.document_detail(document.id)
            self.assertIn("Copy Task", detail["trash_blocker"])
            self.assertNotIn("Hidden", detail["trash_blocker"])

            links = document.sudo().link_ids
            links.filtered(lambda link: link.res_id != self.partner.id).unlink()
            with self.assertRaisesRegex(UserError, "Copy Supplier"):
                as_user.move_to_trash()
            document.sudo().link_ids.unlink()
            self.assertFalse(as_user.document_detail(document.id)["trash_blocker"])
            as_user.move_to_trash()
        self.assertEqual(document.availability_state, "trashed")

    def test_link_to_a_deleted_record_does_not_block_trash(self):
        document = self._document()
        task = self.task.copy()
        document.link_to_record("project.task", task.id)
        self.env.cr.execute("DELETE FROM project_task WHERE id = %s", [task.id])
        self.env.invalidate_all()
        with self._archive():
            document.with_user(self.user).move_to_trash()
        self.assertEqual(document.availability_state, "trashed")

    def test_permanent_deletion_names_the_linked_records(self):
        # Paperless users can still move a linked document to Trash there.
        document = self._document(availability_state="available")
        document.link_to_record("project.task", self.task.id)
        document.with_context(usl_documents_cache_write=True).write(
            {"availability_state": "trashed"},
        )
        as_manager = document.with_user(self.manager)
        as_manager.approve_permanent_deletion("Synthetic cleanup")
        with (
            patch.object(
                PaperlessClient, "permanently_delete_trashed_documents",
            ) as deletion,
            self.assertRaisesRegex(UserError, "Copy Task"),
        ):
            as_manager.permanently_delete_from_trash()
        deletion.assert_not_called()

    def test_permanent_deletion_says_that_a_linked_record_is_gone(self):
        document = self._document()
        task = self.task.copy()
        document.link_to_record("project.task", task.id)
        self.env.cr.execute("DELETE FROM project_task WHERE id = %s", [task.id])
        self.env.invalidate_all()
        blocker = document.with_user(self.manager)._links_blocker(permanent=True)
        self.assertIn("a record that no longer exists", blocker)
        self.assertNotIn("cannot see", blocker)

    # Readers of the existing document ---------------------------------------

    def _readers(self, document):
        self.env.invalidate_all()
        return [
            person.login
            for person in (self.user, self.colleague, self.third)
            if document.with_user(person).has_access("read")
        ]

    def _restricted_document(self, level, owner, **values):
        document = self.env["usl.document"].with_user(owner).sudo().create(
            {
                "name": "Restricted statement",
                "paperless_id": 7001,
                "company_id": self.company.id,
                "confidentiality": level,
                "access_scope": "company",
                "review_state": "classified",
                "permission_sync_state": "synchronized",
                "checksum": CHECKSUM,
                "metadata_hash": "0" * 64,
                **values,
            },
        )
        return document.sudo(False)

    def _assert_upload_keeps_the_readers(self, level):
        self.third = self._person("copy-third", "project.group_project_user")
        if level == "hr":
            self.user.group_ids += self.env.ref("usl_documents.group_documents_hr")
        document = self._restricted_document(level, self.user)
        with self._archive() as upload:
            document.with_user(self.user).link_to_record(
                "project.task", self.task.id,
            )
            before = self._readers(document)
            result = self._upload(self.colleague, self.task)
            _attachment, queued = self._queued_attachment(
                self.task, self.colleague,
            )
            queued._process_native_attachment()
        upload.assert_not_called()
        self.assertEqual(before, [self.user.login])
        self.assertEqual(self._readers(document), before)
        self.assertEqual(document.access_scope, "company")
        self.assertEqual(document.confidentiality, level)
        self.assertEqual(result["state"], "duplicate")
        self.assertFalse(result["document_id"])
        self.assertFalse(result["existing_document_id"])
        self.assertNotIn("Restricted", str(result))
        self.assertEqual(queued.state, "duplicate")
        self.assertFalse(queued.document_id)
        self.assertNotIn("Restricted", queued.error_message)

    def test_upload_on_a_task_keeps_the_readers_of_an_hr_document(self):
        self._assert_upload_keeps_the_readers("hr")

    def test_upload_on_a_task_keeps_the_readers_of_a_private_document(self):
        self._assert_upload_keeps_the_readers("private")

    def test_owner_uploads_again_and_the_readers_stay_the_same(self):
        self.third = self._person("copy-third", "project.group_project_user")
        document = self._restricted_document("private", self.user)
        with (
            self._archive() as upload,
            patch.object(
                PaperlessClient,
                "update_document_metadata",
                return_value={"id": document.paperless_id, "title": document.name},
            ),
        ):
            document.with_user(self.user).link_to_record(
                "project.task", self.task.id,
            )
            result = self._upload(record=self.task)
        upload.assert_not_called()
        self.assertEqual(result["document_id"], document.id)
        self.assertEqual(self._readers(document), [self.user.login])
        self.assertEqual(self._links(document), {("project.task", self.task.id)})

    def test_two_people_upload_the_same_private_file(self):
        self.third = self._person("copy-third", "project.group_project_user")
        Document = self.env["usl.document"]
        with self._archive():
            first = self._upload(confidentiality="private")
        fingerprint = self._operation(first).sudo().metadata_hash
        self._operation(first).sudo().unlink()
        document = self._restricted_document(
            "private", self.user, metadata_hash=fingerprint,
        )
        with self._archive() as upload:
            result = self._upload(self.colleague, confidentiality="private")
        upload.assert_not_called()
        self.assertEqual(result["state"], "duplicate")
        self.assertFalse(result["document_id"])
        self.assertFalse(result["existing_document_id"])
        self.assertNotIn("Restricted", str(result))
        self.assertEqual(self._readers(document), [self.user.login])
        self.assertEqual(Document.search_count([("checksum", "=", CHECKSUM)]), 1)

    def test_hr_document_is_not_attached_to_a_record_of_another_level(self):
        self.user.group_ids += self.env.ref("usl_documents.group_documents_hr")
        document = self._restricted_document("hr", self.user)
        with self._archive():
            result = self._upload(record=self.task)
            self.assertEqual(result["existing_document_id"], document.id)
            self.assertFalse(result["can_attach"])
            self.assertIn("cannot be attached to this record", result["message"])
            with self.assertRaisesRegex(UserError, "cannot be attached"):
                self._operation(result).action_attach_existing()
        self.assertFalse(self._links(document))

    def test_a_reader_does_not_raise_the_level(self):
        document = self._document()
        document.link_to_record("project.task", self.task.id)
        Document = type(self.env["usl.document"])
        has_access = Document.has_access

        def read_only(records, operation):
            return operation == "read" and has_access(records, operation)

        with (
            self._archive() as upload,
            patch.object(Document, "has_access", read_only),
        ):
            result = self._upload(record=self.task, confidentiality="accounting")
        upload.assert_not_called()
        self.assertEqual(result["state"], "duplicate")
        self.assertFalse(result["can_attach"])
        self.assertEqual(document.confidentiality, "internal")

    # Accounting evidence ----------------------------------------------------

    def _held_journal_entry(self):
        entry = self.env["account.move"].with_user(self.manager).create(
            {"move_type": "entry"},
        )
        document = self._document()
        _attachment, operation = self._queued_attachment(entry, self.manager)
        operation._process_native_attachment()
        self.assertEqual(operation.state, "duplicate")
        self.assertEqual(operation.archive_mode, "mandatory")
        self.assertEqual(operation.document_role, "evidence")
        return entry, document, operation

    def _assert_evidence_link(self, document, entry, operation):
        link = document.sudo().link_ids.filtered(
            lambda item: item.res_model == "account.move"
            and item.res_id == entry.id,
        )
        self.assertEqual(link.archive_mode, "mandatory")
        self.assertEqual(link.policy_role, "evidence")
        self.assertEqual(link.document_role, "evidence")
        self.assertEqual(link.attachment_origin, operation.attachment_origin)
        self.assertEqual(link.policy_reason, operation.policy_reason)
        self.assertTrue(document.accounting_evidence)
        self.assertEqual(operation.state, "archived")

    def test_attach_keeps_the_accounting_evidence_policy(self):
        with self._archive():
            entry, document, operation = self._held_journal_entry()
            operation.with_user(self.manager).action_attach_existing()
        self._assert_evidence_link(document, entry, operation)

    def test_a_link_made_by_hand_takes_the_accounting_evidence_policy(self):
        with self._archive():
            entry, document, operation = self._held_journal_entry()
            document.with_user(self.manager).link_to_record(
                "account.move", entry.id,
            )
        self._assert_evidence_link(document, entry, operation)

    # Level ------------------------------------------------------------------

    def _finish(self, result, paperless_id=7100):
        payload = {
            "id": paperless_id,
            "title": "statement",
            "original_file_name": "statement.pdf",
            "mime_type": "application/pdf",
            "tags": [],
            "custom_fields": [],
            "versions": [],
        }
        with (
            self._archive(),
            patch.object(
                PaperlessClient,
                "task",
                return_value={
                    "status": "success", "related_document_ids": [paperless_id],
                },
            ),
            patch.object(PaperlessClient, "get_document", return_value=payload),
            patch.object(
                PaperlessClient, "update_document_metadata", return_value=payload,
            ),
            patch.object(
                PaperlessClient,
                "metadata_catalog",
                return_value={
                    "tags": [],
                    "correspondents": [],
                    "document_types": [],
                    "custom_fields": [],
                    "storage_paths": [],
                },
            ),
        ):
            return self._operation(result).poll()[result["operation_id"]]

    def test_requested_level_is_kept_on_a_task_and_read_back(self):
        with self._archive() as upload:
            result = self._upload(record=self.task, confidentiality="accounting")
        upload.assert_called_once()
        self.assertEqual(result["state"], "processing")
        self.assertEqual(result["confidentiality"], "accounting")

        status = self._finish(result)
        document = self.env["usl.document"].browse(status["document_id"])
        self.assertEqual(document.confidentiality, "accounting")
        # The receipt reads the archived document, not the request.
        self.assertEqual(status["confidentiality"], "accounting")
        document.with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr"},
        )
        self.assertEqual(
            self._operation(result).poll()[result["operation_id"]]["confidentiality"],
            "hr",
        )

    def test_without_a_level_the_record_decides(self):
        with self._archive():
            result = self._upload(record=self.task)
        self.assertEqual(result["confidentiality"], "internal")

    def test_level_that_the_record_cannot_keep_is_refused(self):
        employee = self.env["hr.employee"].create({"name": "Copy Employee"})
        cases = {
            "weaker than the record": (self.manager, employee, "internal", "always"),
            "wider audience": (self.user, self.task, "private", "would see it"),
            "wider audience for HR": (self.user, self.task, "hr", "would see it"),
        }
        before = self.env["usl.document.operation"].sudo().search_count([])
        for label, (user, record, level, reason) in cases.items():
            with (
                self.subTest(label),
                self._archive() as upload,
                self.assertRaisesRegex(UserError, reason),
            ):
                self._upload(user, record, confidentiality=level)
            upload.assert_not_called()
        self.assertEqual(
            self.env["usl.document.operation"].sudo().search_count([]), before,
        )

    def test_readers_of_the_record_see_the_file_whatever_its_level(self):
        """The reason for the refusal above."""
        document = self._document(
            access_scope="linked_record", confidentiality="private",
        )
        document.link_to_record("project.task", self.task.id)
        self.assertTrue(document.with_user(self.colleague).has_access("read"))

    def test_service_keeps_the_strictest_level_without_a_refusal(self):
        service = self.env["usl.document"].sudo()
        with self._archive():
            result = self._upload(
                env=service, record=self.task, confidentiality="private",
            )
        self.assertEqual(result["confidentiality"], "private")


@tagged("post_install", "-at_install", "usl_documents")
class TestSingleCopyAtTheSameTime(TransactionCase):
    """Two transactions send the same file; only one reaches Paperless."""

    def setUp(self):
        super().setUp()
        self.content = f"%PDF-1.4 two transactions {uuid4()}".encode()
        self.checksum = hashlib.sha256(self.content).hexdigest()
        self.addCleanup(self._remove_operations)

    def _remove_operations(self):
        with self.registry.cursor() as cr:
            cr.execute(
                "DELETE FROM usl_document_operation WHERE checksum = %s",
                [self.checksum],
            )

    def _upload_in(self, cr):
        env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
        result = env["usl.document"].upload_from_odoo(
            "statement.pdf",
            base64.b64encode(self.content).decode(),
            "application/pdf",
        )
        return env["usl.document.operation"].browse(result["operation_id"]), result

    @contextmanager
    def _paperless(self):
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient, "upload_multipart", return_value="task-copy",
            ) as upload,
        ):
            yield upload

    def test_the_second_upload_waits_while_the_first_one_is_open(self):
        with (
            self._paperless() as upload,
            self.registry.cursor() as first_cr,
            self.registry.cursor() as second_cr,
        ):
            self._upload_in(first_cr)
            held, result = self._upload_in(second_cr)
            self.assertEqual(result["state"], "duplicate")
            self.assertTrue(result["waiting"])
            upload.assert_called_once()
            # The first one ends without an archive: the second one says so.
            first_cr.rollback()
            self.assertEqual(held._workspace_values()["state"], "failed")
            second_cr.rollback()

    def test_the_second_upload_sees_a_commit_after_its_first_read(self):
        with (
            self._paperless() as upload,
            self.registry.cursor() as first_cr,
            self.registry.cursor() as second_cr,
        ):
            second_cr.execute("SELECT count(*) FROM usl_document_operation")
            self._upload_in(first_cr)
            first_cr.commit()
            held, result = self._upload_in(second_cr)
            self.assertEqual(result["state"], "duplicate")
            self.assertTrue(held._workspace_values()["waiting"])
            upload.assert_called_once()
            second_cr.rollback()
