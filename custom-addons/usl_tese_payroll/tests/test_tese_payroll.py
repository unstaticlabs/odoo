import hashlib
import importlib.util
from datetime import date
from unittest.mock import ANY, MagicMock, patch

from dateutil.relativedelta import relativedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged
from odoo.tools import file_path
from odoo.tools.safe_eval import safe_eval

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..models.tese_payslip_settlement import _label_periods
from odoo.addons.mail.tests.common import mail_new_test_user
from odoo.addons.usl_documents.models.paperless_client import PaperlessClient
from odoo.addons.usl_tese_payroll.models.constants import (
    TESE_COMPONENTS,
    TESE_INTERNAL_WRITE_TOKEN,
)


@tagged("post_install", "-at_install", "usl_tese_payroll")
class TestTesePayroll(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.collector = cls.env["res.partner"].create({
            "name": "URSSAF TESE Test",
            "company_id": cls.company.id,
        })
        cls.payroll_journal = cls.env["account.journal"].create({
            "name": "TESE Payroll Test",
            "code": "TSTP",
            "type": "general",
            "company_id": cls.company.id,
        })
        cls.company.sudo().write({
            "tese_payroll_journal_id": cls.payroll_journal.id,
            "tese_collector_partner_id": cls.collector.id,
        })
        cls.accounts_by_code = {}
        amounts = {
            "641100": 3000.0,
            "645100": 600.0,
            "645200": 50.0,
            "645300": 150.0,
            "633300": 30.0,
            "633500": 20.0,
            "421000": 2300.0,
            "431000": 1100.0,
            "437020": 100.0,
            "437030": 250.0,
            "442100": 100.0,
        }
        cls.amounts = amounts
        for component in TESE_COMPONENTS:
            liability = component["side"] == "credit"
            account = cls.env["account.account"].create({
                "name": f"TESE Test {component['name']}",
                "code": component["code"],
                "account_type": (
                    "liability_current" if liability else "expense"
                ),
                "reconcile": liability,
                "company_ids": [Command.set(cls.company.ids)],
            })
            cls.accounts_by_code[component["code"]] = account

        # Structural HR fixtures need the HR administrator because creating an
        # employee also creates its underlying resource.resource record.
        cls.employee = cls.env["hr.employee"].sudo().create({
            "name": "Alice Payroll",
            "company_id": cls.company.id,
            "work_email": "alice.payroll@example.test",
        })
        cls.employee.version_id.write({
            "date_version": date(2026, 1, 1),
            "contract_date_start": date(2026, 1, 1),
            "wage": 3000.0,
            "hours_per_week": 35.0,
        })
        cls.profile = cls.env["usl.tese.profile"].sudo().create({
            "name": "Alice TESE 2026",
            "company_id": cls.company.id,
            "employee_id": cls.employee.id,
            "hr_version_id": cls.employee.version_id.id,
            "collector_partner_id": cls.collector.id,
            "valid_from": date(2026, 1, 1),
            "default_hours": 151.67,
            "gross_salary": 3000.0,
            "employee_contribution_total": 600.0,
            "employer_contribution_total": 850.0,
            "net_social": 2400.0,
            "net_before_tax": 2400.0,
            "income_tax_base": 2400.0,
            "income_tax_rate": 4.1667,
            "income_tax_amount": 100.0,
            "net_paid": 2300.0,
            "component_line_ids": [
                Command.create({
                    **component,
                    "account_id": cls.accounts_by_code[component["code"]].id,
                    "amount": amounts[component["code"]],
                })
                for component in TESE_COMPONENTS
            ],
        })

        company_commands = [Command.set(cls.company.ids)]
        cls.hr_only_user = mail_new_test_user(
            cls.env,
            name="TESE HR only",
            login="tese_hr_only",
            groups="base.group_user,hr.group_hr_manager",
            company_ids=company_commands,
        )
        cls.accounting_only_user = mail_new_test_user(
            cls.env,
            name="TESE accounting only",
            login="tese_accounting_only",
            groups="base.group_user,account.group_account_readonly",
            company_ids=company_commands,
        )
        cls.accountant_no_hr_user = mail_new_test_user(
            cls.env,
            name="TESE accountant without HR",
            login="tese_accountant_no_hr",
            groups="base.group_user,account.group_account_user",
            company_ids=company_commands,
        )
        cls.readonly_user = mail_new_test_user(
            cls.env,
            name="TESE combined readonly",
            login="tese_combined_readonly",
            groups=(
                "base.group_user,hr.group_hr_manager,"
                "account.group_account_readonly"
            ),
            company_ids=company_commands,
        )
        cls.workflow_user = mail_new_test_user(
            cls.env,
            name="TESE accountant",
            login="tese_accountant",
            groups=(
                "base.group_user,hr.group_hr_manager,"
                "account.group_account_user,"
                "usl_documents.group_documents_hr"
            ),
            company_ids=company_commands,
        )
        cls.config_user = mail_new_test_user(
            cls.env,
            name="TESE configuration manager",
            login="tese_configuration_manager",
            groups=(
                "base.group_user,hr.group_hr_manager,"
                "account.group_account_manager"
            ),
            company_ids=company_commands,
        )
        cls.bank_journal = cls.company_data["default_journal_bank"]
        cls.bank_journal.suspense_account_id.reconcile = True

    def _new_payslip(
        self,
        *,
        month=7,
        year=2026,
        reference=None,
        user=None,
    ):
        user = user or self.workflow_user
        return self.env["usl.tese.payslip"].with_user(user).create({
            "company_id": self.company.id,
            "employee_id": self.employee.id,
            "profile_id": self.profile.id,
            "pay_period": date(year, month, 1),
            "tese_reference": reference or f"TESE-{year}-{month:02d}",
        })

    def _attach_pdf(self, payslip):
        attachment = self.env["ir.attachment"].sudo().create({
            "name": f"{payslip.tese_reference}.pdf",
            "type": "binary",
            "mimetype": "application/pdf",
            "raw": b"%PDF-1.4 TESE payroll test",
            "res_model": payslip._name,
            "res_id": payslip.id,
        })
        payslip.with_user(self.workflow_user).attachment_id = attachment
        return attachment

    def test_document_message_without_the_hr_archive_role(self):
        payslip = self._new_payslip()
        self._attach_pdf(payslip)
        as_reader = payslip.with_user(self.config_user)
        self.assertFalse(
            self.config_user.has_group("usl_documents.group_documents_hr"),
        )

        def message():
            self.env.flush_all()
            self.env.invalidate_all()
            return as_reader.document_status, as_reader.document_message

        before = message()
        document, _version, _content = self._archived_pdf()
        document.with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr", "access_scope": "linked_record"},
        )
        document.link_to_record(payslip._name, payslip.id)

        self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", payslip.attachment_id.id)],
        ).write({"state": "archived", "document_id": document.id})

        # The message is the same with and without a document in the archive.
        self.assertEqual(message(), before)
        self.assertEqual(before[0], "ok")
        self.assertIn("is attached to this payroll record", before[1])
        self.assertNotIn("still being linked", before[1])
        self.env.invalidate_all()
        self.assertIn(
            "archived in Documents",
            payslip.with_user(self.workflow_user)
            .with_context(allowed_company_ids=self.company.ids)
            .document_message,
        )

    def test_document_status_follows_the_active_companies(self):
        """Two reads of one transaction do not share the status."""
        payslip = self._new_payslip()
        self._attach_pdf(payslip)
        document, _version, _content = self._archived_pdf()
        document.with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr", "access_scope": "linked_record"},
        )
        document.link_to_record(payslip._name, payslip.id)
        self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", payslip.attachment_id.id)],
        ).write({"state": "archived", "document_id": document.id})
        second = self.env["res.company"].sudo().create({"name": "Second Payroll"})
        self.workflow_user.sudo().company_ids |= second
        self.env.flush_all()
        self.env.invalidate_all()
        for companies, status in (
            (self.company, "ok"),
            (second, "linked"),
            (self.company | second, "ok"),
        ):
            with self.subTest(companies=companies.mapped("name")):
                self.assertEqual(
                    payslip.with_user(self.workflow_user)
                    .with_context(allowed_company_ids=companies.ids)
                    .document_status,
                    status,
                )

    def _cached_metadata(self, model_name, paperless_id, name, **values):
        values.setdefault("matching_algorithm", "0")
        return (
            self.env[model_name]
            .sudo()
            .with_context(usl_documents_cache_write=True)
            .create({
                "name": name,
                "paperless_id": paperless_id,
                **values,
            })
        )

    def _archived_pdf(
        self,
        content=b"%PDF-1.7 archived TESE payroll",
        *,
        paperless_id=96001,
        name="Archived TESE payroll",
        document_type=None,
        tags=None,
    ):
        checksum = hashlib.sha256(content).hexdigest()
        tags = tags or self.env["usl.paperless.tag"]
        document = self.env["usl.document"].sudo().create({
            "name": name,
            "paperless_id": paperless_id,
            "company_id": self.company.id,
            "confidentiality": "internal",
            "access_scope": "company",
            "review_state": "classified",
            "availability_state": "available",
            "permission_sync_state": "synchronized",
            "mime_type": "application/pdf",
            "original_filename": f"{name}.pdf",
            "checksum": checksum,
            "source": "odoo_upload",
            "document_type_id": document_type.id if document_type else False,
            "tag_ids": [Command.set(tags.ids)],
        })
        version = self.env["usl.document.version"].sudo().create({
            "document_id": document.id,
            "paperless_version_id": str(paperless_id),
            "label": "Original",
            "original_filename": document.original_filename,
            "mime_type": "application/pdf",
            "checksum": checksum,
            "is_current": True,
            "is_received_original": True,
            "source": "odoo_upload",
        })
        return document, version, content

    def _archive_context_for_payslip(self, payslip):
        return {
            "company_id": payslip.company_id.id,
            "confidentiality": "hr",
            "accounting_evidence": True,
            "access_scope": "linked_record",
            "archive_mode": "mandatory",
            "document_role": "evidence",
            "attachment_origin": "documents_workspace",
            "policy_reason": "tese_payroll_evidence",
            "related_records": [
                {
                    "model": payslip._name,
                    "id": payslip.id,
                    "document_role": "evidence",
                },
                {
                    "model": "hr.employee",
                    "id": payslip.employee_id.id,
                    "document_role": "library",
                },
            ],
            "tag_record_ids": [],
            "tag_paperless_ids": [],
            "document_type_record_id": False,
            "document_type_paperless_id": False,
            "correspondent_record_id": False,
            "correspondent_paperless_id": False,
        }

    def _bank_line(self, amount, payment_date, partner, label):
        statement = self.env["account.bank.statement"].create({
            "journal_id": self.bank_journal.id,
            "date": payment_date,
            "name": f"Statement {label}",
        })
        statement_line = self.env["account.bank.statement.line"].create({
            "name": label,
            "payment_ref": label,
            "journal_id": self.bank_journal.id,
            "statement_id": statement.id,
            "amount": -amount,
            "date": payment_date,
            "partner_id": partner.id,
        })
        self.assertEqual(statement_line.move_id.state, "posted")
        candidate = statement_line.move_id.line_ids.filtered(
            lambda line: (
                line.account_id == self.bank_journal.suspense_account_id
                and line.balance > 0
            ),
        )
        self.assertEqual(len(candidate), 1)
        return candidate

    def test_pdf_picker_is_limited_to_the_payslip_company(self):
        payslip = self._new_payslip()
        own_pdf = self.env["ir.attachment"].sudo().create({
            "name": "same-company-payroll.pdf",
            "type": "binary",
            "mimetype": "application/pdf",
            "raw": b"%PDF-1.4 same company",
            "res_model": payslip._name,
            "res_id": payslip.id,
            "company_id": self.company.id,
        })
        other_company = self.env.ref("base.main_company")
        self.assertNotEqual(other_company, self.company)
        other_employee = self.env["hr.employee"].sudo().create({
            "name": "Other company employee",
            "company_id": other_company.id,
        })
        foreign_pdf = self.env["ir.attachment"].sudo().create({
            "name": "other-company-payroll.pdf",
            "type": "binary",
            "mimetype": "application/pdf",
            "raw": b"%PDF-1.4 other company",
            "res_model": other_employee._name,
            "res_id": other_employee.id,
            "company_id": other_company.id,
        })

        field = self.env["usl.tese.payslip"]._fields["attachment_id"]
        domain = safe_eval(field.domain, {"company_id": self.company.id})
        results = (
            self.env["ir.attachment"]
            .with_user(self.workflow_user)
            .with_context(allowed_company_ids=self.company.ids)
            .web_name_search(
                "",
                {
                    "display_name": {},
                    "name": {},
                    "res_name": {},
                    "res_model": {},
                    "res_id": {},
                    "mimetype": {},
                    "company_id": {},
                },
                domain=domain,
                limit=100,
            )
        )

        self.assertIn(own_pdf.id, {result["id"] for result in results})
        self.assertNotIn(foreign_pdf.id, {result["id"] for result in results})
        with self.assertRaises(UserError), self.cr.savepoint():
            payslip.sudo().attachment_id = foreign_pdf

    def test_archived_pdf_picker_defaults_to_unlinked_payroll_matches(self):
        payslip = self._new_payslip()
        payroll_type = self._cached_metadata(
            "usl.paperless.document.type",
            97001,
            "Payroll record",
        )
        payroll_tag = self._cached_metadata(
            "usl.paperless.tag",
            97002,
            "Payroll",
        )
        declaration_tag = self._cached_metadata(
            "usl.paperless.tag",
            97003,
            "Payroll declarations",
        )
        by_type, _version, _content = self._archived_pdf(
            b"%PDF-1.7 suggested by type",
            paperless_id=97011,
            name="Suggested payroll type",
            document_type=payroll_type,
        )
        by_tag, _version, _content = self._archived_pdf(
            b"%PDF-1.7 suggested by tag",
            paperless_id=97012,
            name="Suggested payroll tag",
            tags=payroll_tag,
        )
        linked, _version, _content = self._archived_pdf(
            b"%PDF-1.7 already linked",
            paperless_id=97013,
            name="Linked payroll document",
            document_type=payroll_type,
        )
        unrelated, _version, _content = self._archived_pdf(
            b"%PDF-1.7 unrelated",
            paperless_id=97014,
            name="Unrelated archive PDF",
        )
        declaration, _version, _content = self._archived_pdf(
            b"%PDF-1.7 payroll declaration",
            paperless_id=97015,
            name="Payroll declaration",
            tags=declaration_tag,
        )
        self.env["usl.document.link"].sudo().with_context(
            usl_documents_defer_access_sync=True,
        ).create_for_record(
            linked,
            self.collector._name,
            self.collector.id,
        )

        wizard_model = self.env["usl.tese.document.link.wizard"]
        base_domain = safe_eval(
            wizard_model._fields["document_id"].domain,
            {"company_id": self.company.id},
        )
        documents = (
            self.env["usl.document"]
            .with_user(self.workflow_user)
            .with_context(
                allowed_company_ids=self.company.ids,
                usl_tese_payroll_default_suggestions=True,
            )
        )

        suggested_ids = {
            record_id
            for record_id, _display_name in documents.name_search(
                "",
                domain=base_domain,
                limit=100,
            )
        }

        self.assertEqual(suggested_ids, {by_type.id, by_tag.id})
        self.assertNotIn(linked.id, suggested_ids)
        self.assertNotIn(unrelated.id, suggested_ids)
        self.assertNotIn(declaration.id, suggested_ids)
        manual_ids = {
            record_id
            for record_id, _display_name in documents.name_search(
                "Unrelated archive",
                domain=base_domain,
                limit=100,
            )
        }
        self.assertIn(unrelated.id, manual_ids)
        self.assertIn(
            "usl_tese_payroll_default_suggestions",
            self.env.ref(
                "usl_tese_payroll.view_tese_document_link_wizard_form",
            ).arch_db,
        )

    def test_payroll_metadata_uses_paperless_automatic_learning(self):
        payroll_type = self._cached_metadata(
            "usl.paperless.document.type",
            97101,
            "Payroll record",
            document_count=2,
        )
        payroll_tag = self._cached_metadata(
            "usl.paperless.tag",
            97102,
            "Payroll",
            document_count=2,
        )
        client = MagicMock()
        model_by_kind = {
            "tags": "usl.paperless.tag",
            "correspondents": "usl.paperless.correspondent",
            "document_types": "usl.paperless.document.type",
        }

        def automatic_payload(kind, paperless_id, _values):
            record = self.env[model_by_kind[kind]].sudo().search(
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

        self.env["usl.document"]._configure_archive_automation(client)

        self.assertEqual(payroll_type.matching_algorithm, "6")
        self.assertEqual(payroll_tag.matching_algorithm, "6")
        calls = [call.args[:2] for call in client.update_metadata.call_args_list]
        self.assertIn(("document_types", payroll_type.paperless_id), calls)
        self.assertIn(("tags", payroll_tag.paperless_id), calls)

    def test_archived_pdf_chooser_reuses_verified_original_without_reingestion(self):
        payslip = self._new_payslip()
        document, version, content = self._archived_pdf()
        wizard = (
            self.env["usl.tese.document.link.wizard"]
            .with_user(self.workflow_user)
            .with_context(allowed_company_ids=self.company.ids)
            .create({
                "payslip_id": payslip.id,
                "document_id": document.id,
            })
        )
        archive_context = self._archive_context_for_payslip(payslip)

        with (
            patch.object(
                PaperlessClient,
                "download",
                autospec=True,
                return_value=(content, {"Content-Type": "application/pdf"}),
            ) as download,
            patch.object(
                type(self.env["usl.document"]),
                "_prepare_archive_context",
                autospec=True,
                return_value=archive_context,
            ),
            patch.object(
                type(self.env["usl.document"]),
                "_recompute_linked_record_access",
                autospec=True,
                return_value=True,
            ),
            patch.object(
                type(self.env["usl.document"]),
                "reconcile_linked_classification",
                autospec=True,
                return_value={"considered": 0},
            ),
        ):
            action = wizard.action_link_document()
            reconciliation = payslip.sudo()._reconcile_archived_payslip_document()

        payslip.invalidate_recordset()
        attachment = payslip.attachment_id
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(bytes(attachment.raw), content)
        self.assertEqual(attachment.company_id, payslip.company_id)
        self.assertEqual(attachment.res_model, payslip._name)
        self.assertEqual(attachment.res_id, payslip.id)
        self.assertEqual(reconciliation, {"reconciled": 1, "queued": 0, "skipped": 0})
        self.assertEqual(
            self.env["usl.document.operation"].sudo().search_count(
                [("source_attachment_id", "=", attachment.id)],
            ),
            0,
        )
        self.assertEqual(
            document.link_ids.filtered(
                lambda link: (
                    link.active
                    and link.res_model == payslip._name
                    and link.res_id == payslip.id
                ),
            ).document_id,
            document,
        )
        self.assertEqual(document.paperless_id, 96001)
        download.assert_called_once_with(
            ANY,
            document.paperless_id,
            version_id=version.paperless_version_id,
            original=True,
        )


    def _linked_archived_payslip(self):
        payslip = self._new_payslip()
        document, version, content = self._archived_pdf()
        wizard = (
            self.env["usl.tese.document.link.wizard"]
            .with_user(self.workflow_user)
            .with_context(allowed_company_ids=self.company.ids)
            .create({
                "payslip_id": payslip.id,
                "document_id": document.id,
            })
        )
        archive_context = self._archive_context_for_payslip(payslip)
        patches = (
            patch.object(
                PaperlessClient,
                "download",
                autospec=True,
                return_value=(content, {"Content-Type": "application/pdf"}),
            ),
            patch.object(
                type(self.env["usl.document"]),
                "_prepare_archive_context",
                autospec=True,
                return_value=archive_context,
            ),
            patch.object(
                type(self.env["usl.document"]),
                "_recompute_linked_record_access",
                autospec=True,
                return_value=True,
            ),
            patch.object(
                type(self.env["usl.document"]),
                "reconcile_linked_classification",
                autospec=True,
                return_value={"considered": 0},
            ),
        )
        return payslip, document, wizard, patches

    def test_reconcile_links_a_document_whose_access_push_failed(self):
        """A live document whose last Paperless access push failed still links.

        Ten production payroll records sat in this state for a day; the old
        guard refused them and the scheduled job failed on every run.
        """
        payslip, document, wizard, patches = self._linked_archived_payslip()
        with patches[0], patches[1], patches[2], patches[3]:
            wizard.action_link_document()
            document.sudo().with_context(usl_documents_cache_write=True).write({
                "availability_state": "permission_error",
                "permission_sync_state": "failed",
            })
            reconciliation = payslip.sudo()._reconcile_archived_payslip_document()

        self.assertEqual(reconciliation, {"reconciled": 1, "queued": 0, "skipped": 0})
        self.assertTrue(
            document.link_ids.filtered(
                lambda link: (
                    link.active
                    and link.res_model == payslip._name
                    and link.res_id == payslip.id
                ),
            ),
        )

    def test_reconcile_leaves_a_held_upload_to_a_person(self):
        """A held upload is not archived, so the job links nothing for it."""
        payslip, document, _wizard, patches = self._linked_archived_payslip()
        self._attach_pdf(payslip)
        operation = self.env["usl.document.operation"].sudo().search(
            [("source_attachment_id", "=", payslip.attachment_id.id)],
        )
        operation.write({"state": "duplicate", "target_document_id": document.id})
        with patches[0], patches[1], patches[2], patches[3]:
            payslip.sudo()._reconcile_archived_payslip_document()
        self.assertEqual(operation.state, "duplicate")
        self.assertFalse(
            document.sudo().link_ids.filtered(
                lambda link: link.res_model == payslip._name
                and link.res_id == payslip.id,
            ),
        )

    def test_reconcile_skips_a_failing_payslip_and_keeps_the_pass_clean(self):
        """One record that cannot be classified is skipped, never raised.

        The scheduled job's failure count feeds the release smoke, so a single
        stuck payroll PDF must not be able to fail a production release.
        """
        payslip, document, wizard, patches = self._linked_archived_payslip()
        with patches[0], patches[1], patches[2], patches[3]:
            wizard.action_link_document()
            with patch.object(
                type(self.env["usl.document"]),
                "_apply_archive_context",
                autospec=True,
                side_effect=UserError("archive refused"),
            ):
                reconciliation = payslip.sudo()._reconcile_archived_payslip_document()

        self.assertEqual(reconciliation, {"reconciled": 0, "queued": 0, "skipped": 1})
        self.assertTrue(payslip.exists())
    def test_archived_pdf_chooser_rejects_checksum_mismatch_without_side_effects(self):
        payslip = self._new_payslip()
        document, _version, _content = self._archived_pdf()
        wizard = (
            self.env["usl.tese.document.link.wizard"]
            .with_user(self.workflow_user)
            .with_context(allowed_company_ids=self.company.ids)
            .create({
                "payslip_id": payslip.id,
                "document_id": document.id,
            })
        )

        with (
            patch.object(
                PaperlessClient,
                "download",
                autospec=True,
                return_value=(
                    b"%PDF-1.7 different bytes",
                    {"Content-Type": "application/pdf"},
                ),
            ),
            self.assertRaises(ValidationError),
            self.cr.savepoint(),
        ):
            wizard.action_link_document()

        payslip.invalidate_recordset()
        self.assertFalse(payslip.attachment_id)
        self.assertFalse(document.link_ids.filtered(
            lambda link: link.res_model == payslip._name and link.res_id == payslip.id,
        ))

    def _posted_payslip(self):
        payslip = self._new_payslip()
        payslip.action_prepare()
        payslip.action_create_draft_entry()
        self._attach_pdf(payslip)
        payslip.action_post()
        return payslip

    def test_payroll_evidence_uses_hr_context_and_links_accounting_entry(self):
        payslip = self._posted_payslip()
        context = payslip._document_archive_context(payslip.attachment_id)

        self.assertEqual(context["document_type"], "Payroll record")
        self.assertTrue(context["replace_document_type"])
        self.assertEqual(context["tags"], ["HR", "Payroll"])
        self.assertEqual(context["confidentiality"], "hr")
        self.assertTrue(context["accounting_evidence"])
        self.assertEqual(context["archive_mode"], "mandatory")
        self.assertEqual(context["document_role"], "evidence")
        self.assertEqual(context["policy_reason"], "tese_payroll_evidence")
        self.assertIn(
            {
                "model": "hr.employee",
                "id": payslip.employee_id.id,
                "document_role": "library",
            },
            payslip._document_related_records(payslip.attachment_id),
        )
        self.assertIn(
            {"model": "account.move", "id": payslip.move_id.id},
            payslip._document_related_records(payslip.attachment_id),
        )

    def test_document_reconciliation_cron_is_a_twice_daily_safety_net(self):
        cron = self.env.ref(
            "usl_tese_payroll.ir_cron_tese_reconcile_documents",
        )

        self.assertEqual(cron.interval_number, 12)
        self.assertEqual(cron.interval_type, "hours")

    def test_prepare_snapshots_profile_and_handles_leap_year(self):
        payslip = self._new_payslip(
            month=2,
            year=2028,
            reference="TESE-2028-02",
        )
        payslip.action_prepare()

        self.assertEqual(payslip.state, "prepared")
        self.assertEqual(payslip.period_start, date(2028, 2, 1))
        self.assertEqual(payslip.period_end, date(2028, 2, 29))
        self.assertEqual(payslip.payment_date, date(2028, 3, 1))
        self.assertEqual(payslip.tese_payment_date, date(2028, 4, 15))
        self.assertEqual(payslip.hr_version_id, self.employee.version_id)
        self.assertEqual(len(payslip.component_line_ids), 11)
        self.assertEqual(payslip.total_debit, 3850.0)
        self.assertEqual(payslip.total_credit, 3850.0)
        self.assertEqual(payslip.tese_detailed_total, 1550.0)
        self.assertEqual(payslip.profile_snapshot_label, self.profile.display_name)
        self.assertIn("421000", payslip.profile_snapshot_text)

    def test_profile_overlap_and_formula_errors_block(self):
        with self.assertRaisesRegex(ValidationError, "overlapping"), self.cr.savepoint():
            self.env["usl.tese.profile"].with_user(self.config_user).create({
                "name": "Overlapping profile",
                "company_id": self.company.id,
                "employee_id": self.employee.id,
                "valid_from": date(2026, 6, 1),
            })

        self.profile.sudo().component_line_ids.filtered(
            lambda line: line.code == "421000",
        ).amount = 2299.0
        payslip = self._new_payslip()
        with self.assertRaisesRegex(
            ValidationError,
            "not balanced",
        ), self.cr.savepoint():
            payslip.action_prepare()

    def test_pdf_is_required_and_posted_history_is_immutable(self):
        payslip = self._new_payslip()
        payslip.action_prepare()
        payslip.action_create_draft_entry()
        self.assertEqual(payslip.state, "to_post")
        with self.assertRaisesRegex(UserError, "PDF"):
            payslip.action_post()

        attachment = self._attach_pdf(payslip)
        payslip.action_post()
        self.assertEqual(payslip.state, "to_reconcile")
        self.assertEqual(payslip.move_id.state, "posted")
        self.assertEqual(payslip.move_id.tese_payslip_id, payslip)
        self.assertEqual(payslip.move_id.tese_attachment_id, attachment)
        salary_line = payslip.move_id.line_ids.filtered(
            lambda line: line.account_id.code == "421000",
        )
        cost_lines = payslip.move_id.line_ids.filtered(
            lambda line: line.account_id.code.startswith(("6",)),
        )
        self.assertEqual(salary_line.partner_id, self.employee.work_contact_id)
        self.assertTrue(all(
            line.partner_id == self.employee.work_contact_id
            for line in cost_lines
        ))

        with self.assertRaisesRegex(UserError, "cannot be changed"):
            payslip.with_context(_tese_internal_write=True).gross_salary = 1.0
        with self.assertRaisesRegex(UserError, "immutable"):
            payslip.move_id.button_draft()
        with self.assertRaisesRegex(UserError, "cannot be deleted"):
            payslip.move_id.unlink()

    def test_unique_exact_salary_and_tese_matches_create_safe_bridges(self):
        payslip = self._posted_payslip()
        salary_candidate = self._bank_line(
            2300.0,
            payslip.payment_date,
            self.employee.work_contact_id,
            "VIR ALICE PAYROLL",
        )
        tese_candidate = self._bank_line(
            1550.0,
            payslip.tese_payment_date,
            self.collector,
            "PRELEVEMENT URSSAF TESE",
        )

        payslip.action_refresh_candidates()
        self.assertEqual(payslip.salary_payment_best_line_id, salary_candidate)
        self.assertEqual(payslip.tese_payment_best_line_id, tese_candidate)
        self.assertIn("unique exact safe", payslip.salary_payment_match_message)

        payslip.action_reconcile_salary()
        self.assertTrue(payslip.salary_payment_reconciled)
        self.assertTrue(payslip.salary_settlement_move_id)
        self.assertEqual(
            payslip.salary_settlement_move_id.tese_move_role,
            "salary_settlement",
        )
        self.assertEqual(payslip.state, "to_reconcile")

        payslip.action_reconcile_tese()
        self.assertTrue(payslip.tese_payment_reconciled)
        self.assertTrue(payslip.tese_settlement_move_id)
        self.assertEqual(
            payslip.tese_settlement_move_id.tese_move_role,
            "tese_settlement",
        )
        self.assertEqual(payslip.state, "paid")
        self.assertTrue(payslip.payment_check_ok)
        self.assertTrue(all(
            line.reconciled
            for line in payslip._debt_lines("salary")
            | payslip._debt_lines("tese")
        ))

    def test_salary_match_reconciles_the_displayed_transfer(self):
        payslip = self._posted_payslip()
        unrelated = self._bank_line(
            payslip.net_paid,
            payslip.payment_date,
            self.env["res.partner"],
            "VIR UNRELATED",
        )
        salary = self._bank_line(
            payslip.net_paid,
            payslip.payment_date + relativedelta(days=40),
            self.env["res.partner"],
            "VIR ALICE PAYROLL",
        )
        self.assertEqual(payslip.salary_payment_candidate_count, 2)
        self.assertTrue(payslip.salary_payment_ready)
        shown = payslip.salary_payment_best_line_id
        shown_date = payslip.salary_payment_candidate_date
        shown_label = payslip.salary_payment_candidate_label

        payslip.action_reconcile_salary()

        self.assertTrue(salary.reconciled)
        self.assertFalse(unrelated.reconciled)
        self.assertEqual(shown, salary)
        self.assertEqual(shown_date, salary.date)
        self.assertIn("VIR ALICE PAYROLL", shown_label)

    def test_duplicate_exact_requires_bank_matching(self):
        payslip = self._posted_payslip()
        self._bank_line(
            2300.0,
            payslip.payment_date,
            self.employee.work_contact_id,
            "VIR ALICE PAYROLL A",
        )
        self._bank_line(
            2300.0,
            payslip.payment_date,
            self.employee.work_contact_id,
            "VIR ALICE PAYROLL B",
        )
        payslip.action_refresh_candidates()
        self.assertEqual(payslip.salary_payment_candidate_count, 2)
        self.assertIn(
            "plausible candidates",
            payslip.salary_payment_match_message,
        )
        with self.assertRaisesRegex(UserError, "unique safe"):
            payslip.action_reconcile_salary()

    def test_guided_period_uses_oldest_missing_completed_month(self):
        for month in range(1, 6):
            self._new_payslip(
                month=month,
                reference=f"GUIDED-2026-{month:02d}",
            )
        suggested = self.env["usl.tese.payslip"]._suggest_pay_period(
            self.employee,
            self.company,
            today=date(2026, 7, 1),
        )
        self.assertEqual(suggested, date(2026, 6, 1))

        june = self._new_payslip(month=6, reference="GUIDED-2026-06")
        self.assertEqual(june.pay_period, date(2026, 6, 1))
        self.env.flush_all()
        suggested = self.env["usl.tese.payslip"]._suggest_pay_period(
            self.employee,
            self.company,
            today=date(2026, 7, 1),
        )
        self.assertEqual(suggested, date(2026, 7, 1))
        self._new_payslip(month=7, reference="GUIDED-2026-07")
        with self.assertRaisesRegex(UserError, "already exists"):
            self.env["usl.tese.payslip"]._suggest_pay_period(
                self.employee,
                self.company,
                today=date(2026, 7, 1),
            )

    def test_period_is_normalized_and_dates_default_without_overriding_manual(self):
        payslip = self.env["usl.tese.payslip"].with_user(
            self.workflow_user,
        ).create({
            "company_id": self.company.id,
            "employee_id": self.employee.id,
            "profile_id": self.profile.id,
            "pay_period": date(2028, 2, 20),
            "payment_date": date(2028, 3, 3),
            "tese_payment_date": date(2028, 4, 18),
            "tese_reference": "TESE-MANUAL-DATES",
        })
        self.assertEqual(payslip.pay_period, date(2028, 2, 1))
        self.assertEqual(payslip.period_end, date(2028, 2, 29))
        self.assertEqual(payslip.payment_date, date(2028, 3, 3))
        self.assertEqual(payslip.tese_payment_date, date(2028, 4, 18))

    def test_new_draft_prefills_recurring_provider_figures(self):
        defaults = self.env["usl.tese.payslip"].with_user(
            self.workflow_user,
        ).with_context(
            default_employee_id=self.employee.id,
        ).default_get([
            "company_id",
            "employee_id",
            "profile_id",
            "pay_period",
            "gross_salary",
            "net_paid",
            "tese_detailed_total",
            "tese_bank_amount",
            "tese_payment_date",
        ])
        self.assertEqual(defaults["profile_id"], self.profile.id)
        self.assertEqual(defaults["gross_salary"], 3000.0)
        self.assertEqual(defaults["net_paid"], 2300.0)
        self.assertEqual(defaults["tese_detailed_total"], 1550.0)
        self.assertEqual(defaults["tese_bank_amount"], 1550.0)
        self.assertEqual(
            defaults["tese_payment_date"],
            defaults["pay_period"] + relativedelta(months=2, day=15),
        )

    def test_tese_hr_difference_is_visible_while_configuring(self):
        self.profile.with_user(self.config_user).write({
            "default_hours": 160.0,
        })
        self.assertIn(
            "Monthly hours — TESE: 160.00 · HR: 151.67.",
            self.profile.hr_mismatch_warning,
        )
        self.assertIn(
            "Next: align TESE with HR",
            self.profile.hr_mismatch_warning,
        )
        self.assertTrue(self.profile.has_hr_mismatch)
        self.assertEqual(self.profile.display_review_status, "warning")

        payslip = self.env["usl.tese.payslip"].with_user(
            self.workflow_user,
        ).create({
            "company_id": self.company.id,
            "employee_id": self.employee.id,
            "profile_id": self.profile.id,
            "pay_period": date(2026, 6, 1),
            "tese_reference": "TESE-HR-VISIBLE-DIFFERENCE",
        })
        self.assertEqual(
            payslip.profile_mismatch_warning,
            self.profile.hr_mismatch_warning,
        )

        with Form(
            self.env["usl.tese.settings.revision.wizard"].with_user(
                self.config_user,
            ).with_context(default_payslip_id=payslip.id),
        ) as wizard_form:
            wizard = wizard_form.save()
        self.assertIn(
            "Monthly hours — TESE: 160.00 · HR: 151.67.",
            wizard.comparison_warning,
        )
        wizard.default_hours = 35.0 * 52.0 / 12.0
        self.assertFalse(wizard.comparison_warning)

    def test_urssaf_rounding_settles_payroll_and_carries_431_credit(self):
        payslip = self._posted_payslip()
        self._bank_line(
            2300.0,
            payslip.payment_date,
            self.employee.work_contact_id,
            "VIR ALICE PAYROLL",
        )
        self._bank_line(
            1550.55,
            payslip.tese_payment_date,
            self.collector,
            "PRELEVEMENT URSSAF TESE",
        )
        payslip.action_refresh_candidates()
        payslip.action_reconcile_salary()
        payslip.action_reconcile_tese()

        self.assertEqual(payslip.tese_bank_amount, 1550.55)
        self.assertEqual(payslip.tese_bank_difference, 0.55)
        self.assertEqual(payslip.state, "paid")
        self.assertEqual(payslip.payment_status, "paid")
        self.assertTrue(payslip.payment_check_ok)
        self.assertTrue(payslip.tese_payment_reconciled)
        self.assertEqual(payslip.tese_open_amount, 0.0)
        self.assertEqual(payslip.rounding_open_amount, 0.55)
        self.assertIn("credit", payslip.payment_check_message)
        self.assertIn("No payroll action", payslip.payment_check_message)
        self.assertEqual(
            payslip.rounding_carryover_message,
            payslip.payment_check_message,
        )
        rounding_lines = payslip.tese_settlement_move_id.line_ids.filtered(
            lambda line: (
                line.account_id.code == "431000"
                and not payslip.currency_id.is_zero(line.amount_residual)
            ),
        )
        self.assertEqual(len(rounding_lines), 1)
        self.assertEqual(abs(rounding_lines.amount_residual), 0.55)
        issues = self.env["usl.tese.diagnostic.issue"]._collect_company_issues(
            self.company,
        )
        self.assertNotIn(f"payslip:{payslip.id}:residual", issues)

    def test_urssaf_rounding_settles_payroll_and_carries_431_due(self):
        payslip = self._posted_payslip()
        self._bank_line(
            2300.0,
            payslip.payment_date,
            self.employee.work_contact_id,
            "VIR ALICE PAYROLL",
        )
        self._bank_line(
            1549.45,
            payslip.tese_payment_date,
            self.collector,
            "PRELEVEMENT URSSAF TESE",
        )
        payslip.action_refresh_candidates()
        payslip.action_reconcile_salary()
        payslip.action_reconcile_tese()

        self.assertEqual(payslip.tese_bank_difference, -0.55)
        self.assertEqual(payslip.state, "paid")
        self.assertEqual(payslip.payment_status, "paid")
        self.assertTrue(payslip.payment_check_ok)
        self.assertEqual(payslip.tese_open_amount, 0.0)
        self.assertEqual(payslip.rounding_open_amount, 0.55)
        self.assertIn("due", payslip.payment_check_message)
        rounding_lines = payslip._tracked_liability_lines("tese").filtered(
            lambda line: line.account_id.code == "431000",
        )
        self.assertEqual(len(rounding_lines), 1)
        self.assertEqual(abs(rounding_lines.amount_residual), 0.55)

    def _settle_natively(self, payslip, kind, user=None):
        """Pay a liability the way Bank Matching does, with no payroll button."""
        debt_lines = payslip._debt_lines(kind)
        bank = self.bank_journal.default_account_id
        amount = sum(debt_lines.mapped("amount_residual"))
        move = self.env["account.move"].create({
            "move_type": "entry",
            "journal_id": self.bank_journal.id,
            "date": payslip.payment_date,
            "line_ids": [
                Command.create({
                    "account_id": line.account_id.id,
                    "partner_id": line.partner_id.id,
                    "debit": abs(line.amount_residual),
                    "credit": 0.0,
                })
                for line in debt_lines
            ] + [
                Command.create({
                    "account_id": bank.id,
                    "debit": 0.0,
                    "credit": abs(amount),
                }),
            ],
        })
        move.action_post()
        for line in debt_lines:
            counterpart = move.line_ids.filtered(
                lambda item, line=line: (
                    item.account_id == line.account_id and item.debit > 0
                ),
            )
            (line + counterpart).with_user(user or self.env.user).reconcile()
        return move

    def _assert_state_matches_fields(self, payslip):
        """The state, the check and the message must describe the same figures."""
        shown = {
            "salary": "%.2f" % payslip.salary_open_amount,
            "urssaf": "%.2f" % payslip.tese_open_amount,
        }
        if payslip.state == "paid":
            self.assertTrue(payslip.payment_check_ok)
            self.assertEqual(payslip.salary_open_amount, 0.0)
            self.assertEqual(payslip.tese_open_amount, 0.0)
            self.assertNotIn("remains open", payslip.payment_check_message)
        else:
            self.assertFalse(payslip.payment_check_ok)
            self.assertIn(
                "salary still open %(salary)s; URSSAF still open %(urssaf)s"
                % shown,
                payslip.payment_check_message,
            )

    def test_native_bank_matching_moves_the_state_with_the_residuals(self):
        payslip = self._posted_payslip()
        payslip.action_finalize(notify=False)
        self.assertEqual(payslip.state, "to_reconcile")

        self._settle_natively(payslip, "salary")
        self.assertEqual(payslip.salary_open_amount, 0.0)
        self.assertEqual(payslip.state, "to_reconcile")
        self.assertTrue(payslip.salary_payment_reconciled)
        self._assert_state_matches_fields(payslip)
        self.assertIn("URSSAF still open 1550.00", payslip.payment_check_message)

        self._settle_natively(payslip, "tese")
        self.assertEqual(payslip.payment_status, "paid")
        self.assertEqual(payslip.state, "paid")
        self.assertTrue(payslip.payment_check_ok)
        self.assertTrue(payslip.tese_payment_reconciled)
        self._assert_state_matches_fields(payslip)

        tese_lines = payslip._debt_lines("tese")
        tese_lines.remove_move_reconcile()
        self.assertEqual(payslip.payment_status, "tese_open")
        self.assertEqual(payslip.state, "to_reconcile")
        self._assert_state_matches_fields(payslip)

    def test_accountant_without_hr_role_can_reconcile_and_unreconcile(self):
        """Bank Matching is an accounting right: the HR-only payslip rule
        must not stop it, and must not be loosened to let it through."""
        accountant = self.accountant_no_hr_user
        payslip = self._posted_payslip()
        payslip.action_finalize(notify=False)
        with self.assertRaises(AccessError):
            payslip.with_user(accountant).read(["state"])

        self._settle_natively(payslip, "salary", user=accountant)
        self.assertEqual(payslip.salary_open_amount, 0.0)
        self.assertTrue(payslip.salary_payment_reconciled)
        self._settle_natively(payslip, "tese", user=accountant)
        self.assertEqual(payslip.state, "paid")
        self._assert_state_matches_fields(payslip)

        payslip._debt_lines("tese").with_user(accountant).remove_move_reconcile()
        self.assertEqual(payslip.payment_status, "tese_open")
        self.assertEqual(payslip.state, "to_reconcile")
        self._assert_state_matches_fields(payslip)
        with self.assertRaises(AccessError):
            payslip.with_user(accountant).read(["state"])

    def test_open_message_does_not_count_a_carryover_as_urssaf_open(self):
        payslip = self._posted_payslip()
        self._bank_line(
            1550.55,
            payslip.tese_payment_date,
            self.collector,
            "PRELEVEMENT URSSAF TESE",
        )
        payslip.action_refresh_candidates()
        payslip.action_reconcile_tese()

        self.assertEqual(payslip.state, "to_reconcile")
        self.assertEqual(payslip.tese_open_amount, 0.0)
        self.assertEqual(payslip.rounding_open_amount, 0.55)
        self.assertEqual(payslip.salary_open_amount, 2300.0)
        self._assert_state_matches_fields(payslip)
        self.assertIn("carry-over", payslip.payment_check_message)

    def test_urssaf_rounding_above_five_euros_is_not_automatic(self):
        payslip = self._posted_payslip()
        self._bank_line(
            1555.01,
            payslip.tese_payment_date,
            self.collector,
            "PRELEVEMENT URSSAF TESE",
        )
        payslip.action_refresh_candidates()
        self.assertFalse(payslip.tese_payment_best_line_id)
        with self.assertRaisesRegex(UserError, "unique safe"):
            payslip.action_reconcile_tese()

    def test_external_reconciliation_updates_payment_badge_from_residuals(self):
        payslip = self._posted_payslip()
        self.assertEqual(payslip.payment_status, "open_both")
        salary_debt = payslip._debt_lines("salary")
        external_move = self.env["account.move"].create({
            "move_type": "entry",
            "company_id": self.company.id,
            "journal_id": self.payroll_journal.id,
            "date": payslip.payment_date,
            "ref": "External Bank Matching salary settlement",
            "line_ids": [
                Command.create({
                    "name": "Salary paid through Bank Matching",
                    "account_id": salary_debt.account_id.id,
                    "partner_id": self.employee.work_contact_id.id,
                    "debit": 2300.0,
                }),
                Command.create({
                    "name": "Bank counterpart",
                    "account_id": self.bank_journal.suspense_account_id.id,
                    "credit": 2300.0,
                }),
            ],
        })
        external_move.action_post()
        external_salary = external_move.line_ids.filtered(
            lambda line: line.account_id == salary_debt.account_id,
        )
        (salary_debt + external_salary).reconcile()

        self.assertEqual(payslip.salary_open_amount, 0.0)
        self.assertEqual(payslip.payment_status, "tese_open")

    def test_combined_revision_creates_contract_and_profile_versions(self):
        payslip = self._new_payslip()
        Wizard = self.env["usl.tese.settings.revision.wizard"].with_user(
            self.config_user,
        ).with_context(
            default_payslip_id=payslip.id,
            default_profile_id=self.profile.id,
            default_employee_id=self.employee.id,
            default_effective_period=payslip.pay_period,
        )
        with Form(Wizard) as wizard_form:
            wizard_form.update_contract = True
            wizard_form.wage = 3100.0
            wizard = wizard_form.save()
        result = wizard.action_apply()

        self.assertEqual(payslip.state, "prepared")
        self.assertNotEqual(payslip.profile_id, self.profile)
        self.assertFalse(self.profile.active)
        self.assertEqual(self.profile.valid_to, date(2026, 6, 30))
        self.assertEqual(payslip.profile_id.valid_from, date(2026, 7, 1))
        self.assertEqual(payslip.hr_version_id.date_version, date(2026, 7, 1))
        self.assertEqual(payslip.hr_version_id.wage, 3100.0)
        self.assertEqual(
            payslip.profile_id.hr_version_id,
            payslip.hr_version_id,
        )
        self.assertEqual(len(payslip.profile_id.component_line_ids), 11)
        self.assertEqual(result["tag"], "display_notification")
        self.assertIn("archived, not deleted", result["params"]["message"])
        self.assertEqual(
            result["params"]["next"]["res_id"],
            payslip.id,
        )

    def test_combined_revision_creates_first_contract_when_missing(self):
        employee = self.env["hr.employee"].sudo().create({
            "name": "Bob First Contract",
            "company_id": self.company.id,
            "work_email": "bob.first.contract@example.test",
        })
        self.assertFalse(employee._is_in_contract(date(2026, 7, 1)))
        profile = self.profile.with_user(self.config_user).copy(default={
            "name": "Bob TESE 2026",
            "employee_id": employee.id,
            "hr_version_id": False,
            "last_used_date": False,
        })
        payslip = self.env["usl.tese.payslip"].with_user(
            self.workflow_user,
        ).create({
            "company_id": self.company.id,
            "employee_id": employee.id,
            "profile_id": profile.id,
            "pay_period": date(2026, 7, 1),
            "tese_reference": "TESE-FIRST-CONTRACT",
        })
        Wizard = self.env["usl.tese.settings.revision.wizard"].with_user(
            self.config_user,
        ).with_context(
            default_payslip_id=payslip.id,
            default_profile_id=profile.id,
            default_employee_id=employee.id,
            default_effective_period=payslip.pay_period,
        )
        with Form(Wizard) as wizard_form:
            wizard_form.update_contract = True
            wizard_form.wage = 2800.0
            wizard = wizard_form.save()
        wizard.action_apply()

        self.assertTrue(employee._is_in_contract(date(2026, 7, 1)))
        self.assertEqual(
            payslip.hr_version_id.contract_date_start,
            date(2026, 7, 1),
        )
        self.assertEqual(payslip.hr_version_id.wage, 2800.0)
        self.assertEqual(payslip.profile_id.hr_version_id, payslip.hr_version_id)

    def test_same_month_profile_revision_closes_archived_profile(self):
        payslip = self._new_payslip(month=1, reference="SAME-MONTH-REVISION")
        wizard = self.env[
            "usl.tese.settings.revision.wizard"
        ].with_user(self.config_user).with_context(
            default_payslip_id=payslip.id,
            default_profile_id=self.profile.id,
            default_employee_id=self.employee.id,
            default_effective_period=payslip.pay_period,
        ).create({})

        wizard.action_apply()

        self.assertFalse(self.profile.active)
        self.assertEqual(self.profile.valid_from, date(2026, 1, 1))
        self.assertEqual(self.profile.valid_to, date(2026, 1, 1))

    def test_bank_matching_opens_without_refreshed_candidates(self):
        payslip = self._posted_payslip()

        action = payslip.action_open_bank_matching()

        self.assertEqual(action["res_model"], "account.bank.statement.line")
        self.assertEqual(
            action["domain"],
            [("company_id", "=", self.company.id)],
        )
        self.assertTrue(action["context"]["search_default_not_reconciled"])

    def test_combined_revision_refreshes_existing_draft_entry(self):
        payslip = self._new_payslip()
        payslip.action_prepare()
        payslip.action_create_draft_entry()
        draft_move = payslip.move_id
        Wizard = self.env["usl.tese.settings.revision.wizard"].with_user(
            self.config_user,
        ).with_context(
            default_payslip_id=payslip.id,
            default_profile_id=self.profile.id,
            default_employee_id=self.employee.id,
            default_effective_period=payslip.pay_period,
        )
        with Form(Wizard) as wizard_form:
            wizard_form.update_contract = True
            wizard_form.wage = 3200.0
            wizard = wizard_form.save()
        wizard.action_apply()

        self.assertEqual(payslip.state, "to_post")
        self.assertEqual(payslip.move_id, draft_move)
        self.assertEqual(draft_move.state, "draft")

    def test_used_profile_requires_a_dated_revision(self):
        self._new_payslip()
        with self.assertRaisesRegex(UserError, "next dated version"):
            self.profile.with_user(self.config_user).gross_salary = 3100.0
        with self.assertRaisesRegex(UserError, "next dated settings version"):
            self.profile.component_line_ids[:1].with_user(
                self.config_user,
            ).amount = 1.0

    def test_security_requires_combined_roles(self):
        Payslip = self.env["usl.tese.payslip"]
        with self.assertRaises(AccessError):
            Payslip.with_user(self.hr_only_user).search([])
        with self.assertRaises(AccessError):
            Payslip.with_user(self.accounting_only_user).search([])
        self.assertEqual(
            Payslip.with_user(self.readonly_user).search([]),
            self.env["usl.tese.payslip"],
        )
        with self.assertRaises(AccessError):
            self._new_payslip(
                reference="TESE-READONLY",
                user=self.readonly_user,
            )
        with self.assertRaisesRegex(AccessError, "Accounting Administrator"):
            self.profile.with_user(self.workflow_user).name = "Forbidden"

        created = self._new_payslip(reference="TESE-COMBINED")
        created.with_user(self.readonly_user).check_access("read")
        with self.assertRaises(AccessError):
            created.with_user(self.hr_only_user).check_access("read")

        other_company = self.env["res.company"].sudo().create({
            "name": "Other TESE company",
            "currency_id": self.company.currency_id.id,
        })
        other_issue = self.env["usl.tese.diagnostic.issue"].sudo().create({
            "name": "Other company issue",
            "stable_key": "test:other-company",
            "severity": "warning",
            "category": "configuration",
            "message": "This issue belongs to another company.",
            "first_seen_at": fields.Datetime.now(),
            "last_seen_at": fields.Datetime.now(),
            "company_id": other_company.id,
        })
        self.assertFalse(
            self.env["usl.tese.diagnostic.issue"].with_user(
                self.config_user,
            ).search([("id", "=", other_issue.id)]),
        )
        with self.assertRaises(ValidationError):
            Payslip.sudo().create({
                "company_id": other_company.id,
                "employee_id": self.employee.id,
                "profile_id": self.profile.id,
                "pay_period": date(2026, 9, 1),
                "tese_reference": "TESE-CROSS-COMPANY",
            })

    def test_navigation_opens_all_payroll_and_dedicated_configuration(self):
        payroll_action = self.env.ref(
            "usl_tese_payroll.action_tese_payslips",
        )
        self.assertNotIn(
            "search_default_needs_attention",
            safe_eval(payroll_action.context or "{}"),
        )
        payroll_form = self.env.ref(
            "usl_tese_payroll.view_tese_payslip_form",
        ).arch_db
        payroll_search = self.env.ref(
            "usl_tese_payroll.view_tese_payslip_search",
        ).arch_db
        self.assertNotIn("action_open_rounding_reconciliation", payroll_form)
        self.assertIn("rounding_carryover_message", payroll_form)
        self.assertIn("text-bg-success\">Matched", payroll_form)
        self.assertIn("URSSAF Carry-over", payroll_search)
        self.assertNotIn("'rounding_open'", payroll_search)
        self.assertIn(
            "usl.tese.payslip",
            self.env["usl.document.link"]._allowed_models(),
        )
        self.assertIn(
            "archived_document_count",
            self.env["usl.tese.payslip"]._fields,
        )
        self.assertEqual(
            payroll_form.count('name="action_open_documents_workspace"'),
            1,
        )

        configuration_menu = self.env.ref(
            "usl_tese_payroll.menu_tese_payroll_configuration",
        )
        self.assertFalse(configuration_menu.action)
        for menu_xmlid in (
            "menu_tese_payroll_settings",
            "menu_tese_payroll_diagnostics",
            "menu_tese_payroll_accounts",
        ):
            self.assertEqual(
                self.env.ref(f"usl_tese_payroll.{menu_xmlid}").parent_id,
                configuration_menu,
            )
        diagnostics_menu = self.env.ref(
            "usl_tese_payroll.menu_tese_payroll_diagnostics",
        )
        self.assertEqual(
            diagnostics_menu.action,
            self.env.ref("usl_tese_payroll.action_run_tese_diagnostics"),
        )
        self.assertFalse(
            self.env.ref(
                "usl_tese_payroll.menu_tese_payroll_run_diagnostics",
            ).active,
        )

        profiles_action = self.env.ref(
            "usl_tese_payroll.action_tese_profiles",
        )
        profiles_context = safe_eval(profiles_action.context or "{}")
        self.assertFalse(profiles_context["active_test"])
        self.assertEqual(profiles_context["search_default_active_profiles"], 1)
        profiles_domain = safe_eval(profiles_action.domain or "[]")
        archived_profile = self.profile.with_user(self.config_user).copy(default={
            "name": "Archived profile visible from history",
            "active": False,
            "review_status": "archived",
        })
        self.assertIn(
            archived_profile,
            self.env["usl.tese.profile"].with_user(
                self.config_user,
            ).search(profiles_domain),
        )

        accounts_menu = self.env.ref(
            "usl_tese_payroll.menu_tese_payroll_accounts",
        )
        self.assertIn(
            self.env.ref("account.group_account_manager"),
            accounts_menu.group_ids,
        )
        accounts_action = self.env.ref(
            "usl_tese_payroll.action_tese_payroll_accounts",
        )
        self.assertEqual(accounts_action.res_model, "account.account")
        self.assertEqual(accounts_action.view_mode, "list,form")
        self.assertEqual(
            accounts_action.view_id,
            self.env.ref("account.view_account_list"),
        )
        self.assertEqual(
            accounts_action.search_view_id,
            self.env.ref("account.view_account_search"),
        )
        payroll_accounts = self.env["account.account"].with_user(
            self.config_user,
        ).search(safe_eval(accounts_action.domain))
        self.assertEqual(
            set(payroll_accounts.mapped("code")),
            {component["code"] for component in TESE_COMPONENTS},
        )
        self.assertEqual(
            set(payroll_accounts.ids),
            {account.id for account in self.accounts_by_code.values()},
        )

        settings_action = self.env.ref(
            "usl_tese_payroll.action_open_tese_settings",
        ).with_user(self.config_user)
        result = settings_action.run()
        self.assertEqual(result["res_model"], "res.company")
        self.assertEqual(result["res_id"], self.company.id)
        self.assertEqual(
            result["views"][0][0],
            self.env.ref(
                "usl_tese_payroll.view_company_form_tese_configuration",
            ).id,
        )
        self.assertGreater(
            self.env.ref(
                "usl_tese_payroll.view_company_form_tese_configuration",
            ).priority,
            self.env.ref("base.view_company_form").priority,
            "The dedicated TESE form must not replace native Company settings",
        )
        with self.assertRaisesRegex(AccessError, "Accounting Administrator"):
            self.company.with_user(
                self.workflow_user,
            ).action_open_tese_configuration()

    def test_diagnostics_retain_resolved_history(self):
        payslip = self._new_payslip()
        payslip.action_prepare()
        payslip.action_create_draft_entry()
        Diagnostic = self.env["usl.tese.diagnostic.issue"].with_user(
            self.workflow_user,
        )
        action = self.env.ref(
            "usl_tese_payroll.action_run_tese_diagnostics",
        ).with_user(self.workflow_user)
        result = action.run()
        self.assertEqual(result["res_model"], "usl.tese.diagnostic.issue")
        self.assertFalse(result["context"]["active_test"])
        self.assertIn(("active", "=", False), result["domain"])
        issue = self.env["usl.tese.diagnostic.issue"].sudo().search([
            ("stable_key", "=", f"payslip:{payslip.id}:pdf"),
        ])
        self.assertTrue(issue.active)
        self.assertEqual(issue.severity, "blocking")

        self._attach_pdf(payslip)
        Diagnostic.action_run_diagnostics()
        self.assertFalse(issue.active)
        self.assertTrue(issue.resolved)
        self.assertTrue(issue.resolved_at)

    def _posted_payslip_for(self, month, year=2026):
        payslip = self._new_payslip(month=month, year=year)
        payslip.action_prepare()
        payslip.action_create_draft_entry()
        self._attach_pdf(payslip)
        payslip.action_post()
        return payslip

    def _urssaf_debit(self, payslip, amount, label, collection_date=None):
        return self._bank_line(
            amount,
            collection_date or payslip.tese_payment_date,
            self.collector,
            label,
        )

    def test_label_period_parser_reads_french_and_numeric_months(self):
        debit_date = date(2026, 10, 15)
        august = {date(2026, 8, 1)}
        cases = {
            "PRLV URSSAF AOUT26": august,
            "PRLV URSSAF AOUT 2026": august,
            "Prélèvement URSSAF août 2026": august,
            "PRLV URSSAF 08/2026": august,
            "PRLV URSSAF 08-26": august,
            "TESE-2026-08": august,
            "PRLV URSSAF SEPT26": {date(2026, 9, 1)},
            "PRLV URSSAF JUIL.26 AOUT26": {date(2026, 7, 1), date(2026, 8, 1)},
            # The bank glues the mandate number and the debit date to the month.
            "PRLV URSSAF 990000000000    AOUT26900000000000151026": august,
            "PRLV URSSAF AOUT2026900000000000151026": august,
            "PRLV URSSAF 990000000000    SEPT26900000000000161126": {
                date(2026, 9, 1),
            },
            # Detached from its month, a long number is a reference, not a year.
            "PRLV URSSAF AOUT 26900000000000151026": set(),
            # Glued digits whose year is far from the debit stay a reference.
            "PRLV URSSAF AOUT90000000000026": set(),
            # A bank date or an amount is not a period.
            "PRLV URSSAF 15/10/26": set(),
            "PRLV URSSAF 15/10/2026": set(),
            "PRLV URSSAF 2026-10-15": set(),
            "PRLV URSSAF 5.20 EUR": set(),
            "PRLV URSSAF MAISON26": set(),
            # A month far from the debit date is a reference, not its period.
            "PRLV URSSAF 05-20": set(),
            "PRLV URSSAF": set(),
        }
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertEqual(_label_periods(label, debit_date), expected)

    def test_label_period_parser_needs_a_whole_year_after_a_separator(self):
        """A number that only starts like a year names no month."""
        august = {date(2026, 8, 1)}
        for separator in (" ", "   ", ".", "_", "/", "-", "'", " - "):
            for number, debit_date, expected in (
                ("26", date(2026, 10, 15), august),
                ("2026", date(2026, 10, 15), august),
                ("269", date(2026, 10, 15), set()),
                ("2690", date(2026, 10, 15), set()),
                ("26900", date(2026, 10, 15), set()),
                ("202690", date(2026, 10, 15), set()),
                ("26900000000000151026", date(2026, 10, 15), set()),
                ("1999", date(2019, 10, 15), set()),
            ):
                label = f"PRLV URSSAF AOUT{separator}{number}"
                with self.subTest(label=label):
                    self.assertEqual(_label_periods(label, debit_date), expected)

    def test_number_after_a_month_name_does_not_select_a_payroll(self):
        payslips = [self._posted_payslip_for(month) for month in (6, 7, 8)]
        self._urssaf_debit(payslips[-1], 1550.0, "PRLV URSSAF AOUT 2690")
        for payslip in payslips:
            payslip.action_refresh_candidates()
            self.assertEqual(payslip.tese_payment_candidate_count, 1)
            self.assertFalse(payslip.tese_payment_ready)

    def test_urssaf_label_month_limits_the_debit_to_its_period(self):
        june, july, august = (
            self._posted_payslip_for(month) for month in (6, 7, 8)
        )
        debit = self._urssaf_debit(august, 1550.0, "PRLV URSSAF AOUT26")
        for payslip in (june, july, august):
            payslip.action_refresh_candidates()

        for payslip in (june, july):
            self.assertEqual(payslip.tese_payment_candidate_count, 0)
            self.assertFalse(payslip.tese_payment_best_line_id)
            self.assertFalse(payslip.tese_payment_ready)
        self.assertEqual(august.tese_payment_best_line_id, debit)
        self.assertTrue(august.tese_payment_ready)
        self.assertIn("unique exact safe", august.tese_payment_match_message)

        # Matching August must preserve the control message on unrelated June.
        june.action_finalize(notify=False)
        june_message = june.bank_reconcile_message
        august.action_reconcile_tese()
        self.assertTrue(august.tese_payment_reconciled)
        self.assertFalse(june.tese_payment_reconciled)
        self.assertFalse(july.tese_payment_reconciled)
        self.assertEqual(june.bank_reconcile_message, june_message)

    def _debit_glued_to_its_mandate(self, payslip):
        return self._urssaf_debit(
            payslip,
            1550.0,
            "PRLV URSSAF 990000000000    AOUT26900000000000151026",
        )

    def test_month_glued_to_a_mandate_number_still_names_its_payroll(self):
        june, july, august = (
            self._posted_payslip_for(month) for month in (6, 7, 8)
        )
        debit = self._debit_glued_to_its_mandate(august)
        for payslip in (june, july, august):
            payslip.action_refresh_candidates()

        for payslip in (june, july):
            self.assertEqual(payslip.tese_payment_candidate_count, 0)
            self.assertFalse(payslip.tese_payment_best_line_id)
        self.assertEqual(august.tese_payment_best_line_id, debit)
        self.assertTrue(august.tese_payment_ready)

    def test_upgrade_reranks_only_records_facing_a_glued_label(self):
        """The upgrade repairs the suggestions the old parser stored, no more."""
        june, july, august, november = (
            self._posted_payslip_for(month) for month in (6, 7, 8, 11)
        )
        debit = self._debit_glued_to_its_mandate(august)
        payslips = june | july | august | november
        # What the previous version stored: the same debit offered three times.
        (june | july | august).sudo().with_context(
            _tese_internal_write=TESE_INTERNAL_WRITE_TOKEN,
        ).write({
            "tese_payment_ready": False,
            "tese_payment_candidate_count": 1,
            "tese_payment_best_line_id": debit.id,
            "tese_payment_match_message": "stale",
        })
        november.sudo().with_context(
            _tese_internal_write=TESE_INTERNAL_WRITE_TOKEN,
        ).write({"tese_payment_match_message": "untouched"})
        moves = payslips.move_id | debit.move_id
        self.env.flush_all()

        def ledger():
            moves.invalidate_recordset()
            moves.line_ids.invalidate_recordset()
            return moves.read(["state", "name", "date", "write_date"]), (
                moves.line_ids.read([
                    "account_id", "debit", "credit", "amount_residual",
                    "reconciled", "write_date",
                ])
            )

        before = ledger()
        move_count = self.env["account.move"].search_count([])
        script = file_path(
            "usl_tese_payroll/migrations/saas~19.3.1.4.12/post-migrate.py",
        )
        spec = importlib.util.spec_from_file_location("tese_1_4_12", script)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(self.env.cr, "saas~19.3.1.4.11")
        self.env.invalidate_all()

        for payslip in (june, july):
            self.assertEqual(payslip.tese_payment_candidate_count, 0)
            self.assertFalse(payslip.tese_payment_best_line_id)
        self.assertTrue(august.tese_payment_ready)
        self.assertEqual(august.tese_payment_best_line_id, debit)
        self.assertEqual(november.tese_payment_match_message, "untouched")
        self.assertEqual(set(payslips.mapped("state")), {"to_reconcile"})
        self.assertEqual(ledger(), before)
        self.assertEqual(self.env["account.move"].search_count([]), move_count)

    def test_unlabelled_urssaf_debit_fitting_several_months_is_ambiguous(self):
        june, july, august = (
            self._posted_payslip_for(month) for month in (6, 7, 8)
        )
        debit = self._urssaf_debit(august, 1550.0, "PRLV URSSAF TESE")
        for payslip in (june, july, august):
            payslip.action_refresh_candidates()

        for payslip in (june, july, august):
            others = (june | july | august) - payslip
            with self.subTest(payslip=payslip.name):
                self.assertEqual(payslip.tese_payment_best_line_id, debit)
                self.assertFalse(payslip.tese_payment_ready)
                self.assertIn(
                    "No candidate is ready",
                    payslip.tese_payment_match_message,
                )
                for other in others:
                    self.assertIn(
                        other.tese_reference,
                        payslip.tese_payment_match_message,
                    )
                with self.assertRaisesRegex(UserError, "unique safe"):
                    payslip.action_reconcile_tese()
        self.assertFalse(debit.reconciled)

    def _check_posting_refreshes_existing_rival(self, *, post_move):
        january = self._posted_payslip_for(1)
        july = self._posted_payslip_for(7)
        debit = self._urssaf_debit(july, july.tese_detailed_total, "PRLV URSSAF")
        january.action_finalize(notify=False)
        january_message = january.bank_reconcile_message

        august = self._new_payslip(month=8)
        august.action_prepare()
        august.action_create_draft_entry()
        self._attach_pdf(august)
        self.assertTrue(july.tese_payment_ready)
        self.assertEqual(july.tese_payment_best_line_id, debit)

        (august.move_id if post_move else august).action_post()

        self.assertEqual(august.state, "to_reconcile")
        self.assertFalse(july.tese_payment_ready)
        self.assertIn(august.tese_reference, july.tese_payment_match_message)
        self.assertFalse(august.tese_payment_ready)
        self.assertIn(july.tese_reference, august.tese_payment_match_message)
        self.assertIn(july.tese_reference, august.bank_reconcile_message)
        self.assertEqual(january.bank_reconcile_message, january_message)
        with self.assertRaisesRegex(UserError, "unique safe"):
            july.action_reconcile_tese()
        self.assertFalse(debit.reconciled)

    def test_posting_payslip_refreshes_existing_rival(self):
        self._check_posting_refreshes_existing_rival(post_move=False)

    def test_posting_journal_entry_refreshes_existing_rival(self):
        self._check_posting_refreshes_existing_rival(post_move=True)

    def test_posting_ignores_another_companys_urssaf_debit(self):
        journal = self.setup_other_company()["default_journal_bank"]
        journal.suspense_account_id.reconcile = True
        august = self._new_payslip(month=8)
        august.action_prepare()
        august.action_create_draft_entry()
        self._attach_pdf(august)
        foreign = self.env["account.bank.statement.line"].with_company(
            journal.company_id,
        ).create({
            "journal_id": journal.id,
            "payment_ref": "PRLV URSSAF",
            "amount": -august.tese_detailed_total,
            "date": august.tese_payment_date,
        })
        self.assertNotEqual(foreign.company_id, august.company_id)

        august.action_post()

        self.assertEqual(august.tese_payment_candidate_count, 0)
        self.assertFalse(august.tese_payment_ready)
        self.assertFalse(foreign.is_reconciled)

    def test_matching_one_urssaf_debit_releases_the_other_month(self):
        july = self._posted_payslip_for(7)
        august = self._posted_payslip_for(8)
        amount = july.tese_detailed_total
        july_debit = self._urssaf_debit(july, amount, "PRLV URSSAF A")
        august_debit = self._urssaf_debit(august, amount, "PRLV URSSAF B")

        self.assertEqual(july.tese_payment_best_line_id, july_debit)
        self.assertEqual(august.tese_payment_best_line_id, august_debit)
        self.assertFalse(july.tese_payment_ready)
        self.assertFalse(august.tese_payment_ready)
        self.assertIn(july.tese_reference, august.tese_payment_match_message)

        # The accountant chooses July manually while both debits are ambiguous.
        july._create_settlement_bridge(
            "tese",
            {"line": july_debit, "amount": amount},
            july._debt_lines("tese"),
        )

        self.assertTrue(july_debit.reconciled)
        self.assertTrue(july.tese_payment_reconciled)
        self.assertEqual(july.state, "to_reconcile")  # Salary is still open.
        self.assertFalse(august_debit.reconciled)
        self.assertTrue(august.tese_payment_ready)
        self.assertEqual(august.tese_payment_candidate_count, 1)
        self.assertEqual(august.tese_payment_best_line_id, august_debit)
        self.assertNotIn(july.tese_reference, august.tese_payment_match_message)

        august.action_reconcile_tese()
        self.assertTrue(august_debit.reconciled)
        self.assertTrue(august.tese_payment_reconciled)

    def test_two_payrolls_of_one_month_stay_ambiguous_despite_the_label(self):
        other_employee = self.env["hr.employee"].sudo().create({
            "name": "Second Employee",
            "company_id": self.company.id,
            "work_email": "second.payroll@example.test",
        })
        other_employee.version_id.write({
            "date_version": date(2026, 1, 1),
            "contract_date_start": date(2026, 1, 1),
            "wage": 3000.0,
            "hours_per_week": 35.0,
        })
        other_profile = self.profile.sudo().copy({
            "name": "Second TESE 2026",
            "employee_id": other_employee.id,
            "hr_version_id": other_employee.version_id.id,
        })
        august = self._posted_payslip_for(8)
        twin = self.env["usl.tese.payslip"].with_user(self.workflow_user).create({
            "company_id": self.company.id,
            "employee_id": other_employee.id,
            "profile_id": other_profile.id,
            "pay_period": date(2026, 8, 1),
            "tese_reference": "TESE-2026-08-TWIN",
        })
        twin.action_prepare()
        twin.action_create_draft_entry()
        self._attach_pdf(twin)
        twin.action_post()
        self._urssaf_debit(august, 1550.0, "PRLV URSSAF AOUT26")
        august.action_refresh_candidates()
        self.assertFalse(august.tese_payment_ready)
        self.assertIn(twin.tese_reference, august.tese_payment_match_message)

    def test_september_debit_is_found_by_its_label_within_the_rounding(self):
        august = self._posted_payslip_for(8)
        september = self._posted_payslip_for(9)
        self._urssaf_debit(august, 1550.0, "PRLV URSSAF AOUT26")
        september_debit = self._urssaf_debit(
            september,
            1550.22,
            "PRLV URSSAF SEPT26",
            collection_date=date(2026, 11, 16),
        )
        september.action_refresh_candidates()
        self.assertEqual(september.tese_payment_candidate_count, 1)
        self.assertEqual(september.tese_payment_best_line_id, september_debit)
        self.assertTrue(september.tese_payment_ready)
        self.assertEqual(september.tese_payment_candidate_amount, 1550.22)

        september.action_reconcile_tese()
        self.assertEqual(september.tese_bank_difference, 0.22)
        self.assertTrue(september.tese_payment_reconciled)

    def test_statement_import_refreshes_open_payrolls_without_a_click(self):
        september = self._posted_payslip_for(9)
        self.assertEqual(september.tese_payment_candidate_count, 0)
        debit = self._urssaf_debit(
            september,
            1550.0,
            "PRLV URSSAF SEPT26",
            collection_date=date(2026, 11, 16),
        )
        self.assertEqual(september.tese_payment_best_line_id, debit)
        self.assertTrue(september.tese_payment_ready)

    def test_allocated_debit_is_no_longer_offered_for_another_month(self):
        july = self._posted_payslip_for(7)
        august = self._posted_payslip_for(8)
        debit = self._urssaf_debit(august, 1550.0, "PRLV URSSAF TESE")
        july.action_refresh_candidates()
        august.action_refresh_candidates()
        self.assertEqual(july.tese_payment_best_line_id, debit)
        self.assertEqual(august.tese_payment_best_line_id, debit)

        # The reviewer picks August in Bank Matching.
        august._create_settlement_bridge(
            "tese",
            {"line": debit, "amount": 1550.0},
            august._debt_lines("tese"),
        )
        self.assertTrue(debit.reconciled)
        self.assertEqual(july.tese_payment_candidate_count, 0)
        self.assertFalse(july.tese_payment_best_line_id)
        self.assertFalse(july.tese_payment_ready)
