"""A posted expense keeps its receipt in Documents without another decision."""

import hashlib
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.hr_expense.tests.common import TestExpenseCommon
from odoo.addons.usl_documents.models.paperless_client import PaperlessClient

RECEIPT = b"%PDF-1.4 synthetic receipt of a posted expense"
CHECKSUM = hashlib.sha256(RECEIPT).hexdigest()


@tagged("post_install", "-at_install", "usl_documents")
class TestPostedExpenseEvidence(TestExpenseCommon):
    def setUp(self):
        super().setUp()
        catalog = {
            "tags": [],
            "correspondents": [],
            "document_types": [],
            "custom_fields": [],
            "storage_paths": [],
        }
        ids = iter(range(9000, 9900))
        for name, options in {
            "search": {"return_value": {"results": []}},
            "metadata_catalog": {"return_value": catalog},
            "set_document_permissions": {"return_value": {}},
            "create_metadata": {
                "side_effect": lambda _endpoint, values: {"id": next(ids), **values},
            },
            "update_document_metadata": {
                "side_effect": lambda paperless_id, _values: {
                    "id": paperless_id, "title": "Receipt", "checksum": CHECKSUM,
                },
            },
        }.items():
            patcher = patch.object(PaperlessClient, name, **options)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(
            PaperlessClient, "upload_multipart", return_value="task-receipt",
        )
        self.upload = patcher.start()
        self.addCleanup(patcher.stop)

    def _expense(self, **values):
        expense = self.create_expenses(values)
        receipt = self.env["ir.attachment"].create(
            {
                "name": "receipt.pdf",
                "raw": RECEIPT,
                "mimetype": "application/pdf",
                "res_model": "hr.expense",
                "res_id": expense.id,
            },
        )
        expense._message_set_main_attachment_id(receipt, force=True)
        return expense

    def _document(self, **values):
        return self.env["usl.document"].sudo().create(
            {
                "name": "Receipt",
                "paperless_id": 7301,
                "company_id": self.env.company.id,
                "confidentiality": "accounting",
                "accounting_evidence": True,
                "review_state": "classified",
                "permission_sync_state": "synchronized",
                "checksum": CHECKSUM,
                "metadata_hash": "0" * 64,
                **values,
            },
        )

    def _operation(self, record):
        return self.env["usl.document.operation"].sudo().search(
            [("res_model", "=", record._name), ("res_id", "=", record.id)],
        )

    def _post(self, expense):
        expense.action_submit()
        expense.with_user(self.expense_user_manager).action_approve()
        if expense.payment_mode == "own_account":
            self.post_expenses_with_wizard(expense)
        else:
            expense.action_post()
        entry = expense.account_move_id
        self.assertEqual(entry.state, "posted")
        self.assertEqual(entry.attachment_ids.mapped("name"), ["receipt.pdf"])
        return entry

    def _assert_evidence(self, document, entry):
        operation = self._operation(entry)
        self.assertEqual(operation.state, "archived")
        self.assertEqual(
            operation.source_attachment_id.usl_documents_ledger_state,
            "archived_evidence",
        )
        link = document.sudo().link_ids.filtered(
            lambda item: item.res_model == "account.move" and item.res_id == entry.id,
        )
        self.assertTrue(link.active)
        self.assertEqual(
            (link.archive_mode, link.policy_role), ("mandatory", "evidence"),
        )
        self.assertFalse(entry.document_archive_failure_count)
        self.upload.assert_not_called()

    def _archived_receipt_follows(self, **values):
        expense = self._expense(**values)
        document = self._document()
        document.link_to_record("hr.expense", expense.id)
        self._operation(expense)._process_native_attachment()
        entry = self._post(expense)
        self._operation(entry)._process_native_attachment()
        self._assert_evidence(document, entry)

    def test_receipt_of_an_employee_expense_follows_to_the_entry(self):
        self._archived_receipt_follows()

    def test_receipt_of_a_company_expense_follows_to_the_entry(self):
        self._archived_receipt_follows(
            payment_mode="company_account", vendor_id=self.partner_a.id,
        )

    def test_one_decision_on_the_expense_settles_the_entry(self):
        expense = self._expense()
        document = self._document()
        self._operation(expense)._process_native_attachment()
        entry = self._post(expense)
        self._operation(entry)._process_native_attachment()
        self.assertEqual(self._operation(expense).state, "duplicate")
        self.assertEqual(self._operation(entry).state, "duplicate")
        document.link_to_record("hr.expense", expense.id)
        self.assertEqual(self._operation(expense).state, "archived")
        self._assert_evidence(document, entry)

    def test_the_entry_keeps_the_version_that_holds_the_receipt(self):
        expense = self._expense()
        document = self._document(checksum="f" * 64)
        for number, checksum in (("7301", CHECKSUM), ("7302", "f" * 64)):
            self.env["usl.document.version"].sudo().create(
                {
                    "document_id": document.id,
                    "paperless_version_id": number,
                    "label": number,
                    "mime_type": "application/pdf",
                    "checksum": checksum,
                    "is_current": number == "7302",
                    "is_received_original": number == "7301",
                    "source": "odoo_upload",
                },
            )
        self._operation(expense)._process_native_attachment()
        entry = self._post(expense)
        self._operation(entry)._process_native_attachment()
        document.link_to_record("hr.expense", expense.id, version_id="7301")
        self._assert_evidence(document, entry)
        self.assertEqual(
            document.link_ids.filtered("active").mapped("version_id"),
            ["7301", "7301"],
        )

    def test_poster_who_cannot_read_the_document_learns_nothing(self):
        expense = self._expense()
        document = self._document(name="Restricted receipt")
        document.link_to_record("hr.expense", expense.id)
        entry = self._post(expense)
        operation = self._operation(entry)
        operation.with_context(usl_documents_ingestion_write=True).write(
            {"user_id": self.expense_user_manager_2.id},
        )
        self.assertFalse(
            document.sudo(False).with_user(self.expense_user_manager_2).has_access("read"),
        )
        with patch.object(
            type(self.env["account.move"]), "check_access", return_value=None,
        ):
            operation._process_native_attachment()
        self._assert_evidence(document, entry)
        self.assertFalse(operation.document_id)

    def test_restricted_document_does_not_follow(self):
        expense = self._expense()
        document = self._document(confidentiality="hr", access_scope="company")
        document.link_to_record("hr.expense", expense.id)
        entry = self._post(expense)
        self._operation(entry)._process_native_attachment()
        self.assertEqual(self._operation(entry).state, "duplicate")
        self.assertFalse(
            document.sudo().link_ids.filtered(
                lambda item: item.res_model == "account.move",
            ),
        )
