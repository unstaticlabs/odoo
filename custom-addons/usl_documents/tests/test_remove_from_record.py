"""Remove a file from its record only when Documents keeps the same file."""

import hashlib
import json
from itertools import product
from unittest.mock import patch

from odoo import SUPERUSER_ID, Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, JsonRpcException, tagged
from odoo.tools import mute_logger

from odoo.addons.usl_documents.models.paperless_client import (
    PaperlessClient,
    PaperlessNotFound,
    PaperlessUnavailable,
)

from .test_single_copy import CHECKSUM, CONTENT, SingleCopyCommon

REPLACED = CONTENT + b", then replaced"


@tagged("post_install", "-at_install", "usl_documents")
class TestRemoveFromRecord(SingleCopyCommon, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "usl_access_control" not in cls.env.registry._init_modules:
            cls.skipTest(cls, "The rule comes with usl_access_control")
        cls.env.ref("usl_pocketid.provider_pocketid")._usl_pocketid_environment_write(
            {"enabled": False},
        )
        cls.authorized = cls._person(
            "copy-authorized",
            "project.group_project_user",
            "usl_access_control.group_irreversible_actions",
        )
        groups = cls.env.ref("usl_documents.group_documents_user") | cls.env.ref(
            "project.group_project_user",
        )
        cls.agent = cls.env["usl.agent"].with_user(cls.user).create(
            {
                "name": "Synthetic helper",
                "purpose": "Remove synthetic files.",
                "owner_id": cls.user.id,
                "company_id": cls.company.id,
                "company_ids": [Command.set(cls.company.ids)],
                "delegated_group_ids": [Command.set(groups.ids)],
                "access_mode": "read_write",
            },
        ).user_id

    def _refused_by_paperless(self, message_type=None, name="notes.txt"):
        """Return a file that Paperless cannot read, on its record only."""
        attachment = self.env["ir.attachment"].with_user(self.user).create(
            {
                "name": name,
                "raw": b"<!DOCTYPE html><p>Synthetic page</p>",
                "mimetype": "text/plain",
                "res_model": self.task._name,
                "res_id": self.task.id,
            },
        )
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)],
        )
        if operation:
            operation._keep_unsupported_file_on_record("text/html")
        self.assertEqual(attachment.sudo().usl_documents_archive_mode, "never")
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
        self.env.flush_all()
        return attachment

    def _delete_in_the_browser(self, attachment, person):
        self.authenticate(person.login, person.login)
        return self.make_jsonrpc_request(
            "/mail/attachment/delete", {"attachment_id": attachment.id},
        )

    def test_a_file_that_paperless_refuses_keeps_the_last_copy_rule(self):
        for message_type, name in (
            (None, "notes.txt"),
            ("notification", "notes.txt"),
            ("comment", "notes.txt"),
            (None, "notes.zip"),
        ):
            with self.subTest(message_type=message_type, name=name):
                attachment = self._refused_by_paperless(message_type, name)
                with (
                    mute_logger("odoo.http", "odoo.addons.usl_access_control.models.base"),
                    self.assertRaises(JsonRpcException),
                ):
                    self._delete_in_the_browser(attachment, self.user)
                self.assertTrue(attachment.exists())
                # The connector calls the same method, with or without sudo.
                for person in (self.user, self.agent):
                    for caller in (
                        attachment.with_user(person),
                        attachment.with_user(person).sudo(),
                    ):
                        with (
                            mute_logger("odoo.addons.usl_access_control.models.base"),
                            self.assertRaises(AccessError),
                        ):
                            caller.unlink()
                self.assertTrue(attachment.exists())
                attachment_id = attachment.id
                self._delete_in_the_browser(attachment, self.authorized)
                self.assertFalse(attachment.exists())
                self.assertTrue(
                    self.env["usl.audit.event"].sudo().search_count(
                        [
                            ("actor_id", "=", self.authorized.id),
                            ("event_type", "=", "protected_action"),
                            ("model_name", "=", "ir.attachment"),
                            ("record_ids", "=", str([attachment_id])),
                        ],
                    ),
                )

    def _archived(self):
        """Return an attachment, its operation, and the document of both."""
        document = self._document(paperless_id=7100 + self.env["usl.document"].search_count([]))
        document.link_to_record(self.task._name, self.task.id)
        attachment, operation = self._queued_attachment(self.task)
        operation.write(
            {"state": "archived", "document_id": document.id, "checksum": CHECKSUM},
        )
        self.env.flush_all()
        return attachment, operation, document

    def _paperless(self, checksum=CHECKSUM, error=None):
        return patch.object(
            PaperlessClient,
            "get_document",
            side_effect=error,
            return_value={"id": 1, "versions": [{"checksum": checksum}]},
        )

    def _remove(self, attachment, person, removal="unlink"):
        return attachment.with_user(person).action_remove_archived_from_record(removal)

    def _detail(self, attachment, person):
        self.env.invalidate_all()
        return attachment.with_user(person).get_keep_in_documents_details(
            attachment.ids,
        )[str(attachment.id)]

    def _assert_last_copy_is_protected(self, attachment, message=None):
        """Only a person with the right can remove it, and reads the truth."""
        for person in (self.user, self.agent):
            with self.subTest(person=person.login):
                with (
                    mute_logger("odoo.addons.usl_access_control.models.base"),
                    self.assertRaises((AccessError, UserError)) as refusal,
                    self.cr.savepoint(),
                ):
                    self._remove(attachment, person)
                if message:
                    self.assertIn(message, str(refusal.exception))
                self.assertTrue(attachment.exists())
        self.authenticate(self.user.login, self.user.login)
        with mute_logger("odoo.http"), self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/mail/attachment/delete", {"attachment_id": attachment.id},
            )
        self.assertTrue(attachment.exists())
        attachment_id = attachment.id
        result = self._remove(attachment, self.authorized)
        self.assertFalse(attachment.exists())
        self.assertIn("permanently deleted", result["message"])
        self.assertNotIn("remains in Documents", result["message"])
        self.assertTrue(
            self.env["usl.audit.event"].sudo().search_count(
                [
                    ("actor_id", "=", self.authorized.id),
                    ("event_type", "=", "protected_action"),
                    ("model_name", "=", "ir.attachment"),
                    ("record_ids", "=", str([attachment_id])),
                ],
            ),
        )

    def test_an_archived_file_is_removed_without_the_right(self):
        for person in (self.user, self.agent, self.authorized):
            with self.subTest(person=person.login), self._paperless() as asked:
                attachment, _operation, document = self._archived()
                self.assertTrue(
                    self._detail(attachment, person)["can_remove_from_record"],
                )
                result = self._remove(attachment, person)
                self.assertFalse(attachment.exists())
                self.assertIn("remains in Documents", result["message"])
                self.assertEqual(document.availability_state, "available")
                asked.assert_called_once()

    def _keep(self, attachment, person):
        return attachment.with_user(person).action_remove_from_record_keep_in_documents()

    def _assert_nothing_changes(self, attachment, person, message):
        with self.assertRaisesRegex(UserError, message), self.cr.savepoint():
            self._keep(attachment, person)
        self.assertTrue(attachment.exists())

    def test_people_and_agents_remove_a_file_that_documents_keeps(self):
        for person in (self.user, self.agent, self.authorized):
            with self.subTest(person=person.login), self._paperless() as asked:
                attachment, _operation, document = self._archived()
                before = self.env["usl.audit.event"].sudo().search_count(
                    [("event_type", "=", "protected_action")],
                )
                result = self._keep(attachment, person)
                self.assertFalse(attachment.exists())
                self.assertEqual(result["document_id"], document.id)
                self.assertIn("remains in Documents", result["message"])
                self.assertEqual(document.availability_state, "available")
                self.assertFalse(self._links(document))
                asked.assert_called_once()
                self.assertEqual(
                    self.env["usl.audit.event"].sudo().search_count(
                        [("event_type", "=", "protected_action")],
                    ),
                    before,
                )
                if person == self.agent:
                    # Its changes need the connector: see the test below.
                    continue
                # The way back: the same person links the document again.
                document.with_user(person).link_to_record(
                    self.task._name, self.task.id,
                )
                self.assertEqual(
                    self._links(document), {(self.task._name, self.task.id)},
                )

    def _connector(self, key, model, method, ids, **values):
        """Call a method as the connector of an Agent does."""
        return self.url_open(
            f"/json/2/{model}/{method}",
            data=json.dumps(
                {
                    "ids": ids,
                    "context": {
                        "allowed_company_ids": self.company.ids, "lang": "en_US",
                    },
                    **values,
                },
            ),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "X-Odoo-Database": self.cr.dbname,
            },
        )

    def _agent_key(self):
        self.user.usl_identity_classification = "active"
        agent = self.env["usl.agent"].sudo().search([("user_id", "=", self.agent.id)])
        wizard = self.env["usl.agent.key.wizard"].with_user(self.user).create(
            {"agent_id": agent.id, "name": "Synthetic connector"},
        )
        return type(wizard).action_generate.__wrapped__(wizard)["context"]["default_key"]

    def test_an_agent_removes_a_file_through_the_connector(self):
        key = self._agent_key()
        attachment, _operation, document = self._archived()
        self.env.flush_all()
        with (
            self._paperless(),
            mute_logger("odoo.http", "odoo.addons.usl_access_control.controllers.json2"),
        ):
            # The action that can delete a last copy stays closed to Agents.
            refused = self._connector(
                key, "ir.attachment", "action_remove_archived_from_record",
                attachment.ids,
            )
            self.assertEqual(refused.status_code, 403, refused.text)
            self.assertTrue(attachment.exists())
            with patch.object(
                PaperlessClient, "get_document", side_effect=PaperlessUnavailable("down"),
            ):
                refused = self._connector(
                    key, "ir.attachment", "action_remove_from_record_keep_in_documents",
                    attachment.ids,
                )
            self.assertEqual(refused.status_code, 422, refused.text)
            self.assertIn("Try again", refused.text)
            self.assertTrue(attachment.exists())
            done = self._connector(
                key, "ir.attachment", "action_remove_from_record_keep_in_documents",
                attachment.ids,
            )
            self.assertEqual(done.status_code, 200, done.text)
            self.assertEqual(done.json()["document_id"], document.id)
            self.env.invalidate_all()
            self.assertFalse(attachment.exists())
            self.assertFalse(self._links(document))
            # The way back is open to the same Agent.
            again = self._connector(
                key, "usl.document", "link_to_record", document.ids,
                res_model=self.task._name, res_id=self.task.id,
            )
            self.assertEqual(again.status_code, 200, again.text)
        self.env.invalidate_all()
        self.assertEqual(self._links(document), {(self.task._name, self.task.id)})

    def test_the_action_that_keeps_the_file_never_deletes_a_last_copy(self):
        """Not even for a person who may delete permanently."""
        for person in (self.user, self.agent, self.authorized):
            for error, checksum in (
                (PaperlessUnavailable("down"), CHECKSUM),
                (PaperlessNotFound("gone"), CHECKSUM),
                (None, "f" * 64),
            ):
                with (
                    self.subTest(person=person.login, error=error),
                    self._paperless(checksum, error),
                ):
                    attachment, _operation, document = self._archived()
                    self._assert_nothing_changes(attachment, person, "Try again")
                    self.assertTrue(self._links(document))
            with self.subTest(person=person.login, state="trashed"), self._paperless():
                attachment, _operation, document = self._archived()
                self._set_state(
                    self.env["usl.document"]._find_same_content(CHECKSUM, self.company),
                    "trashed",
                )
                self._assert_nothing_changes(attachment, person, "must restore")
            with self.subTest(person=person.login, state="replaced"), self._paperless():
                attachment, _operation, document = self._archived()
                attachment.sudo().write({"raw": REPLACED})
                self._assert_nothing_changes(
                    attachment, person, "not safely archived yet",
                )

    def test_the_action_that_keeps_the_file_needs_the_rights_on_the_record(self):
        attachment, _operation, _document = self._archived()
        reader = self._person("copy-reader")
        with self._paperless(), self.assertRaises(AccessError):
            self._keep(attachment, reader)
        self.assertTrue(attachment.exists())

    def test_a_held_file_is_kept_only_in_a_document_that_the_person_can_attach(self):
        document = self._document()
        for person in (self.user, self.agent):
            with self.subTest(person=person.login):
                attachment, operation = self._queued_attachment(self.task)
                with self._archive():
                    operation._process_native_attachment()
                self.assertEqual(operation.state, "duplicate")
                document.sudo().with_context(usl_documents_policy_write=True).write(
                    {"confidentiality": "hr"},
                )
                with self._paperless():
                    self._assert_nothing_changes(
                        attachment, person, "Ask a Documents administrator",
                    )
                document.sudo().with_context(usl_documents_policy_write=True).write(
                    {"confidentiality": "internal"},
                )
                with self._paperless():
                    result = self._keep(attachment, person)
                self.assertEqual(result["document_id"], document.id)
                self.assertFalse(attachment.exists())
                self.assertTrue(operation.acknowledged)

    def _linked_record_document(self, submitter):
        """Return a file of a colleague, whose readers are those of its record."""
        attachment, _operation, document = self._archived()
        document.sudo().with_context(
            usl_documents_policy_write=True, usl_documents_cache_write=True,
        ).write(
            {"access_scope": "linked_record", "submitted_by_id": submitter.id},
        )
        document._recompute_linked_record_access()
        self.env.flush_all()
        return attachment, document

    def test_the_file_stays_when_the_person_could_not_attach_it_again(self):
        """Only its record opens this document. For an Agent: see the next test."""
        french = "vous ne pourriez plus la joindre"
        with self._paperless():
            attachment, document = self._linked_record_document(self.colleague)
            as_person = document.with_user(self.user)
            self.assertTrue(as_person.has_access("write"))
            with patch.object(PaperlessClient, "set_document_permissions") as sent:
                self._assert_nothing_changes(
                    attachment.with_context(lang="fr_FR"), self.user, french,
                )
            sent.assert_not_called()
            self.assertTrue(self._links(document))
            self.assertTrue(as_person.has_access("write"))

    def test_the_file_goes_when_the_person_can_still_attach_it(self):
        with self._paperless(), self.subTest("the person sent it"):
            attachment, document = self._linked_record_document(self.user)
            self._keep(attachment, self.user)
            self.assertFalse(attachment.exists())
            document.with_user(self.user).link_to_record(self.task._name, self.task.id)
        with self._paperless(), self.subTest("another record opens it"):
            attachment, document = self._linked_record_document(self.colleague)
            document.link_to_record(self.project._name, self.project.id)
            self._keep(attachment, self.user)
            self.assertFalse(attachment.exists())
            document.with_user(self.user).link_to_record(self.task._name, self.task.id)

    def test_an_agent_reads_why_the_file_stays(self):
        attachment, document = self._linked_record_document(self.colleague)
        key = self._agent_key()
        with (
            self._paperless(),
            mute_logger("odoo.http", "odoo.addons.usl_access_control.controllers.json2"),
        ):
            refused = self._connector(
                key, "ir.attachment", "action_remove_from_record_keep_in_documents",
                attachment.ids,
            )
        self.assertEqual(refused.status_code, 422, refused.text)
        self.assertIn("could not attach it again", refused.text)
        self.env.invalidate_all()
        self.assertTrue(attachment.exists())
        self.assertTrue(self._links(document))

    def _two_files_of_one_document(self):
        """Return two attachments of the task, each one a version of a document."""
        document = self._document_with_two_versions()
        files = []
        for number, content in (("7301", CONTENT), ("7302", REPLACED)):
            document.link_to_record(self.task._name, self.task.id, version_id=number)
            attachment = self.env["ir.attachment"].with_user(self.user).create(
                {
                    "name": f"{number}.pdf",
                    "raw": content,
                    "mimetype": "application/pdf",
                    "res_model": self.task._name,
                    "res_id": self.task.id,
                },
            )
            self.env["usl.document.operation"].sudo().search(
                [("source_attachment_id", "=", attachment.id)],
            ).write(
                {
                    "state": "archived",
                    "document_id": document.id,
                    "checksum": hashlib.sha256(content).hexdigest(),
                },
            )
            files.append(attachment)
        self.env.flush_all()
        return document, *files

    def test_the_link_stays_for_the_other_file_of_the_document(self):
        for name, remove in (("keep", self._keep), ("remove", self._remove)):
            for order in (1, -1):
                with (
                    self.subTest(name, order=order),
                    self.cr.savepoint() as savepoint,
                    self._paperless_with_two_versions(),
                ):
                    document, *files = self._two_files_of_one_document()
                    first, second = files[::order]
                    left = f"Version {second.name.removesuffix('.pdf')}"
                    result = remove(first, self.user)
                    self.assertFalse(first.exists())
                    self.assertIn("another of its files", result["message"])
                    self.assertEqual(
                        self._links(document), {(self.task._name, self.task.id)},
                    )
                    self.assertEqual(self._shown_versions(document), [left])
                    result = remove(second, self.user)
                    self.assertIn("remains in Documents", result["message"])
                    self.assertFalse(self._links(document))
                    savepoint.rollback()

    def test_a_link_that_is_made_again_is_a_new_link(self):
        """Whether the former link was removed or only deactivated."""
        for record, former, code in product(
            (self.task, self.partner), ("removed", "deactivated"),
            ("link_to_record", "create"),
        ):
            with (
                self.subTest(record._name, former=former, code=code),
                self.cr.savepoint() as savepoint,
            ):
                document = self._document_with_two_versions()
                document.sudo().with_context(usl_documents_policy_write=True).write(
                    {"access_scope": "linked_record"},
                )
                for number in ("7301", "7302"):
                    document.link_to_record(record._name, record.id, version_id=number)
                link = document.sudo().link_ids
                self.assertTrue(link.other_version_ids)
                readers = document.sudo().permitted_user_ids
                self.assertIn(self.user, readers)
                if former == "removed":
                    document.unlink_from_record(record._name, record.id)
                else:
                    link.write({"active": False})
                self.assertFalse(self._links(document))
                self.assertNotEqual(document.sudo().permitted_user_ids, readers)
                if code == "create":
                    again = self.env["usl.document.link"].sudo().create(
                        {
                            "document_id": document.id,
                            "res_model": record._name,
                            "res_id": record.id,
                            "record_name": record.display_name,
                            "company_id": self.company.id,
                            "version_id": "7302",
                        },
                    )
                    document._recompute_linked_record_access()
                else:
                    again = document.link_to_record(
                        record._name, record.id, version_id="7302",
                    ).sudo()
                self.assertEqual(again == link, former == "deactivated")
                self.assertTrue(again.active)
                self.assertEqual(again.version_id, "7302")
                self.assertFalse(again.other_version_ids)
                self.assertEqual(self._links(document), {(record._name, record.id)})
                self.assertEqual(document.sudo().permitted_user_ids, readers)
                savepoint.rollback()

    def _link_of_an_older_version(self, document):
        """Make the link as Odoo made it before it named several files."""
        link = document.sudo().link_ids.filtered("active")
        link.write({"version_id": "7301", "other_version_ids": [Command.clear()]})
        self.env.flush_all()
        self.env.invalidate_all()
        return link

    def test_a_link_from_before_names_each_file_of_the_record(self):
        document, _first, second = self._two_files_of_one_document()
        self._link_of_an_older_version(document)
        [shown] = self._shown_versions(document)
        self.assertIn("Version 7301", shown)
        self.assertIn("Version 7302", shown)
        # Another person's record does not add a file here.
        second.sudo().write({"res_id": self.task.copy().id})
        self.env.flush_all()
        self.assertEqual(self._shown_versions(document), ["Version 7301"])

    def test_a_link_from_before_never_names_a_removed_file(self):
        for name, remove in (("keep", self._keep), ("remove", self._remove)):
            for order in (1, -1):
                with (
                    self.subTest(name, order=order),
                    self.cr.savepoint() as savepoint,
                    self._paperless_with_two_versions(),
                ):
                    document, *files = self._two_files_of_one_document()
                    link = self._link_of_an_older_version(document)
                    removed, kept = files[::order]
                    remove(removed, self.user)
                    number = kept.name.removesuffix(".pdf")
                    self.assertEqual(
                        self._shown_versions(document), [f"Version {number}"],
                    )
                    self.assertEqual(link.version_id, number)
                    savepoint.rollback()

    @staticmethod
    def _paperless_with_two_versions():
        versions = [
            {"checksum": hashlib.sha256(content).hexdigest()}
            for content in (CONTENT, REPLACED)
        ]
        return patch.object(
            PaperlessClient, "get_document", return_value={"id": 1, "versions": versions},
        )

    def _replace_file(self, attachment, content, document=None):
        """Replace the content of a file; Documents archives it in a document."""
        attachment.sudo().write({"raw": content})
        if document:
            self.env["usl.document.operation"].sudo().search(
                [
                    ("source_attachment_id", "=", attachment.id),
                    ("source_attachment_checksum", "=", attachment.sudo().checksum),
                ],
            ).write(
                {
                    "state": "archived",
                    "document_id": document.id,
                    "checksum": hashlib.sha256(content).hexdigest(),
                },
            )
        self.env.flush_all()
        self.env.invalidate_all()

    def test_a_file_that_moved_to_another_document_counts_there_only(self):
        """Its former document has no file of the record after the removal."""
        moved_content = CONTENT + b", then moved"
        for name, remove in (("keep", self._keep), ("trash", None)):
            with (
                self.subTest(name),
                self.cr.savepoint() as savepoint,
                self._paperless_with_two_versions(),
            ):
                document, first, second = self._two_files_of_one_document()
                other = self._document(
                    checksum=hashlib.sha256(moved_content).hexdigest(),
                    paperless_id=7999,
                )
                self._replace_file(second, moved_content, other)
                self.assertEqual(self._shown_versions(document), ["Version 7301"])
                if remove:
                    remove(first, self.user)
                    self.assertFalse(self._links(document))
                else:
                    self.assertTrue(self._detail(first, self.manager)["can_move_to_trash"])
                self.assertEqual(second.sudo().raw.content, moved_content)
                savepoint.rollback()

    def _move_file(self, attachment, content, paperless_id):
        """Replace a file; its new content is in another document of the record."""
        other = self._document(
            checksum=hashlib.sha256(content).hexdigest(), paperless_id=paperless_id,
        )
        other.link_to_record(self.task._name, self.task.id)
        self._replace_file(attachment, content, other)
        return other

    def _paperless_with(self, *contents):
        return patch.object(
            PaperlessClient, "get_document",
            return_value={
                "id": 1,
                "versions": [
                    {"checksum": hashlib.sha256(content).hexdigest()}
                    for content in contents
                ],
            },
        )

    def test_a_removed_file_never_comes_back_in_its_former_document(self):
        moved = CONTENT + b", then moved"
        ways = {
            "keep": lambda file: self._keep(file, self.user),
            "remove": lambda file: self._remove(file, self.user),
            "native": lambda file: file.with_user(SUPERUSER_ID).unlink(),
        }
        for (name, remove), order, old in product(
            ways.items(), (1, -1), (False, True),
        ):
            with (
                self.subTest(name, order=order, old=old),
                self.cr.savepoint() as savepoint,
                self._paperless_with(CONTENT, REPLACED, moved),
            ):
                document, *files = self._two_files_of_one_document()
                if old:
                    self._link_of_an_older_version(document)
                gone, stays = files[::order]
                number = stays.name.removesuffix(".pdf")
                self._move_file(gone, moved, 7999)
                remove(gone)
                self.assertFalse(gone.exists())
                self.assertEqual(
                    self._links(document), {(self.task._name, self.task.id)},
                )
                self.assertEqual(self._shown_versions(document), [f"Version {number}"])
                # A person can still name the removed version again.
                document.link_to_record(
                    self.task._name, self.task.id,
                    version_id="7301" if number == "7302" else "7302",
                )
                [shown] = self._shown_versions(document)
                self.assertIn("Version 7301", shown)
                self.assertIn("Version 7302", shown)
                savepoint.rollback()

    def test_a_link_without_any_file_goes_as_in_a_normal_removal(self):
        moved = [CONTENT + b", moved once", CONTENT + b", moved twice"]
        for name, remove in (("keep", self._keep), ("remove", self._remove)):
            for order in (1, -1):
                with (
                    self.subTest(name, order=order),
                    self.cr.savepoint() as savepoint,
                    self._paperless_with(CONTENT, REPLACED, *moved),
                ):
                    document, *files = self._two_files_of_one_document()
                    others = [
                        self._move_file(file, content, paperless_id)
                        for file, content, paperless_id in zip(
                            files, moved, (7998, 7999), strict=True,
                        )
                    ]
                    for file in files[::order]:
                        remove(file, self.user)
                        self.assertFalse(file.exists())
                    for item in (document, *others):
                        self.assertFalse(self._links(item))
                    savepoint.rollback()

    def test_a_former_document_that_the_person_cannot_change_keeps_its_link(self):
        moved = CONTENT + b", then moved"
        with self._paperless_with(CONTENT, moved):
            attachment, _operation, document = self._archived()
            self._move_file(attachment, moved, 7999)
            link = document.sudo().link_ids.filtered("active")
            document.sudo().with_context(usl_documents_policy_write=True).write(
                {"confidentiality": "private", "access_scope": "company"},
            )
            self.env.flush_all()
            self.env.invalidate_all()
            self.assertFalse(document.with_user(self.user).has_access("write"))
            self._keep(attachment, self.user)
        self.assertFalse(attachment.exists())
        self.assertTrue(link.active)
        self.assertFalse(link._named_versions())

    def test_a_file_whose_new_content_waits_still_counts(self):
        """Until the archive has the new content, the link and the document stay."""
        with self._paperless_with_two_versions():
            document, first, second = self._two_files_of_one_document()
            self._replace_file(second, CONTENT + b", not archived yet")
            self.assertFalse(self._detail(first, self.user)["can_move_to_trash"])
            self._keep(first, self.user)
            self.assertEqual(
                self._links(document), {(self.task._name, self.task.id)},
            )
            self.assertEqual(self._shown_versions(document), ["Version 7302"])

    def test_a_file_that_gets_its_former_content_back_counts_again(self):
        document, _first, second = self._two_files_of_one_document()
        other = self._document(checksum="d" * 64, paperless_id=7999)
        self._replace_file(second, CONTENT + b", then moved", other)
        self._replace_file(second, REPLACED)
        [shown] = self._shown_versions(document)
        self.assertIn("Version 7302", shown)

    def test_a_document_with_another_file_on_the_record_does_not_go_to_trash(self):
        document, first, second = self._two_files_of_one_document()
        self.assertFalse(self._detail(first, self.user)["can_move_to_trash"])
        with self._paperless(), self.assertRaisesRegex(UserError, "another file"):
            self._remove(first, self.user, "trash")
        self.assertTrue(first.exists() and second.exists())
        self.assertEqual(document.availability_state, "available")
        self.assertTrue(self._links(document))

    def _file_on_another_model(self, message_type=None):
        """Return a file on a type of record that Documents does not follow."""
        milestone = self.env["project.milestone"].create(
            {"name": "Synthetic milestone", "project_id": self.project.id},
        )
        self.assertNotIn(
            milestone._name, self.env["usl.document.link"]._allowed_models(),
        )
        attachment = self.env["ir.attachment"].with_user(self.user).create(
            {
                "name": "notes.pdf",
                "raw": CONTENT,
                "res_model": milestone._name,
                "res_id": milestone.id,
            },
        )
        if message_type:
            self.env["mail.message"].create(
                {
                    "model": milestone._name,
                    "res_id": milestone.id,
                    "message_type": message_type,
                    "author_id": self.user.partner_id.id,
                    "body": "Synthetic message",
                    "attachment_ids": [Command.link(attachment.id)],
                },
            )
        self.env.flush_all()
        return attachment

    def test_each_path_applies_the_same_rule_on_every_type_of_record(self):
        for message_type in (None, "notification", "comment"):
            with (
                self.subTest(message_type),
                mute_logger("odoo.http", "odoo.addons.usl_access_control.models.base"),
            ):
                attachment = self._file_on_another_model(message_type)
                with self.assertRaises(AccessError) as direct, self.cr.savepoint():
                    attachment.with_user(self.user).unlink()
                self.authenticate(self.user.login, self.user.login)
                response = self.url_open(
                    "/mail/attachment/delete",
                    data=json.dumps({"params": {"attachment_id": attachment.id}}),
                    headers={"Content-Type": "application/json"},
                ).json()
                self.assertEqual(
                    response["error"]["data"]["message"], str(direct.exception),
                )
                self.assertTrue(attachment.exists())
                self._delete_in_the_browser(attachment, self.authorized)
                self.assertFalse(attachment.exists())

    def test_a_file_of_a_message_that_is_not_sent_can_go(self):
        composed = self.env["ir.attachment"].with_user(self.user).create(
            {
                "name": "draft.pdf",
                "raw": CONTENT,
                "res_model": "mail.compose.message",
                "res_id": 0,
            },
        )
        planned = self.env["ir.attachment"].with_user(self.user).create(
            {
                "name": "planned.pdf",
                "raw": CONTENT,
                "res_model": "mail.compose.message",
                "res_id": 0,
            },
        )
        self.env["mail.scheduled.message"].with_user(self.user).create(
            {
                "model": self.task._name,
                "res_id": self.task.id,
                "author_id": self.user.partner_id.id,
                "scheduled_date": "2099-01-01 09:00:00",
                "body": "Synthetic message",
                "attachment_ids": [Command.set(planned.ids)],
            },
        )
        self.assertEqual(planned.res_model, "mail.scheduled.message")
        self.env.flush_all()
        for attachment in (composed, planned):
            with self.subTest(attachment.name):
                self._delete_in_the_browser(attachment, self.user)
                self.assertFalse(attachment.exists())

    def test_a_file_that_documents_does_not_archive_is_the_last_copy_everywhere(self):
        """Each way to remove a .zip or an .html file asks for the same right."""
        for name in ("notes.zip", "page.html"):
            for message_type in (None, "comment"):
                attachment = self._refused_by_paperless(message_type, name)
                message = self.env["mail.message"].search(
                    [("attachment_ids", "in", attachment.ids)],
                )
                message.author_id = self.user.partner_id
                self.assertEqual(
                    attachment.sudo().usl_documents_policy_reason,
                    "unsupported_archive_format",
                )
                ways = {
                    "unlink": lambda item: item.unlink(),
                    "remove": lambda item: item.action_remove_archived_from_record(),
                    "trash": lambda item: item.action_remove_archived_from_record("trash"),
                    "keep": lambda item: item.action_remove_from_record_keep_in_documents(),
                }
                for person in (self.user, self.agent):
                    for way, call in ways.items():
                        with (
                            self.subTest(name, message_type=message_type, way=way),
                            mute_logger("odoo.addons.usl_access_control.models.base"),
                            self.assertRaises((AccessError, UserError)),
                            self.cr.savepoint(),
                        ):
                            call(attachment.with_user(person))
                self.authenticate(self.user.login, self.user.login)
                routes = {"/mail/attachment/delete": {"attachment_id": attachment.id}}
                if message:
                    routes["/mail/message/update_content"] = {
                        "message_id": message.id,
                        "update_data": {"body": "", "attachment_ids": []},
                    }
                for route, params in routes.items():
                    with (
                        self.subTest(name, message_type=message_type, way=route),
                        mute_logger(
                            "odoo.http", "odoo.addons.usl_access_control.models.base",
                        ),
                    ):
                        try:
                            self.make_jsonrpc_request(route, params)
                        except JsonRpcException as error:
                            self.assertIn("AccessError", str(error))
                        self.assertTrue(attachment.exists())
                self.assertTrue(attachment.exists())

    def test_the_native_route_removes_an_archived_file(self):
        attachment, _operation, _document = self._archived()
        self.authenticate(self.user.login, self.user.login)
        with self._paperless():
            self.make_jsonrpc_request(
                "/mail/attachment/delete", {"attachment_id": attachment.id},
            )
        self.assertFalse(attachment.exists())

    def test_a_file_whose_document_is_not_available_is_the_last_copy(self):
        for state in ("trashed", "missing", "permanently_deleted"):
            with self.subTest(state=state), self._paperless():
                attachment, _operation, document = self._archived()
                self._set_state(document, state)
                self.assertFalse(
                    self._detail(attachment, self.user)["can_remove_from_record"],
                )
                self.assertTrue(
                    self._detail(attachment, self.authorized)["can_remove_from_record"],
                )
                self._assert_last_copy_is_protected(
                    attachment,
                    "must restore that document first" if state == "trashed" else None,
                )

    def test_a_replaced_file_is_the_last_copy(self):
        for state in ("pending", "processing", "failed"):
            with self.subTest(state=state), self._paperless():
                attachment, operation, document = self._archived()
                attachment.sudo().write({"raw": REPLACED})
                newest = self.env["usl.document.operation"].sudo().search(
                    [("source_attachment_id", "=", attachment.id)],
                    order="id desc",
                    limit=1,
                )
                self.assertNotEqual(newest, operation)
                newest.write({"state": state})
                self.env.flush_all()
                self._assert_last_copy_is_protected(
                    attachment, None if state == "failed" else "not safely archived yet",
                )
                self.assertEqual(document.availability_state, "available")

    def test_a_replaced_file_that_is_archived_is_removed(self):
        attachment, _operation, document = self._archived()
        attachment.sudo().write({"raw": REPLACED})
        newest = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", attachment.id)], order="id desc", limit=1,
        )
        checksum = hashlib.sha256(REPLACED).hexdigest()
        document.with_context(usl_documents_cache_write=True).write(
            {"checksum": checksum},
        )
        newest.write({"state": "archived", "document_id": document.id})
        with self._paperless(checksum):
            self._remove(attachment, self.user)
        self.assertFalse(attachment.exists())

    def test_paperless_decides_when_it_differs_from_odoo(self):
        cases = {
            "down": {"error": PaperlessUnavailable("down")},
            "gone": {"error": PaperlessNotFound("gone")},
            "other content": {"checksum": "f" * 64},
        }
        for name, answer in cases.items():
            with self.subTest(case=name), self._paperless(**answer):
                attachment, _operation, _document = self._archived()
                self._assert_last_copy_is_protected(attachment, "Try again")

    def test_a_held_file_follows_the_same_rule(self):
        self._document()
        for person in (self.user, self.agent):
            with self.subTest(person=person.login):
                attachment, operation = self._queued_attachment(self.task)
                with self._archive():
                    operation._process_native_attachment()
                self.assertEqual(operation.state, "duplicate")
                with (
                    self._paperless(error=PaperlessUnavailable("down")),
                    mute_logger("odoo.addons.usl_access_control.models.base"),
                    self.assertRaisesRegex(UserError, "Try again"),
                    self.cr.savepoint(),
                ):
                    self._remove(attachment, person)
                with self._paperless():
                    self._remove(attachment, person)
                self.assertFalse(attachment.exists())
                self.assertTrue(operation.acknowledged)

    def test_the_file_can_still_follow_its_document_to_trash(self):
        attachment, _operation, document = self._archived()
        with self._paperless(), patch.object(
            PaperlessClient, "trash_document", return_value={},
        ):
            self._remove(attachment, self.user, "trash")
        self.assertFalse(attachment.exists())
        self.assertEqual(document.availability_state, "trashed")

    def test_a_file_that_is_not_archived_does_not_go_to_trash(self):
        attachment, _operation, document = self._archived()
        with (
            self._paperless(error=PaperlessUnavailable("down")),
            patch.object(PaperlessClient, "trash_document") as trash,
            mute_logger("odoo.addons.usl_access_control.models.base"),
            self.assertRaisesRegex(UserError, "Try again"),
        ):
            self._remove(attachment, self.user, "trash")
        trash.assert_not_called()
        self.assertTrue(attachment.exists())
        self.assertEqual(document.availability_state, "available")
