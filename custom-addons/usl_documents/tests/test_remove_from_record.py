"""Remove a file from its record only when Documents keeps the same file."""

import hashlib
from unittest.mock import patch

from odoo import Command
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
