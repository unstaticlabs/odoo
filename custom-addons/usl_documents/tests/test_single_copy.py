"""One archived copy per file, one level per file, and no lost relationship."""

import base64
import hashlib
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

from psycopg2.errors import SerializationFailure

from odoo import Command, api, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, JsonRpcException, TransactionCase, tagged
from odoo.tools import BinaryBytes, mute_logger

from odoo.addons.mail.tests.common import mail_new_test_user
from odoo.addons.usl_documents.models.paperless_client import (
    PaperlessClient,
    PaperlessError,
    PaperlessUnavailable,
)

CONTENT = b"%PDF-1.4 synthetic file that is archived once"
CHECKSUM = hashlib.sha256(CONTENT).hexdigest()
SECOND = CONTENT + b", then replaced"


class SingleCopyCommon(TransactionCase):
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

    def _upload(self, user=None, record=None, *, env=None, content=CONTENT, **values):
        documents = (
            self.env["usl.document"].with_user(user or self.user)
            if env is None
            else env
        )
        if record is not None:
            values.update(res_model=record._name, res_id=record.id)
        return documents.upload_from_odoo(
            "statement.pdf",
            base64.b64encode(content).decode(),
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

    def _set_state(self, document, state):
        """Change the document the way a synchronization with Paperless does."""
        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"availability_state": state},
        )
        self.env.invalidate_all()


    def _document_with_two_versions(self):
        document = self._document(checksum="b" * 64)
        for number, checksum, current in (
            ("7301", CHECKSUM, False),
            ("7302", hashlib.sha256(SECOND).hexdigest(), False),
            ("7303", "b" * 64, True),
        ):
            self.env["usl.document.version"].sudo().create(
                {
                    "document_id": document.id,
                    "paperless_version_id": number,
                    "label": f"Version {number}",
                    "mime_type": "application/pdf",
                    "checksum": checksum,
                    "is_current": current,
                    "source": "odoo_upload",
                },
            )
        return document

    def _shown_versions(self, document, person=None):
        """Return the text that names the files of the task in the workspace."""
        detail = self.env["usl.document"].with_user(person or self.user)
        links = detail.document_detail(document.id)["links"]
        return [
            link["version_label"] for link in links if link["model"] == "project.task"
        ]

    def _map_to_paperless(self, person):
        self.env["usl.paperless.user.mapping"].sudo().with_context(
            usl_documents_mapping_no_sync=True,
        ).create(
            {
                "user_id": person.id,
                "paperless_user_id": 40 + person.id,
                "paperless_username": person.login,
                "sync_state": "synchronized",
            },
        )

    @contextmanager
    def _paperless_readers(self, error=None):
        """Replace the readers in Paperless: yield {document: readers}.

        Paperless always applies the change. With an error, its answer is lost
        after that, as with a timeout, until the next synchronization.
        """
        readers = {}
        self.paperless_error = error

        def set_permissions(paperless_id, *, view_users, change_users):
            readers[paperless_id] = set(view_users)
            if self.paperless_error:
                raise self.paperless_error
            return {}

        with patch.object(
            PaperlessClient, "set_document_permissions", side_effect=set_permissions,
        ):
            yield readers

    def _refused(self, call):
        """Return the error of a call. ``assertRaises`` would undo the repair."""
        try:
            call()
        except (UserError, JsonRpcException) as error:
            return str(error)
        return self.fail("The call was not refused")

    def _end_with_commit(self):
        """Run what a real commit runs: a test never commits."""
        self.env.flush_all()
        self.env.cr.postrollback.clear()
        with self.enter_registry_test_mode():
            self.env.cr.postcommit.run()
        self.env.invalidate_all()

    def _assert_same_readers_after_retry(self, document, readers, people):
        """The next synchronization gives Paperless the readers of Odoo."""
        self.env.invalidate_all()
        document = document.sudo()
        self.assertEqual(document.permission_sync_state, "failed")
        self.paperless_error = None
        document._retry_failed_permission_syncs()
        self.assertEqual(document.permission_sync_state, "synchronized")
        self.assertEqual(
            {person for person in people if document.with_user(person).has_access("read")},
            set(people),
        )
        self.assertEqual(
            readers[document.paperless_id], {40 + person.id for person in people},
        )


@tagged("post_install", "-at_install", "usl_documents")
class TestSingleCopy(SingleCopyCommon):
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
            (operation.state, operation.sudo().document_id.sudo(False)),
            ("archived", document),
        )
        with self.assertRaises(UserError):
            operation.action_attach_existing()

    def test_a_link_made_by_hand_settles_the_held_upload(self):
        document = self._document()
        with self._archive():
            result = self._upload(record=self.task)
            document.with_user(self.user).link_to_record("project.task", self.task.id)
        self.assertEqual(self._operation(result).state, "archived")

    def test_a_link_made_by_hand_keeps_the_version_that_was_uploaded(self):
        document = self._document(checksum="b" * 64)
        for number, checksum, current in (
            ("7301", CHECKSUM, False),
            ("7302", "b" * 64, True),
        ):
            self.env["usl.document.version"].sudo().create(
                {
                    "document_id": document.id,
                    "paperless_version_id": number,
                    "label": number,
                    "mime_type": "application/pdf",
                    "checksum": checksum,
                    "is_current": current,
                    "is_received_original": not current,
                    "source": "odoo_upload",
                },
            )
        with self._archive():
            held = self._upload(record=self.task)
            self.assertEqual(held["state"], "duplicate")
            as_user = document.with_user(self.user)
            as_user.link_to_record("project.task", self.task.id)
            as_user.link_to_record("res.partner", self.partner.id)
        versions = {
            link.res_model: link.version_id for link in document.sudo().link_ids
        }
        self.assertEqual(versions["project.task"], "7301")
        # Nothing waited for this record: it gets the current version.
        self.assertEqual(versions["res.partner"], "7302")

    def test_two_versions_that_wait_for_one_record_are_both_shown(self):
        for name in ("link", "attach the first", "attach the second"):
            with self.subTest(name), self.cr.savepoint() as savepoint:
                document = self._document_with_two_versions()
                with self._archive():
                    held = [
                        self._upload(record=self.task, content=content)
                        for content in (CONTENT, SECOND)
                    ]
                    self.assertEqual(
                        [item["state"] for item in held], ["duplicate"] * 2,
                    )
                    if name == "link":
                        document.with_user(self.user).link_to_record(
                            "project.task", self.task.id,
                        )
                    else:
                        self._operation(
                            held[name == "attach the second"],
                        ).action_attach_existing()
                self.assertEqual(
                    [self._operation(item).state for item in held], ["archived"] * 2,
                )
                [shown] = self._shown_versions(document)
                self.assertIn("Version 7301", shown)
                self.assertIn("Version 7302", shown)
                self.assertNotIn("Version 7303", shown)
                savepoint.rollback()

    def test_a_second_version_that_waits_later_is_shown_too(self):
        document = self._document_with_two_versions()
        with self._archive():
            self._operation(self._upload(record=self.task)).action_attach_existing()
            # The record has the document already, so nobody has to decide.
            second = self._upload(record=self.task, content=SECOND)
            self.assertEqual(second["document_id"], document.id)
        [shown] = self._shown_versions(document)
        self.assertIn("Version 7301", shown)
        self.assertIn("Version 7302", shown)
        [link] = [
            item
            for item in self.env["usl.document"].with_user(self.user).mcp_get_links(
                document.id,
            )["links"]
            if item["model"] == "project.task"
        ]
        self.assertEqual(link["version_id"], "7301")
        self.assertEqual(link["other_version_ids"], ["7302"])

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
            self.assertFalse(self._operation(result).sudo().document_id)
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

    def test_attach_keeps_the_readers_of_the_record(self):
        document = self._document(access_scope="company")
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        _attachment, operation = self._queued_attachment(self.hidden_task)
        with self._archive():
            operation._process_native_attachment()
            self.assertEqual(operation.state, "duplicate")
            self.assertTrue(document.with_user(self.colleague).has_access("read"))
            operation.with_user(self.user).action_attach_existing()
        self.env.invalidate_all()
        self.assertEqual(document.access_scope, "linked_record")
        self.assertTrue(document.with_user(self.user).has_access("read"))
        self.assertFalse(document.with_user(self.colleague).has_access("read"))

    def _record_counts(self, record):
        return (record.archived_document_count, record.document_archive_failure_count)

    def test_each_reader_has_their_own_counts(self):
        """The readers of one transaction do not share the counts of a record."""
        linked = self._restricted_document(
            "private", self.user, paperless_id=7002, checksum="1" * 64,
        )
        linked.sudo().link_to_record("project.task", self.task.id)
        self._restricted_document("private", self.user)
        with self._archive():
            result = self._upload(record=self.task)
        self.assertEqual(result["state"], "duplicate")
        self.env.invalidate_all()
        expected = [(self.user, 1), (self.colleague, 0), (self.manager, 1)]
        for person, count in (*expected, *reversed(expected)):
            with self.subTest(person=person.login):
                self.assertEqual(
                    self._record_counts(self.task.with_user(person)), (count, count),
                )

    def test_the_counts_follow_the_active_companies(self):
        second = self.env["res.company"].create({"name": "Second Copy Company"})
        self.user.sudo().company_ids |= second
        linked = self._document(7002, access_scope="company", checksum="1" * 64)
        linked.link_to_record("project.task", self.task.id)
        self._document(access_scope="company")
        with self._archive():
            result = self._upload(record=self.task)
        self.assertEqual(result["state"], "duplicate")
        self.env.invalidate_all()
        for companies, count in (
            (self.company, 1), (second, 0), (self.company | second, 1),
        ):
            with self.subTest(companies=companies.mapped("name")):
                task = self.task.with_user(self.user).with_context(
                    allowed_company_ids=companies.ids,
                )
                self.assertEqual(self._record_counts(task), (count, count))

    def _paperless_refuses_permissions(self):
        return patch.object(
            PaperlessClient,
            "set_document_permissions",
            side_effect=PaperlessUnavailable("offline"),
        )

    def test_attach_waits_until_paperless_removes_the_former_readers(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        attachment, operation = self._queued_attachment(self.hidden_task)
        with self._archive():
            operation._process_native_attachment()
            with (
                self._paperless_refuses_permissions(),
                self.assertRaisesRegex(UserError, "Nothing was changed"),
            ):
                operation.with_user(self.user).action_attach_existing()
            self.env.invalidate_all()
            self.assertEqual(operation.state, "duplicate")
            self.assertFalse(operation.acknowledged)
            self.assertEqual(document.access_scope, "company")
            self.assertFalse(self._links(document))
            self.assertEqual(bytes(attachment.raw), CONTENT)
            # The same button ends it when Paperless answers again.
            operation.with_user(self.user).action_attach_existing()
        self.env.invalidate_all()
        self.assertEqual(operation.sudo().state, "archived")
        self.assertEqual(document.permission_sync_state, "synchronized")
        self.assertFalse(document.with_user(self.colleague).has_access("read"))

    def test_attach_goes_on_when_nobody_loses_the_document(self):
        self._map_to_paperless(self.user)
        document = self._document(access_scope="company")
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        _attachment, operation = self._queued_attachment(self.hidden_task)
        with self._archive():
            operation._process_native_attachment()
            with self._paperless_refuses_permissions():
                operation.with_user(self.user).action_attach_existing()
        self.assertEqual(operation.sudo().state, "archived")
        self.assertEqual(document.permission_sync_state, "failed")

    def test_reuse_waits_until_paperless_removes_the_former_readers(self):
        self._map_to_paperless(self.colleague)
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        document = self._document(access_scope="company")
        document.link_to_record("project.task", self.hidden_task.id)
        attachment, operation = self._queued_attachment(self.hidden_task)
        with (
            self._archive(),
            patch.object(
                PaperlessClient,
                "update_document_metadata",
                return_value={"id": document.paperless_id, "title": document.name},
            ),
        ):
            with self._paperless_refuses_permissions():
                operation._process_native_attachment()
            self.env.invalidate_all()
            self.assertEqual(operation.state, "pending")
            self.assertGreater(operation.next_attempt_at, fields.Datetime.now())
            self.assertIn("Nothing was changed", operation.error_message)
            self.assertEqual(document.access_scope, "company")
            self.assertEqual(bytes(attachment.raw), CONTENT)
            # The queue sends it again after the delay.
            operation.next_attempt_at = fields.Datetime.now()
            self.env["usl.document.operation"].cron_process_attachment_queue()
        self.env.invalidate_all()
        self.assertEqual(operation.error_message, False)
        self.assertEqual(operation.state, "archived")
        self.assertEqual(document.access_scope, "linked_record")
        self.assertFalse(document.with_user(self.colleague).has_access("read"))

    def test_reuse_that_paperless_refuses_needs_a_person(self):
        """Only an archive that does not answer is worth another automatic try."""
        self._map_to_paperless(self.colleague)
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        document = self._document(access_scope="company")
        document.link_to_record("project.task", self.hidden_task.id)
        _attachment, operation = self._queued_attachment(self.hidden_task)
        with (
            self._archive(),
            self._paperless_readers(PaperlessError("refused")),
            patch.object(
                PaperlessClient,
                "update_document_metadata",
                return_value={"id": document.paperless_id, "title": document.name},
            ),
        ):
            operation._process_native_attachment()
        self.assertEqual(operation.state, "failed")
        self.assertFalse(operation.next_attempt_at)

    def test_undone_attach_is_repaired_when_paperless_applied_it(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        _attachment, operation = self._queued_attachment(self.hidden_task)
        with (
            self._archive(),
            self._paperless_readers(PaperlessUnavailable("timeout")) as readers,
        ):
            operation._process_native_attachment()
            with self.assertRaisesRegex(UserError, "Nothing was changed"):
                operation.with_user(self.user).action_attach_existing()
            self._end_with_commit()
            self.assertEqual(readers[document.paperless_id], set())
            self._assert_same_readers_after_retry(document, readers, [self.colleague])

    def test_undone_queue_item_is_repaired_when_paperless_applied_it(self):
        """The queue undoes one item, goes on, and commits."""
        self._map_to_paperless(self.colleague)
        self.hidden_task.project_id.message_subscribe(self.user.partner_id.ids)
        document = self._document(access_scope="company")
        document.link_to_record("project.task", self.hidden_task.id)
        _attachment, operation = self._queued_attachment(self.hidden_task)
        operation_class = type(self.env["usl.document.operation"])
        process = operation_class._process_native_attachment

        def then_fail(item):
            process(item)
            message = "could not serialize access"
            raise SerializationFailure(message)

        for error in (None, PaperlessUnavailable("timeout")):
            operation.write({"state": "pending", "next_attempt_at": False})
            with (
                self.subTest(error=error),
                self._archive(),
                self._paperless_readers(error) as readers,
                patch.object(
                    PaperlessClient,
                    "update_document_metadata",
                    return_value={"id": document.paperless_id, "title": document.name},
                ),
                patch.object(
                    operation_class, "_process_native_attachment", then_fail,
                ),
                mute_logger("odoo.addons.usl_documents.models.attachment_bridge"),
            ):
                self.env["usl.document.operation"].cron_process_attachment_queue()
                self.assertEqual(readers[document.paperless_id], set())
                self.assertEqual(document.access_scope, "company")
                # A second write of the same row here could stop the whole run.
                self.assertEqual(document.permission_sync_state, "synchronized")
                self._end_with_commit()
                self._assert_same_readers_after_retry(
                    document, readers, [self.colleague],
                )

    def _move_task_by_import(self, *rows):
        lines = [".id,project_id/.id,priority", *rows]
        return self.env["base_import.import"].create(
            {
                "res_model": "project.task",
                "file": BinaryBytes("\n".join(lines).encode()),
                "file_type": "text/csv",
                "file_name": "tasks.csv",
            },
        ).execute_import(
            [".id", "project_id/.id", "priority"],
            [],
            {"has_headers": True, "quoting": '"', "separator": ",", "encoding": "utf-8"},
        )

    def test_an_import_that_odoo_undoes_is_repaired(self):
        """The import undoes its own savepoint, then the request commits."""
        if "base_import.import" not in self.env:
            self.skipTest("The import is not installed")
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="linked_record")
        with self._archive(), self._paperless_readers() as readers:
            document.link_to_record("project.task", self.task.id)
            document._recompute_linked_record_access(sync_permissions=True)
            self._end_with_commit()
            self.assertEqual(document.permission_sync_state, "synchronized")
            self.assertEqual(
                readers[document.paperless_id], {40 + self.colleague.id},
            )
            hidden = self.hidden_task.project_id.id
            right = f"{self.task.id},{hidden},0"
            wrong = f"{self.task.id},{hidden},not-a-priority"
            fields_to_load = [".id", "project_id/.id", "priority"]
            for name, call in (
                ("wrong row", lambda: self._move_task_by_import(right, wrong)),
                (
                    "load",
                    lambda: self.env["project.task"].load(
                        fields_to_load, [right.split(","), wrong.split(",")],
                    ),
                ),
            ):
                with self.subTest(name):
                    result = call()
                    self.assertFalse(result["ids"])
                    self.assertEqual(readers[document.paperless_id], set())
                    self._end_with_commit()
                    self.assertEqual(self.task.project_id, self.project)
                    self._assert_same_readers_after_retry(
                        document, readers, [self.colleague],
                    )
                    self._end_with_commit()
                    self.assertEqual(document.permission_sync_state, "synchronized")

            with self.subTest("correct import"):
                self.assertTrue(self._move_task_by_import(right)["ids"])
                self._end_with_commit()
                self.assertEqual(self.task.project_id.id, hidden)
                self.assertEqual(document.permission_sync_state, "synchronized")
                self.assertEqual(readers[document.paperless_id], set())

    def test_company_change_waits_until_paperless_removes_the_former_readers(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        company = self.env["res.company"].create({"name": "Second Copy Company"})
        self.manager.sudo().company_ids |= company
        as_manager = document.with_user(self.manager).with_context(
            allowed_company_ids=(self.company | company).ids,
        )
        with (
            self._paperless_refuses_permissions(),
            self.assertRaisesRegex(UserError, "Nothing was changed"),
        ):
            as_manager.set_company(company.id)
        self.env.invalidate_all()
        self.assertEqual(document.company_id, self.company)

    def test_an_upload_of_an_earlier_release_counts_once(self):
        document = self._document()
        with self._archive():
            result = self._upload(record=self.task)
        self._operation(result).sudo().document_id = document
        self.assertEqual(
            self.task.with_user(self.user).document_archive_failure_count, 1,
        )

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
            ["state", "display_name", "error_message"],
        )[0]

    def _assert_settled_without_a_name(self, document, *held):
        self.env.invalidate_all()
        self.assertIn(("project.task", self.task.id), self._links(document))
        self.assertFalse(document.with_user(self.colleague).has_access("read"))
        for operation in held:
            stored = self._stored(operation, self.colleague)
            self.assertEqual(stored["state"], "archived")
            for name in ("document_id", "target_document_id"):
                with self.assertRaises(AccessError):
                    operation.with_user(self.colleague).read([name])
            values = operation.with_user(self.colleague)._workspace_values()
            self.assertNotIn("Restricted", str(stored) + str(values))
            self.assertFalse(values["document_id"])
            self.assertFalse(values["confidentiality"])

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

    # Trash while an upload waits --------------------------------------------

    def _assert_trash_waits_for(self, document, person, *shown):
        """Trash is refused; the message names what this person can read."""
        self.env.invalidate_all()
        with (
            patch.object(PaperlessClient, "trash_document") as trash,
            self.assertRaises(UserError) as refusal,
        ):
            document.with_user(person).move_to_trash()
        trash.assert_not_called()
        message = str(refusal.exception)
        for text in shown:
            self.assertIn(text, message)
        self.assertNotIn("Hidden", message)
        self.assertEqual(document.availability_state, "available")
        detail = document.with_user(person).document_detail(document.id)
        self.assertEqual(detail["trash_blocker"], message)
        return message

    def test_trash_waits_for_the_decision_on_a_held_upload(self):
        document = self._document()
        with self._archive():
            on_task = self._upload(record=self.task)
            alone = self._upload(self.colleague)
            message = self._assert_trash_waits_for(document, self.user, "Copy Task")
            self.assertIn("“Needs attention” on the Documents home page", message)
            self.assertIn("other uploads that you cannot see", message)
            self.assertNotIn("statement.pdf", message)
            self._assert_trash_waits_for(
                document, self.colleague, "Copy Task", "your upload “statement.pdf”",
            )
            self._operation(on_task).action_attach_existing()
            self._operation(alone, self.colleague).acknowledge()
            document.sudo().link_ids.unlink()
            document.with_user(self.user).move_to_trash()
        self.assertEqual(document.availability_state, "trashed")

    def test_trash_never_names_a_record_that_the_person_cannot_see(self):
        document = self._document()
        with self._archive():
            held = self._upload(self.manager, self.hidden_task)
            self.assertEqual(held["state"], "duplicate")
            self._assert_trash_waits_for(
                document, self.user, "other uploads that you cannot see",
            )

    def test_trash_from_the_record_waits_for_a_held_upload_too(self):
        document = self._document()
        document.link_to_record("project.task", self.task.id)
        attachment, operation = self._queued_attachment(self.task)
        operation.write({"state": "archived", "document_id": document.id})
        with self._archive():
            self._upload(self.colleague)
            as_user = attachment.with_user(self.user)
            detail = as_user.get_keep_in_documents_details(attachment.ids)
            self.assertFalse(detail[str(attachment.id)]["can_move_to_trash"])
            with self.assertRaises(UserError):
                as_user.action_remove_archived_from_record("trash")

    def test_permanent_deletion_waits_for_a_held_upload(self):
        document = self._document()
        with self._archive():
            held = self._upload(record=self.task)
        self._set_state(document, "trashed")
        as_manager = document.with_user(self.manager)
        as_manager.approve_permanent_deletion("Synthetic cleanup")
        with (
            patch.object(
                PaperlessClient, "permanently_delete_trashed_documents",
            ) as deletion,
        ):
            with self.assertRaisesRegex(UserError, "Copy Task"):
                as_manager.permanently_delete_from_trash()
            deletion.assert_not_called()
            detail = as_manager.document_detail(document.id)
            self.assertIn("Copy Task", detail["permanent_delete_blocker"])
            self._operation(held).acknowledge()
            as_manager.permanently_delete_from_trash()
            deletion.assert_called_once()

    def test_a_restore_without_the_right_sends_nothing_to_the_archive(self):
        document = self._document()
        self._set_state(document, "trashed")
        as_user = document.with_user(self.user)
        self.assertTrue(as_user.has_access("write"))
        payload = {
            "id": document.paperless_id,
            "title": document.name,
            "versions": [{"id": 1, "checksum": CHECKSUM, "is_root": True}],
        }
        with (
            patch.object(
                PaperlessClient, "restore_trashed_documents", return_value={},
            ) as restore,
            patch.object(
                PaperlessClient, "get_document", return_value=payload,
            ) as read,
            self.assertRaises(AccessError),
        ):
            as_user.restore_from_trash()
        restore.assert_not_called()
        read.assert_not_called()
        self.assertEqual(document.availability_state, "trashed")

    def test_a_held_upload_goes_on_after_a_restore(self):
        document = self._document()
        with self._archive():
            held = self._operation(self._upload(record=self.task))
            # Paperless users can move a document to Trash there.
            self._set_state(document, "trashed")
            values = held._workspace_values()
            self.assertEqual(values["state"], "duplicate")
            self.assertEqual(values["existing_document_id"], document.id)
            self.assertFalse(values["can_attach"])
            self.assertIn("administrator must restore that document first", values["error"])
            payload = {
                "id": document.paperless_id,
                "title": document.name,
                "versions": [{"id": 1, "checksum": CHECKSUM, "is_root": True}],
            }
            with (
                patch.object(
                    PaperlessClient, "restore_trashed_documents", return_value={},
                ),
                patch.object(PaperlessClient, "get_document", return_value=payload),
            ):
                document.with_user(self.manager).restore_from_trash()
            self.assertTrue(held._workspace_values()["can_attach"])
            held.action_attach_existing()
        self.assertIn(("project.task", self.task.id), self._links(document))
        self.assertEqual(held.sudo().state, "archived")

    def test_an_upload_asks_for_the_file_when_its_document_is_gone(self):
        document = self._document()
        with self._archive() as upload:
            held = self._operation(self._upload())
            self._set_state(document, "permanently_deleted")
            values = held._workspace_values()
            self.assertEqual(values["state"], "failed")
            self.assertIn("Upload the file again", values["error"])
            again = self._upload()
            upload.assert_called_once()
        self.assertEqual(again["state"], "processing")

    def test_a_held_attachment_is_archived_when_its_document_is_gone(self):
        for state in ("missing", "permanently_deleted"):
            with self.subTest(state=state), self._archive() as upload:
                document = self._document(paperless_id=7500 + len(state))
                attachment, operation = self._queued_attachment(self.task)
                operation._process_native_attachment()
                self.assertEqual(operation.state, "duplicate")
                self._set_state(document, state)
                detail = attachment.with_user(
                    self.user,
                ).get_keep_in_documents_details(attachment.ids)
                self.assertEqual(detail[str(attachment.id)]["state"], "available")
                self.env["usl.document.operation"]._requeue_held_attachments()
                self.assertEqual(operation.state, "pending")
                operation._process_native_attachment()
                upload.assert_called_once()
                self.assertEqual(operation.state, "processing")
                operation.unlink()

    def test_a_person_can_keep_a_held_attachment_whose_document_is_gone(self):
        document = self._document()
        attachment, operation = self._queued_attachment(self.task)
        with self._archive() as upload:
            operation._process_native_attachment()
            self._set_state(document, "permanently_deleted")
            attachment.with_user(self.user).action_keep_in_documents_from_ui()
            self.assertEqual(operation.state, "pending")
            operation._process_native_attachment()
            upload.assert_called_once()

    def test_an_attachment_waits_for_a_document_in_trash_until_the_restore(self):
        document = self._document()
        self._set_state(document, "trashed")
        _attachment, operation = self._queued_attachment(self.task)
        with self._archive() as upload:
            operation._process_native_attachment()
            self.env["usl.document.operation"]._requeue_held_attachments()
            upload.assert_not_called()
            self.assertEqual(operation.state, "duplicate")
            self._set_state(document, "available")
            operation.with_user(self.user).action_attach_existing()
        self.assertEqual(operation.state, "archived")

    def test_a_copy_that_can_be_attached_comes_first(self):
        restricted = self._restricted_document("private", self.user)
        document = self._document(paperless_id=7002)
        self.assertLess(restricted.id, document.id)
        with self._archive():
            result = self._upload(record=self.task)
        self.assertEqual(result["existing_document_id"], document.id)
        self.assertTrue(result["can_attach"])
        self.assertIn("Existing statement", result["message"])
        self._operation(result).action_attach_existing()
        self.assertIn(("project.task", self.task.id), self._links(document))
        self.assertFalse(self._links(restricted))

    # Readers of the existing document ---------------------------------------

    def _readers(self, document):
        self.env.invalidate_all()
        return [
            person.login
            for person in (self.user, self.colleague, self.third)
            if document.with_user(person).has_access("read")
        ]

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
        # A person without the HR archive role cannot read an HR document.
        for level, answer in (("internal", "internal"), ("hr", False)):
            document.with_context(usl_documents_policy_write=True).write(
                {"confidentiality": level},
            )
            values = self._operation(result).poll()[result["operation_id"]]
            self.assertEqual(values["confidentiality"], answer)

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
            cr.execute(
                """
                DELETE FROM usl_document_link WHERE document_id IN (
                    SELECT id FROM usl_document WHERE checksum = %s)
                """,
                [self.checksum],
            )
            cr.execute(
                """
                DELETE FROM mail_message WHERE model = 'usl.document' AND res_id IN (
                    SELECT id FROM usl_document WHERE checksum = %s)
                """,
                [self.checksum],
            )
            cr.execute(
                "DELETE FROM usl_document WHERE checksum = %s", [self.checksum],
            )

    def _committed_document(self, **values):
        with self.registry.cursor() as cr:
            env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
            return env["usl.document"].sudo().with_context(
                usl_documents_cache_write=True,
            ).create(
                {
                    "name": "Existing statement",
                    "paperless_id": 990000 + uuid4().int % 9999,
                    "company_id": env.company.id,
                    "confidentiality": "internal",
                    "review_state": "classified",
                    "permission_sync_state": "synchronized",
                    "checksum": self.checksum,
                    "metadata_hash": "0" * 64,
                    **values,
                },
            ).id

    def _link_in(self, cr, document_id):
        env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
        return env["usl.document"].browse(document_id).link_to_record(
            "res.company", env.company.id,
        )

    def _trash_in(self, cr, document_id):
        env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
        with patch.object(PaperlessClient, "trash_document", return_value={}):
            return env["usl.document"].browse(document_id).move_to_trash()

    def test_trash_is_refused_while_another_upload_becomes_held(self):
        document_id = self._committed_document()
        with (
            self._paperless(),
            self.registry.cursor() as upload_cr,
            self.registry.cursor() as other_cr,
            self.registry.cursor() as trash_cr,
        ):
            # Each transaction takes its snapshot before the upload is held.
            for cr in (other_cr, trash_cr):
                cr.execute("SELECT count(*) FROM usl_document_operation")
            self.assertEqual(self._upload_in(upload_cr)[1]["state"], "duplicate")
            # Two people can wait for the same document at the same time.
            self.assertEqual(self._upload_in(other_cr)[1]["state"], "duplicate")
            other_cr.rollback()
            with self.assertRaisesRegex(UserError, "Try again"):
                self._trash_in(trash_cr, document_id)
            upload_cr.commit()
            with self.assertRaisesRegex(UserError, "Try again"):
                self._trash_in(trash_cr, document_id)
            trash_cr.rollback()
            with self.assertRaisesRegex(UserError, "Needs attention"):
                self._trash_in(trash_cr, document_id)
            trash_cr.rollback()

    def test_trash_is_refused_while_a_record_gets_a_link(self):
        document_id = self._committed_document(
            access_scope="company", review_state="reviewed",
        )
        with (
            self.registry.cursor() as link_cr,
            self.registry.cursor() as trash_cr,
        ):
            trash_cr.execute("SELECT count(*) FROM usl_document_link")
            self._link_in(link_cr, document_id)
            with self.assertRaisesRegex(UserError, "Try again"):
                self._trash_in(trash_cr, document_id)
            link_cr.commit()
            with self.assertRaisesRegex(UserError, "Try again"):
                self._trash_in(trash_cr, document_id)
            trash_cr.rollback()
            with self.assertRaisesRegex(UserError, "still linked"):
                self._trash_in(trash_cr, document_id)
            trash_cr.rollback()
            # The same transaction can remove the last link, then use Trash.
            env = api.Environment(trash_cr, self.env.ref("base.user_admin").id, {})
            env["usl.document"].browse(document_id).unlink_from_record(
                "res.company", env.company.id,
            )
            self._trash_in(trash_cr, document_id)
            trash_cr.rollback()

    def test_a_record_gets_no_link_to_a_document_that_goes_to_trash(self):
        document_id = self._committed_document(
            access_scope="company", review_state="reviewed",
        )
        with (
            self.registry.cursor() as trash_cr,
            self.registry.cursor() as link_cr,
        ):
            link_cr.execute("SELECT count(*) FROM usl_document")
            self._trash_in(trash_cr, document_id)
            with self.assertRaisesRegex(UserError, "Try again"):
                self._link_in(link_cr, document_id)
            trash_cr.commit()
            with self.assertRaisesRegex(UserError, "Try again"):
                self._link_in(link_cr, document_id)
            link_cr.rollback()
            with self.assertRaisesRegex(UserError, "Only an available"):
                self._link_in(link_cr, document_id)
            link_cr.rollback()

    def _committed_link(self, document_id):
        with self.registry.cursor() as cr:
            return self._link_in(cr, document_id).id

    def _remove_and_trash_in(self, cr, document_id):
        """Do what "Remove from record and move to Trash" does."""
        env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
        env["usl.document"].browse(document_id).unlink_from_record(
            "res.company", env.company.id,
        )
        return self._trash_in(cr, document_id)

    def test_a_link_that_exists_already_does_not_race_with_trash(self):
        """The record has the document: one person links it again, one trashes it."""
        for first in ("link", "trash"):
            with self.subTest(first=first):
                document_id = self._committed_document(
                    access_scope="company", review_state="reviewed",
                )
                self._committed_link(document_id)
                with (
                    self.registry.cursor() as link_cr,
                    self.registry.cursor() as trash_cr,
                ):
                    for cr in (link_cr, trash_cr):
                        cr.execute("SELECT count(*) FROM usl_document_link")
                    if first == "link":
                        self._link_in(link_cr, document_id)
                        with self.assertRaisesRegex(UserError, "Try again"):
                            self._remove_and_trash_in(trash_cr, document_id)
                        trash_cr.rollback()
                    else:
                        self._remove_and_trash_in(trash_cr, document_id)
                        with self.assertRaisesRegex(UserError, "Try again"):
                            self._link_in(link_cr, document_id)
                        trash_cr.commit()
                        with self.assertRaisesRegex(UserError, "Try again"):
                            self._link_in(link_cr, document_id)
                    link_cr.rollback()
                self._remove_operations()

    def test_a_link_written_by_the_product_does_not_race_with_trash(self):
        """Payroll, Accounting and administrators write a link directly."""

        def create(cr, document_id):
            env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
            return env["usl.document.link"].sudo().create(
                {
                    "document_id": document_id,
                    "res_model": "res.company",
                    "res_id": env.company.id,
                    "record_name": env.company.name,
                    "company_id": env.company.id,
                    "linked_by_id": env.uid,
                },
            )

        def activate(cr, document_id):
            env = api.Environment(cr, self.env.ref("base.user_admin").id, {})
            env["usl.document.link"].sudo().with_context(active_test=False).search(
                [("document_id", "=", document_id)],
            ).write({"active": True})

        for name, call in (
            ("create", create), ("activate", activate), ("link again", self._link_in),
        ):
            for first in ("link", "trash"):
                with self.subTest(name, first=first):
                    document_id = self._committed_document(
                        access_scope="company", review_state="reviewed",
                    )
                    if name != "create":
                        with self.registry.cursor() as cr:
                            create(cr, document_id).write({"active": False})
                    with (
                        self.registry.cursor() as link_cr,
                        self.registry.cursor() as trash_cr,
                    ):
                        for cr in (link_cr, trash_cr):
                            cr.execute("SELECT count(*) FROM usl_document")
                        if first == "link":
                            call(link_cr, document_id)
                            with self.assertRaisesRegex(UserError, "Try again"):
                                self._trash_in(trash_cr, document_id)
                            trash_cr.rollback()
                        else:
                            self._trash_in(trash_cr, document_id)
                            trash_cr.commit()
                            with self.assertRaisesRegex(UserError, "Try again"):
                                call(link_cr, document_id)
                        link_cr.rollback()
                    self._remove_operations()

    def test_an_upload_is_not_held_by_a_document_that_goes_to_trash(self):
        document_id = self._committed_document()
        with (
            self._paperless() as upload,
            self.registry.cursor() as trash_cr,
            self.registry.cursor() as upload_cr,
        ):
            upload_cr.execute("SELECT count(*) FROM usl_document")
            self._trash_in(trash_cr, document_id)
            with self.assertRaisesRegex(UserError, "Try again"):
                self._upload_in(upload_cr)
            trash_cr.commit()
            with self.assertRaisesRegex(UserError, "Try again"):
                self._upload_in(upload_cr)
            upload_cr.rollback()
            with self.assertRaisesRegex(UserError, "in Trash"):
                self._upload_in(upload_cr)
            upload_cr.rollback()
            upload.assert_not_called()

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


@tagged("post_install", "-at_install", "usl_documents")
class TestHeldAttachmentRemoval(SingleCopyCommon, HttpCase):
    """Remove a held file from its record through the native HTTP route."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("usl_pocketid.provider_pocketid")._usl_pocketid_environment_write(
            {"enabled": False},
        )

    def _held_attachment(self, person=None, message_type=None):
        attachment, operation = self._queued_attachment(self.task, person)
        with self._archive() as upload:
            operation._process_native_attachment()
            upload.assert_not_called()
        self.assertEqual(operation.state, "duplicate")
        if message_type:
            self.env["mail.message"].create(
                {
                    "model": self.task._name,
                    "res_id": self.task.id,
                    "message_type": message_type,
                    "body": "Synthetic message",
                    "attachment_ids": [Command.link(attachment.id)],
                },
            )
        return attachment, operation

    def _delete(self, attachment, person, token=None):
        self.env.flush_all()
        self.authenticate(person.login, person.login)
        # The removal asks Paperless if it still has the file, and nothing else.
        with (
            patch.object(
                PaperlessClient,
                "_request",
                side_effect=AssertionError("No other provider call"),
            ),
            patch.object(
                PaperlessClient,
                "get_document",
                return_value={"versions": [{"checksum": CHECKSUM}]},
            ),
        ):
            return self.make_jsonrpc_request(
                "/mail/attachment/delete",
                {"attachment_id": attachment.id, "access_token": token},
            )

    def _facts(self, document):
        self.env.invalidate_all()
        document = document.sudo()
        return (
            document.availability_state,
            document.checksum,
            document.confidentiality,
            document.write_date,
            self._links(document),
        )

    def test_the_uploader_removes_a_held_file(self):
        document = self._document()
        document.link_to_record("res.partner", self.partner.id)
        before = self._facts(document)
        for message_type in (None, "comment", "notification"):
            with self.subTest(message_type=message_type):
                attachment, operation = self._held_attachment(
                    message_type=message_type,
                )
                self._delete(attachment, self.user)
                self.assertFalse(attachment.exists())
                # Nothing waits for a decision any more.
                self.assertTrue(operation.acknowledged)
                self.assertEqual(self._facts(document), before)

    def test_a_person_who_cannot_see_the_document_removes_a_held_file(self):
        document = self._restricted_document("private", self.manager)
        before = self._facts(document)
        for uploader in (self.colleague, self.user):
            with self.subTest(uploader=uploader.login):
                attachment, _operation = self._held_attachment(uploader)
                self.assertFalse(document.with_user(self.colleague).has_access("read"))
                result = self._delete(attachment, self.colleague)
                self.assertNotIn("Restricted", str(result))
                self.assertFalse(attachment.exists())
                self.assertEqual(self._facts(document), before)

    def _closed_without_its_document(self):
        document = self._restricted_document("private", self.manager)
        attachment, operation = self._held_attachment(self.colleague)
        # An administrator links it; the uploader cannot read the document.
        document.with_user(self.manager).link_to_record(self.task._name, self.task.id)
        self.env.invalidate_all()
        self.assertEqual(operation.state, "archived")
        self.assertFalse(operation.document_id)
        return document, attachment

    def test_the_page_knows_a_file_closed_without_its_document(self):
        _document, attachment = self._closed_without_its_document()
        detail = attachment.with_user(
            self.colleague,
        ).get_keep_in_documents_details(attachment.ids)[str(attachment.id)]
        self.assertTrue(detail.get("copy_only"))

    def test_a_file_closed_without_its_document_is_removed(self):
        document, attachment = self._closed_without_its_document()
        before = self._facts(document)
        self._delete(attachment, self.colleague)
        self.assertFalse(attachment.exists())
        self.assertEqual(self._facts(document), before)

    def test_a_held_file_needs_the_right_to_change_the_record(self):
        self._document()
        attachment, _operation = self._held_attachment()
        reader = self._person("copy-reader")
        self.assertFalse(attachment.with_user(reader).has_access("write"))
        with mute_logger("odoo.http"), self.assertRaises(JsonRpcException):
            self._delete(attachment, reader)
        self.assertTrue(attachment.exists())

    def test_a_file_on_its_way_to_the_archive_stays_protected(self):
        self._document()
        attachment, operation = self._held_attachment()
        for state in ("pending", "uploading", "processing", "failed"):
            with self.subTest(state=state):
                operation.write({"state": state})
                with mute_logger("odoo.http"), self.assertRaises(JsonRpcException):
                    self._delete(attachment, self.user)
                self.assertTrue(attachment.exists())

    def test_a_held_file_waits_for_the_restore_of_its_document(self):
        if "usl_access_control" not in self.env.registry._init_modules:
            self.skipTest("The rule comes with usl_access_control")
        document = self._document()
        attachment, _operation = self._held_attachment()
        self._set_state(document, "trashed")
        with mute_logger("odoo.http"), self.assertRaises(JsonRpcException):
            self._delete(attachment, self.user)
        # The page shows this message.
        with self.assertRaisesRegex(UserError, "must restore that document first"):
            attachment.with_user(self.user).action_remove_archived_from_record()
        self.assertTrue(attachment.exists())
        self._set_state(document, "available")
        self._delete(attachment, self.user)
        self.assertFalse(attachment.exists())

    def test_a_document_in_trash_is_not_named_to_other_people(self):
        if "usl_access_control" not in self.env.registry._init_modules:
            self.skipTest("The rule comes with usl_access_control")
        document = self._restricted_document("private", self.manager)
        attachment, _operation = self._held_attachment(self.colleague)
        self._set_state(document, "trashed")
        with mute_logger("odoo.http"), self.assertRaises(JsonRpcException):
            self._delete(attachment, self.colleague)
        with self.assertRaises(AccessError) as refusal:
            attachment.with_user(self.colleague).action_remove_archived_from_record()
        self.assertNotIn("Restricted", str(refusal.exception))
        self.assertNotIn("Trash", str(refusal.exception))
        self.assertTrue(attachment.exists())

    def test_the_last_copy_keeps_the_rule_for_a_permanent_deletion(self):
        if "usl_access_control" not in self.env.registry._init_modules:
            self.skipTest("The rule comes with usl_access_control")
        document = self._document()
        attachment, _operation = self._held_attachment()
        self._set_state(document, "permanently_deleted")
        with mute_logger("odoo.http"), self.assertRaises(JsonRpcException):
            self._delete(attachment, self.user)
        self.assertTrue(attachment.exists())


@tagged("post_install", "-at_install", "usl_documents")
class TestUndoneAccessChange(SingleCopyCommon, HttpCase):
    """Odoo undoes a request after Paperless applied its change of readers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("usl_pocketid.provider_pocketid")._usl_pocketid_environment_write(
            {"enabled": False},
        )
        cls.second = cls.env["res.company"].create({"name": "Second Copy Company"})
        cls.boss = cls._person("copy-boss", "usl_documents.group_documents_manager")
        cls.boss.company_ids |= cls.second

    def _call(self, model, method, args):
        self.env.flush_all()
        self.authenticate(self.boss.login, self.boss.login)
        return self.make_jsonrpc_request(
            f"/web/dataset/call_kw/{model}/{method}",
            {
                "model": model,
                "method": method,
                "args": args,
                "kwargs": {
                    "context": {
                        "allowed_company_ids": (self.company | self.second).ids,
                    },
                },
            },
        )

    def _set_company(self, document):
        return self._call("usl.document", "set_company", [document.id, self.second.id])

    def test_a_lost_answer_is_repaired(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        with (
            self._archive(),
            self._paperless_readers(PaperlessUnavailable("timeout")) as readers,
        ):
            with mute_logger("odoo.http"):
                error = self._refused(lambda: self._set_company(document))
            # The web client shows the message of this exact class only.
            self.assertEqual(error, "odoo.exceptions.UserError")
            self.assertEqual(readers[document.paperless_id], set())
            self.env.invalidate_all()
            self.assertEqual(document.company_id, self.company)
            self._assert_same_readers_after_retry(document, readers, [self.colleague])

    def test_a_later_failure_is_repaired(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        with self._archive(), self._paperless_readers() as readers:
            with (
                patch.object(
                    type(document), "document_detail",
                    side_effect=UserError("later step"),
                ),
                mute_logger("odoo.http"),
            ):
                error = self._refused(lambda: self._set_company(document))
            self.assertEqual(error, "odoo.exceptions.UserError")
            self.assertEqual(readers[document.paperless_id], set())
            self.env.invalidate_all()
            self.assertEqual(document.company_id, self.company)
            self._assert_same_readers_after_retry(document, readers, [self.colleague])

    def test_a_refused_change_of_a_person_is_repaired(self):
        """The other changes of access that stop after a call to Paperless."""
        irreversible = self.env.ref(
            "usl_access_control.group_irreversible_actions", raise_if_not_found=False,
        )
        if not irreversible:
            self.skipTest("usl_access_control is not installed")
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        self.boss.group_ids |= self.env.ref("base.group_system") | irreversible
        mapping = self.env["usl.paperless.user.mapping"].sudo().search(
            [("user_id", "=", self.colleague.id)],
        )
        group = self.env.ref("usl_documents.group_documents_user")
        for model, record, values in (
            ("res.users", self.colleague, {"group_ids": [Command.unlink(group.id)]}),
            ("usl.paperless.user.mapping", mapping, {"active": False}),
        ):
            with (
                self.subTest(model=model),
                self._archive(),
                self._paperless_readers(PaperlessUnavailable("timeout")) as readers,
            ):
                arguments = [record.ids, values]
                with mute_logger("odoo.http"):
                    error = self._refused(
                        lambda: self._call(model, "write", arguments),  # noqa: B023
                    )
                self.assertEqual(error, "odoo.exceptions.UserError")
                self.assertEqual(readers[document.paperless_id], set())
                self._assert_same_readers_after_retry(
                    document, readers, [self.colleague],
                )

    def test_nothing_is_marked_after_a_success(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="company")
        with self._archive(), self._paperless_readers() as readers:
            self._set_company(document)
        self.env.invalidate_all()
        self.assertEqual(document.company_id, self.second)
        self.assertEqual(document.permission_sync_state, "synchronized")
        self.assertEqual(readers[document.paperless_id], set())
