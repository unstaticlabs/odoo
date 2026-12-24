import datetime as dt
import hashlib
from unittest.mock import patch

from odoo import SUPERUSER_ID, Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes, file_open

from odoo.addons.usl_documents.models.document import UslDocument
from odoo.addons.usl_documents.models.document_lifecycle import (
    UslDocument as UslDocumentLifecycle,
)
from odoo.addons.usl_documents.models.paperless_client import (
    PaperlessClient,
    PaperlessError,
)


@tagged("post_install", "-at_install", "usl_documents_accounting")
class TestAccountingDocumentContexts(TransactionCase):
    def test_accountant_reviewer_receives_evidence_reader_role(self):
        profile = self.env["res.users"]._usl_pocketid_profile_definitions()[
            "accountant_reviewer"
        ]

        self.assertIn(
            "usl_documents.group_documents_accountant",
            profile["groups"],
        )
        self.assertNotIn(
            "usl_documents.group_documents_user",
            profile["groups"],
        )
        self.assertNotIn(
            "usl_documents.group_documents_manager",
            profile["groups"],
        )
        self.assertEqual(len(profile["groups"]), len(set(profile["groups"])))

    def test_tax_and_closing_records_support_archived_evidence(self):
        allowed = self.env["usl.document.link"]._allowed_models()
        self.assertIn("rebuild.account.declaration", allowed)
        self.assertIn("rebuild.account.closing.period", allowed)
        self.assertIn("account.bank.statement", allowed)
        for model_name in (
            "rebuild.account.declaration",
            "rebuild.account.closing.period",
        ):
            self.assertIn("archived_document_count", self.env[model_name]._fields)
            self.assertTrue(
                callable(
                    getattr(self.env[model_name], "action_open_documents_workspace"),
                ),
            )

    def test_accounting_forms_use_one_contextual_documents_entry_point(self):
        for xmlid in (
            "usl_documents_accounting.view_rebuild_account_declaration_documents",
            "usl_documents_accounting.view_rebuild_account_closing_documents",
        ):
            arch = self.env.ref(xmlid).arch_db
            self.assertEqual(arch.count('name="action_open_documents_workspace"'), 1)
            self.assertNotIn('string="Upload"', arch)
            self.assertIn('<span class="o_stat_text">Documents</span>', arch)
            self.assertIn("document_archive_failure_count", arch)
            self.assertIn("document_archive_pending_count", arch)
            self.assertNotIn("Find / upload", arch)
            self.assertNotIn("Evidence", arch)
            self.assertNotIn("action_open_archived_documents", arch)

    def test_bank_statement_uses_one_first_class_documents_entry_point(self):
        arch = self.env.ref(
            "usl_documents_accounting.view_bank_statement_review_documents",
        ).arch_db

        self.assertIn("Official statement", arch)
        self.assertIn('name="bank_evidence_document_id"', arch)
        self.assertIn(
            "decoration-danger=\"bank_evidence_archive_state in "
            "('not_requested', 'failed', 'unavailable')\"",
            arch,
        )
        self.assertIn(
            'decoration-success="bank_evidence_archive_state == \'archived\'"',
            arch,
        )
        self.assertNotIn('string="Archive"', arch)
        self.assertNotIn('name="action_open_documents_workspace"', arch)

    def _bank_evidence_fixture(self, content=None):
        company = self.env.company
        responsible = new_test_user(
            self.env,
            login="bank-evidence-responsible",
            groups="account.group_account_user",
        )
        banking_tag = (
            self.env["usl.paperless.tag"]
            .sudo()
            .with_context(usl_documents_cache_write=True)
            .create(
                {
                    "name": "Banking",
                    "paperless_id": 97991,
                    "matching_algorithm": "6",
                    "active": True,
                },
            )
        )
        self.env.ref("usl_documents.smart_view_banking").sudo().with_context(
            usl_documents_archive_view_sync=True,
        ).write({"tag_ids": [Command.set(banking_tag.ids)]})
        (
            self.env["usl.paperless.tag"]
            .sudo()
            .with_context(usl_documents_cache_write=True)
            .create(
                {
                    "name": "Bank statement",
                    "paperless_id": 97992,
                    "matching_algorithm": "6",
                    "active": True,
                },
            )
        )
        bank_account = self.env["res.partner.bank"].create(
            {
                "account_number": "FR7630001007941234567890185",
                "partner_id": company.partner_id.id,
                "company_id": company.id,
            },
        )
        journal = self.env["account.journal"].create(
            {
                "name": "Bank evidence archive",
                "code": "BEA1",
                "type": "bank",
                "company_id": company.id,
                "bank_account_id": bank_account.id,
            },
        )
        config = self.env["account.bank.ingestion.config"].create(
            {
                "name": "Bank evidence archive route",
                "company_id": company.id,
                "journal_id": journal.id,
                "source_account_identifier": bank_account.account_number,
                "responsible_user_id": responsible.id,
                "automatic_start_date": dt.date(2026, 7, 1),
                "alias_name": "bank-evidence-archive-test",
            },
        )
        ingestion = (
            self.env["account.bank.ingestion"]
            .sudo()
            .create(
                {
                    "name": "July bank evidence",
                    "config_id": config.id,
                    "sender": "hello@shine.fr",
                    "period_start": dt.date(2026, 7, 1),
                    "period_end": dt.date(2026, 7, 31),
                },
            )
        )
        bank_line = self.env["account.bank.statement.line"].create(
            {
                "name": "Evidence fixture movement",
                "payment_ref": "Evidence fixture movement",
                "journal_id": journal.id,
                "date": dt.date(2026, 7, 15),
                "amount": 10,
                "provider_code": "shine",
                "provider_account_id": bank_account.account_number,
                "provider_transaction_id": "ARCHIVE-FITID-1",
            },
        )
        statement = self.env["account.bank.statement"].create(
            {
                "name": "July 2026",
                "date": dt.date(2026, 7, 31),
                "ingestion_config_id": config.id,
                "period_start": dt.date(2026, 7, 1),
                "period_end": dt.date(2026, 7, 31),
                "balance_start": 0,
                "balance_end_real": 10,
                "balances_confirmed": True,
                "cutover_baseline_confirmed": True,
                "line_ids": [Command.set(bank_line.ids)],
            },
        )
        if content is None:
            with file_open(
                "usl_accounting/tests/fixtures/shine_statement.pdf",
                "rb",
            ) as fixture:
                content = fixture.read()
        attachment = (
            self.env["ir.attachment"]
            .sudo()
            .create(
                {
                    "name": "statement.pdf",
                    "raw": content,
                    "mimetype": "application/pdf",
                    "res_model": ingestion._name,
                    "res_id": ingestion.id,
                    "company_id": company.id,
                },
            )
        )
        source_file = (
            self.env["account.bank.ingestion.file"]
            .sudo()
            ._from_attachment(
                ingestion,
                attachment,
            )
        )
        source_file.sudo().write(
            {
                "statement_id": statement.id,
                "period_start": dt.date(2026, 7, 1),
                "period_end": dt.date(2026, 7, 31),
            },
        )

        source_file._accept_evidence()
        return statement, source_file, content

    def _archived_document(self, source_file, checksum=None, paperless_id=98001):
        checksum = checksum or source_file.sha256
        required_tags = self.env["usl.paperless.tag"].sudo().search(
            [("name", "in", ("Banking", "Bank statement"))],
        )
        document = self.env["usl.document"].sudo().create(
            {
                "name": "Archived bank statement",
                "paperless_id": paperless_id,
                "company_id": source_file.company_id.id,
                "confidentiality": "accounting",
                "accounting_evidence": True,
                "retention_hold": True,
                "review_state": "classified",
                "availability_state": "available",
                "permission_sync_state": "synchronized",
                "checksum": checksum,
                "tag_ids": [
                    Command.set(required_tags.ids),
                ],
            },
        )
        self.env["usl.document.version"].sudo().create(
            {
                "document_id": document.id,
                "paperless_version_id": "bank-version-1",
                "label": "Received original",
                "checksum": checksum,
                "is_current": True,
                "is_received_original": True,
                "source": "odoo_attachment",
            },
        )
        return document

    def test_archive_failure_is_visible_and_blocks_certification(self):
        statement, source_file, _content = self._bank_evidence_fixture()

        self.assertEqual(source_file.paperless_archive_state, "pending")
        self.assertEqual(statement.accepted_evidence_id, source_file)
        self.assertFalse(statement.can_certify)
        self.assertIn("Documents", statement.review_blocking_reason)
        with patch.object(
            UslDocumentLifecycle,
            "upload_from_odoo",
            side_effect=PaperlessError("Archive offline"),
        ):
            self.env[
                "account.bank.ingestion.file"
            ]._cron_archive_accepted_bank_evidence()
        self.assertEqual(source_file.paperless_archive_state, "failed")
        self._assert_neutral_failure(source_file)
        self.assertEqual(statement.accepted_evidence_id, source_file)
        statement.invalidate_recordset()
        self.assertFalse(statement.can_certify)
        self.assertIn(
            source_file.paperless_archive_error, statement.review_blocking_reason,
        )

    def test_retry_keeps_accepted_evidence_in_the_archive_queue(self):
        statement, source_file, _content = self._bank_evidence_fixture()

        self.assertEqual(source_file.evidence_status, "accepted")
        self.assertEqual(source_file.paperless_archive_state, "pending")

        source_file._associate_pdf()

        self.assertEqual(statement.accepted_evidence_id, source_file)
        self.assertEqual(source_file.evidence_status, "accepted")
        self.assertEqual(source_file.paperless_archive_state, "pending")
        queued = self.env["account.bank.ingestion.file"].search(
            [
                ("classification", "=", "pdf"),
                ("evidence_status", "=", "accepted"),
                ("paperless_archive_state", "in", ("pending", "processing")),
            ],
        )
        self.assertIn(source_file, queued)

    def test_accepted_bank_evidence_skips_generic_attachment_archive(self):
        statement, source_file, _content = self._bank_evidence_fixture()

        policy = statement._document_archive_policy(source_file.attachment_id)

        self.assertEqual(policy["archive_mode"], "never")
        self.assertEqual(policy["policy_reason"], "managed_bank_statement_evidence")
        self.assertTrue(policy["accounting_evidence"])

    def test_retry_reuses_exact_link_and_deactivates_conflicting_link(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        wrong_document = self._archived_document(source_file, checksum="f" * 64)
        exact_document = self._archived_document(source_file, paperless_id=98002)
        Link = self.env["usl.document.link"].sudo()
        wrong_link = Link.create(
            {
                "document_id": wrong_document.id,
                "res_model": statement._name,
                "res_id": statement.id,
                "record_name": statement.display_name,
                "company_id": statement.company_id.id,
                "linked_by_id": self.env.user.id,
                "version_id": "bank-version-1",
            },
        )
        exact_link = Link.create(
            {
                "document_id": exact_document.id,
                "res_model": statement._name,
                "res_id": statement.id,
                "record_name": statement.display_name,
                "company_id": statement.company_id.id,
                "linked_by_id": self.env.user.id,
                "version_id": "bank-version-1",
            },
        )

        with patch.object(UslDocument, "action_sync_permissions", return_value=True):
            source_file._process_bank_evidence_archive()

        wrong_link.invalidate_recordset()
        exact_link.invalidate_recordset()
        self.assertFalse(wrong_link.active)
        self.assertTrue(exact_link.active)
        self.assertEqual(source_file.paperless_archive_state, "archived")
        self.assertEqual(source_file.paperless_document_id, exact_document)
        self.assertEqual(source_file.paperless_version, "bank-version-1")

    def test_damaged_pdf_explains_replacement_and_is_not_sent_to_documents(self):
        statement, source_file, _content = self._bank_evidence_fixture(
            b"%PDF-1.4\ntruncated bank statement",
        )

        with patch.object(UslDocumentLifecycle, "upload_from_odoo") as upload:
            statement.action_archive_bank_evidence()

        upload.assert_not_called()
        self.assertEqual(source_file.paperless_archive_state, "failed")
        self.assertIn("damaged or incomplete", source_file.paperless_archive_error)
        statement.invalidate_recordset()
        self.assertIn("damaged or incomplete", statement.review_blocking_reason)

    def test_accountant_can_replace_damaged_pdf_from_the_monthly_statement(self):
        statement, damaged_source, _content = self._bank_evidence_fixture(
            b"%PDF-1.4\ntruncated bank statement",
        )
        with file_open(
            "usl_accounting/tests/fixtures/shine_statement.pdf",
            "rb",
        ) as fixture:
            replacement_content = fixture.read()
        replacement_checksum = hashlib.sha256(replacement_content).hexdigest()
        document = self._archived_document(
            damaged_source,
            checksum=replacement_checksum,
        )
        action = statement.action_open_statement_pdf_upload()
        self.assertEqual(action["context"]["default_statement_id"], statement.id)

        with (
            patch.object(
                UslDocumentLifecycle,
                "upload_from_odoo",
                return_value={"state": "duplicate", "document_id": document.id},
            ),
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            result = self.env["account.bank.ingestion.upload"].create(
                {
                    "ingestion_id": damaged_source.ingestion_id.id,
                    "statement_id": statement.id,
                    "source_file": BinaryBytes(replacement_content),
                    "source_filename": "statement-original.pdf",
                },
            ).action_add_file()

        statement.invalidate_recordset()
        replacement = statement.accepted_evidence_id
        self.assertNotEqual(replacement, damaged_source)
        self.assertEqual(damaged_source.evidence_status, "superseded")
        self.assertEqual(replacement.sha256, replacement_checksum)
        self.assertEqual(replacement.paperless_archive_state, "archived")
        self.assertEqual(replacement.paperless_document_id, document)
        self.assertEqual(result["params"]["type"], "success")

    def test_exact_archive_version_is_pinned_before_certification(self):
        statement, source_file, content = self._bank_evidence_fixture()
        document = self._archived_document(source_file)

        with (
            patch.object(
                UslDocumentLifecycle,
                "upload_from_odoo",
                return_value={
                    "state": "duplicate",
                    "document_id": document.id,
                },
            ) as upload_from_odoo,
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            statement.action_archive_bank_evidence()

        self.assertEqual(source_file.paperless_archive_state, "archived")
        self.assertEqual(source_file.paperless_document_id, document)
        self.assertEqual(source_file.paperless_version, "bank-version-1")
        self.assertTrue(
            self.env.ref("usl_documents.smart_view_banking").tag_ids
            <= document.tag_ids,
        )
        self.assertIn("Bank statement", document.tag_ids.mapped("name"))
        self.assertEqual(
            set(document.tag_ids.ids),
            set(upload_from_odoo.call_args.kwargs["tag_ids"]),
        )
        self.assertEqual(
            {"Banking", "Bank statement"},
            set(statement._document_archive_context()["tags"]),
        )
        self.assertEqual(source_file.sha256, hashlib.sha256(content).hexdigest())
        link = self.env["usl.document.link"].sudo().search(
            [
                ("document_id", "=", document.id),
                ("res_model", "=", statement._name),
                ("res_id", "=", statement.id),
            ],
        )
        self.assertEqual(link.version_id, "bank-version-1")
        statement.invalidate_recordset()
        self.assertTrue(statement.can_certify)
        self.assertEqual(statement.bank_evidence_document_id, document)
        self.assertEqual(
            statement.bank_evidence_document_version,
            "bank-version-1",
        )
        action = statement.action_open_evidence()
        self.assertEqual(action["tag"], "usl_documents.workspace")
        self.assertEqual(action["params"]["initial_document_id"], document.id)
        self.assertEqual(
            action["params"]["initial_version_id"],
            "bank-version-1",
        )
        self.assertEqual(action["params"]["res_model"], statement._name)
        self.assertEqual(action["params"]["res_id"], statement.id)

        account_only = new_test_user(
            self.env,
            login="bank-archive-account-only",
            groups="account.group_account_user",
        )
        self.assertTrue(
            account_only.has_group("usl_documents.group_documents_accountant"),
        )
        self.assertEqual(
            statement.with_user(account_only)
            .action_open_evidence()["params"]["initial_document_id"],
            document.id,
        )
        evidence_reader = new_test_user(
            self.env,
            login="bank-archive-evidence-reader",
            groups=(
                "account.group_account_user,"
                "usl_documents.group_documents_accountant"
            ),
        )
        self.assertEqual(
            statement.with_user(evidence_reader)
            .action_open_evidence()["params"]["initial_document_id"],
            document.id,
        )
        ordinary_user = new_test_user(
            self.env,
            login="bank-archive-ordinary-user",
            groups="base.group_user",
        )
        with self.assertRaises(AccessError):
            statement.with_user(ordinary_user).action_open_evidence()

        statement.action_certify()

        certification = statement.certification_ids.filtered(
            lambda event: event.event_type == "certify",
        )
        self.assertEqual(certification.paperless_document_id, document)
        self.assertEqual(certification.paperless_version, "bank-version-1")
        self.assertEqual(certification.evidence_sha256, source_file.sha256)

    def test_archive_without_exact_checksum_never_becomes_certifiable(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        document = self._archived_document(source_file, checksum="f" * 64)

        with patch.object(
            UslDocumentLifecycle,
            "upload_from_odoo",
            return_value={"state": "duplicate", "document_id": document.id},
        ):
            statement.action_archive_bank_evidence()

        self.assertEqual(source_file.paperless_archive_state, "failed")
        self.assertIn("exact official statement checksum", source_file.paperless_archive_error)
        self.assertFalse(source_file.paperless_document_id)
        self.assertFalse(
            self.env["usl.document.link"].sudo().search_count(
                [
                    ("res_model", "=", statement._name),
                    ("res_id", "=", statement.id),
                ],
            ),
        )
        statement.invalidate_recordset()
        self.assertFalse(statement.can_certify)

    def _refused_as_duplicate(self, statement, source_file):
        """Send the statement; Paperless refuses it while it processes it.

        Another document with this file arrived in the meantime, and the
        accountant cannot read it.
        """
        accountant = new_test_user(
            self.env,
            login="bank-duplicate-accountant",
            groups="account.group_account_user",
        )
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient, "upload_multipart", return_value="task-bank",
            ),
        ):
            statement.with_user(accountant).action_archive_bank_evidence()
        self.assertEqual(source_file.paperless_archive_state, "processing")
        operation = source_file.paperless_operation_id
        self.assertEqual(operation.user_id, accountant)
        document = self._archived_document(source_file)
        document.with_context(
            usl_documents_cache_write=True, usl_documents_policy_write=True,
        ).write(
            {
                "metadata_hash": operation.metadata_hash,
                "confidentiality": "private",
                "access_scope": "company",
                "name": "Secret name",
            },
        )
        with patch.object(
            PaperlessClient,
            "task",
            return_value={
                "status": "failure",
                "result_data": {"error_message": "It is a duplicate of Secret (#1)"},
            },
        ):
            self.env["account.bank.ingestion.file"]._cron_archive_accepted_bank_evidence()
        self.assertEqual(operation.state, "duplicate")
        return accountant, operation, document

    def test_a_statement_refused_as_a_duplicate_does_not_wait_for_ever(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        locks = {
            name: statement.company_id[name]
            for name in statement.company_id._fields
            if name.endswith("lock_date")
        }
        lines = statement.line_ids
        before = lines.move_id.mapped(lambda move: (move.state, move.write_date))
        accountant, operation, document = self._refused_as_duplicate(
            statement, source_file,
        )

        self.assertEqual(source_file.paperless_archive_state, "failed")
        self._assert_neutral_failure(source_file)
        # The statement follows it now: nothing else waits for a decision.
        self.assertTrue(operation.acknowledged)
        statement.invalidate_recordset()
        as_accountant = statement.with_user(accountant)
        self.assertEqual(as_accountant.bank_evidence_archive_state, "failed")
        self.assertFalse(as_accountant.can_certify)

        # The way on: an administrator links the document, then a retry ends it.
        with patch.object(
            PaperlessClient, "set_document_permissions", return_value={},
        ):
            document.link_to_record(
                statement._name, statement.id, version_id="bank-version-1",
            )
            as_accountant.action_archive_bank_evidence()
        self.assertEqual(source_file.paperless_archive_state, "archived")
        self.assertEqual(source_file.paperless_document_id, document)
        self.assertEqual(statement.line_ids, lines)
        self.assertEqual(
            lines.move_id.mapped(lambda move: (move.state, move.write_date)), before,
        )
        self.assertEqual(
            {name: statement.company_id[name] for name in locks}, locks,
        )

    def _assert_neutral_failure(self, source_file):
        """The text says whom to ask, and nothing about another document."""
        self.assertEqual(source_file.paperless_archive_state, "failed")
        message = source_file.paperless_archive_error
        self.assertIn("ask a Documents administrator", message)
        for word in ("Secret", "already", "another", "choose", "document to use"):
            self.assertNotIn(word, message)

    def _other_document(self, source_file, **values):
        document = self._archived_document(source_file)
        document.with_context(
            usl_documents_cache_write=True, usl_documents_policy_write=True,
        ).write(
            {
                "confidentiality": "private",
                "access_scope": "company",
                "accounting_evidence": False,
                "retention_hold": False,
                "name": "Secret name",
                "metadata_hash": "0" * 64,
                "tag_ids": [Command.clear()],
                **values,
            },
        )
        self.env.flush_all()
        return document

    def _statement_metadata_hash(self, source_file):
        tags = self.env["usl.paperless.tag"].sudo().search(
            [("name", "in", ("Banking", "Bank statement"))],
        )
        Document = self.env["usl.document"].sudo()
        context = Document._upload_archive_context(
            False,
            self.env["usl.document.operation"],
            source_file.company_id,
            "accounting",
            tag_ids=tags.ids,
        )[0]
        return Document._archive_metadata_hash(context)

    def _policy(self, document):
        return document.sudo().read(
            [
                "confidentiality", "accounting_evidence", "retention_hold",
                "review_state", "tag_ids", "link_ids", "company_id",
            ],
        )

    def test_an_administrator_decides_before_a_statement_uses_a_document(self):
        """At the first send, at a retry, and from the queue."""
        statement, source_file, _content = self._bank_evidence_fixture()
        document = self._other_document(source_file)
        accountant = new_test_user(
            self.env,
            login="bank-existing-accountant",
            groups="account.group_account_user",
        )
        cron = self.env["account.bank.ingestion.file"]
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(PaperlessClient, "upload_multipart") as upload,
            patch.object(PaperlessClient, "update_document_metadata") as update,
        ):
            # The same file and the same classification: Documents reuses it.
            document.with_context(usl_documents_cache_write=True).write(
                {"metadata_hash": self._statement_metadata_hash(source_file)},
            )
            before = self._policy(document)
            for name, call in (
                ("queue", cron._cron_archive_accepted_bank_evidence),
                ("retry", statement.with_user(accountant).action_archive_bank_evidence),
                ("again", statement.with_user(accountant).action_archive_bank_evidence),
            ):
                with self.subTest(name):
                    call()
                    self._assert_neutral_failure(source_file)
                    self.assertFalse(source_file.paperless_document_id)
                    self.assertEqual(self._policy(document), before)
        upload.assert_not_called()
        update.assert_not_called()

    def _queue_evidence_for(self, source_file, person):
        """A person accepted the statement; the queue of OdooBot sends it."""
        source_file.paperless_requested_by_id = person
        source_file.ingestion_id.config_id.responsible_user_id = person
        queue = self.env["account.bank.ingestion.file"].with_user(SUPERUSER_ID)
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(PaperlessClient, "upload_multipart", return_value="task-q"),
        ):
            queue._cron_archive_accepted_bank_evidence()
        self.assertEqual(source_file.paperless_archive_state, "processing")
        return queue

    def _catalog(self):
        tags = self.env["usl.paperless.tag"].sudo().search([])
        return {
            "tags": {tag.paperless_id: tag.name for tag in tags},
            "correspondents": {},
            "document_types": {},
        }

    def _plain_accountant(self, login="bank-plain-accountant"):
        return new_test_user(self.env, login=login, groups="account.group_account_user")

    def test_the_queue_uses_the_rights_of_the_person_who_asked(self):
        """The document arrives while Paperless processes the statement."""
        statement, source_file, _content = self._bank_evidence_fixture()
        accountant = self._plain_accountant()
        refused = {"status": "failure", "result": "It is a duplicate of Secret (#1)"}
        known = {"status": "success", "related_document": 98001}
        hidden = {"confidentiality": "private"}
        evidence = {
            "confidentiality": "accounting",
            "accounting_evidence": True,
            "access_scope": "linked_record",
        }
        operations = self.env["usl.document.operation"].with_user(SUPERUSER_ID)
        for level, values in (("private", hidden), ("accounting", evidence)):
            for answer in (refused, known):
                for person in (accountant, self.env.ref("base.user_root")):
                    for first in ("statement", "documents"):
                        with (
                            self.subTest(
                                level, answer=answer["status"], person=person.login,
                                first=first,
                            ),
                            self.cr.savepoint() as savepoint,
                        ):
                            queue = self._queue_evidence_for(source_file, person)
                            operation = source_file.paperless_operation_id
                            document = self._other_document(
                                source_file,
                                metadata_hash=operation.metadata_hash,
                                **values,
                            )
                            before = self._policy(document)
                            with (
                                patch.object(
                                    PaperlessClient, "task", return_value=answer,
                                ),
                                patch.object(
                                    PaperlessClient, "get_document",
                                    return_value={"id": 98001, "title": "Changed"},
                                ),
                                patch.object(
                                    PaperlessClient, "set_document_permissions",
                                    return_value={},
                                ) as sent,
                                patch.object(
                                    PaperlessClient, "update_document_metadata",
                                    return_value={"id": 98001, "title": "Changed"},
                                ) as update,
                                patch.object(
                                    PaperlessClient, "metadata_catalog",
                                    return_value=self._catalog(),
                                ),
                            ):
                                if first == "documents":
                                    # The queue of Documents can be the first to ask.
                                    operations.cron_poll_operations()
                                queue._cron_archive_accepted_bank_evidence()
                            self.assertFalse(source_file.paperless_document_id)
                            self.assertEqual(self._policy(document), before)
                            self.assertEqual(document.name, "Secret name")
                            self._assert_neutral_failure(source_file)
                            sent.assert_not_called()
                            update.assert_not_called()
                            savepoint.rollback()

    def test_the_queue_leaves_a_document_that_was_there_before(self):
        """Also when Documents does not know its classification."""
        _statement, source_file, _content = self._bank_evidence_fixture()
        queue = self._queue_evidence_for(source_file, self._plain_accountant())
        document = self._other_document(source_file, metadata_hash=False)
        self.env.cr.execute(
            "UPDATE usl_document SET create_date = create_date - interval '1 day' "
            "WHERE id = %s", [document.id],
        )
        document.invalidate_recordset()
        before = self._policy(document)
        with (
            patch.object(
                PaperlessClient, "task",
                return_value={"status": "success", "related_document": 98001},
            ),
            patch.object(
                PaperlessClient, "get_document",
                return_value={"id": 98001, "title": "Changed"},
            ),
            patch.object(
                PaperlessClient, "metadata_catalog", return_value=self._catalog(),
            ),
            patch.object(UslDocumentLifecycle, "update_archive_metadata") as update,
        ):
            queue._cron_archive_accepted_bank_evidence()
        update.assert_not_called()
        self.assertEqual(self._policy(document), before)
        self._assert_neutral_failure(source_file)

    def test_the_queue_archives_the_statement_that_it_sent(self):
        """Also when the synchronization saw the new document first."""
        _statement, source_file, _content = self._bank_evidence_fixture()
        person = self._plain_accountant()
        tags = self.env["usl.paperless.tag"].sudo().search(
            [("name", "in", ("Banking", "Bank statement"))],
        )
        payload = {
            "id": 98001,
            "title": "Statement",
            "tags": tags.mapped("paperless_id"),
            "versions": [
                {"id": 98001, "checksum": source_file.sha256, "is_root": True},
            ],
        }
        for mirrored in (False, True):
            with self.subTest(mirrored=mirrored), self.cr.savepoint() as savepoint:
                queue = self._queue_evidence_for(source_file, person)
                if mirrored:
                    self._other_document(source_file, metadata_hash=False)
                with (
                    patch.object(
                        PaperlessClient, "task",
                        return_value={"status": "success", "related_document": 98001},
                    ),
                    patch.object(PaperlessClient, "get_document", return_value=payload),
                    patch.object(
                        PaperlessClient, "metadata_catalog",
                        return_value=self._catalog(),
                    ),
                    patch.object(
                        PaperlessClient, "set_document_permissions", return_value={},
                    ),
                    patch.object(UslDocumentLifecycle, "update_archive_metadata"),
                ):
                    queue._cron_archive_accepted_bank_evidence()
                self.assertFalse(source_file.paperless_archive_error)
                self.assertEqual(source_file.paperless_archive_state, "archived")
                self.assertEqual(source_file.paperless_document_id.paperless_id, 98001)
                self.assertEqual(
                    source_file.paperless_document_id.confidentiality, "accounting",
                )
                savepoint.rollback()

    def test_a_document_that_is_there_is_found_before_anything_is_sent(self):
        """The statement makes no upload, so Documents has nothing to follow."""
        statement, source_file, _content = self._bank_evidence_fixture()
        self._other_document(source_file)
        accountant = self._plain_accountant()
        Operation = self.env["usl.document.operation"].sudo()
        before = Operation.search_count([])
        with patch.object(UslDocumentLifecycle, "upload_from_odoo") as upload:
            statement.with_user(accountant).action_archive_bank_evidence()
        upload.assert_not_called()
        self._assert_neutral_failure(source_file)
        self.assertEqual(Operation.search_count([]), before)

    def test_only_the_accepted_file_of_a_statement_is_sent(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        statement.sudo().with_context(
            bank_review_internal=True,
        ).accepted_evidence_id = False
        with patch.object(UslDocumentLifecycle, "upload_from_odoo") as upload:
            source_file._process_bank_evidence_archive()
        upload.assert_not_called()
        self.assertEqual(source_file.paperless_archive_state, "pending")

    def test_an_accountant_reads_one_text_for_each_cause(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        as_accountant = statement.with_user(self._plain_accountant())
        texts = {}
        offline = PaperlessError("Archive offline")
        for name, states in (
            ("available", {"availability_state": "available"}),
            ("trashed", {"availability_state": "trashed"}),
            ("offline", None),
            ("refused", None),
        ):
            with self.subTest(name), self.cr.savepoint() as savepoint:
                if states:
                    self._other_document(source_file, **states)
                with (
                    patch.object(PaperlessClient, "search", return_value={"results": []}),
                    patch.object(
                        PaperlessClient, "upload_multipart",
                        side_effect=offline if name == "offline" else None,
                        return_value="task-text",
                    ),
                    patch.object(
                        PaperlessClient, "task",
                        return_value={"status": "failure", "result": "Broken worker"},
                    ),
                ):
                    result = as_accountant.action_archive_bank_evidence()
                    if source_file.paperless_archive_state == "processing":
                        result = as_accountant.action_archive_bank_evidence()
                self._assert_neutral_failure(source_file)
                texts[name] = result["params"]["message"]
                savepoint.rollback()
        self.assertEqual(len(texts), 4)
        self.assertEqual(len(set(texts.values())), 1, texts)

    def test_a_statement_uses_a_document_that_the_person_can_use(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        document = self._archived_document(source_file)
        document.with_context(usl_documents_cache_write=True).write(
            {"metadata_hash": self._statement_metadata_hash(source_file)},
        )
        accountant = new_test_user(
            self.env,
            login="bank-reading-accountant",
            groups="account.group_account_user,usl_documents.group_documents_accountant",
        )
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient, "set_document_permissions", return_value={},
            ),
        ):
            statement.with_user(accountant).action_archive_bank_evidence()
        self.assertEqual(source_file.paperless_archive_state, "archived")
        self.assertEqual(source_file.paperless_document_id, document)

    def test_an_administrator_chooses_the_document_on_the_statement(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        document = self._other_document(source_file)
        administrator = new_test_user(
            self.env,
            login="bank-documents-administrator",
            groups=(
                "account.group_account_user,usl_documents.group_documents_manager"
            ),
        )
        accountant = new_test_user(
            self.env,
            login="bank-other-accountant",
            groups="account.group_account_user,usl_documents.group_documents_user",
        )
        lines = statement.line_ids.move_id.mapped(
            lambda move: (move.state, move.write_date),
        )
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(PaperlessClient, "upload_multipart"),
            patch.object(
                PaperlessClient, "set_document_permissions", return_value={},
            ),
            patch.object(UslDocumentLifecycle, "update_archive_metadata"),
        ):
            statement.action_archive_bank_evidence()
            self._assert_neutral_failure(source_file)
            statement.invalidate_recordset()
            as_administrator = statement.with_user(administrator)
            self.assertEqual(
                as_administrator.bank_evidence_match_ids.ids, document.ids,
            )
            self.assertNotIn(
                "bank_evidence_match_ids",
                statement.with_user(accountant).fields_get(),
            )
            action = {"bank_statement_id": statement.id}
            reader = new_test_user(
                self.env,
                login="bank-documents-reader",
                groups=(
                    "account.group_account_readonly,"
                    "usl_documents.group_documents_manager"
                ),
            )
            self.assertTrue(statement.with_user(reader).has_access("read"))
            self.assertFalse(statement.with_user(reader).bank_evidence_match_ids)
            before = self._policy(document)
            for person in (accountant, reader):
                with self.subTest(person=person.login), self.assertRaises(AccessError):
                    document.with_user(person).with_context(
                        **action,
                    ).action_use_for_bank_statement()
            self.assertEqual(self._policy(document), before)
            unrelated = self._archived_document(
                source_file, checksum="c" * 64, paperless_id=98002,
            )
            with self.assertRaises(UserError):
                unrelated.with_user(administrator).with_context(
                    **action,
                ).action_use_for_bank_statement()
            document.with_user(administrator).with_context(
                **action,
            ).action_use_for_bank_statement()
        self.assertEqual(source_file.paperless_archive_state, "archived")
        self.assertEqual(source_file.paperless_document_id, document)
        self.assertEqual(source_file.paperless_version, "bank-version-1")
        self.assertEqual(document.confidentiality, "accounting")
        statement.invalidate_recordset()
        self.assertFalse(as_administrator.bank_evidence_match_ids)
        self.assertEqual(
            statement.line_ids.move_id.mapped(
                lambda move: (move.state, move.write_date),
            ),
            lines,
        )

    def test_the_choice_of_an_administrator_can_be_undone(self):
        """Perform the choice, reverse it, and verify the document and its history."""
        statement, source_file, _content = self._bank_evidence_fixture()
        document = self._other_document(source_file, review_state="classified")
        administrator = new_test_user(
            self.env,
            login="bank-undo-administrator",
            groups=(
                "account.group_account_user,usl_documents.group_documents_manager"
            ),
        )
        fields = (
            "confidentiality", "accounting_evidence", "retention_hold", "review_state",
        )
        before = {name: document[name] for name in fields}
        as_administrator = document.with_user(administrator)
        with (
            patch.object(PaperlessClient, "search", return_value={"results": []}),
            patch.object(
                PaperlessClient, "set_document_permissions", return_value={},
            ),
            patch.object(UslDocumentLifecycle, "update_archive_metadata"),
        ):
            statement.with_user(administrator).action_archive_bank_evidence()
            as_administrator.with_context(
                bank_statement_id=statement.id,
            ).action_use_for_bank_statement()
            self.assertEqual(source_file.paperless_archive_state, "archived")
            self.assertEqual(document.confidentiality, "accounting")
            self.assertTrue(document.retention_hold)
            history = document.message_ids

            as_administrator.unlink_from_record(statement._name, statement.id)
            as_administrator.write(before)
        self.assertEqual({name: document[name] for name in fields}, before)
        self.assertFalse(document.link_ids.filtered("active"))
        self.assertTrue(document.version_ids)
        self.assertEqual(document.availability_state, "available")
        self.assertEqual(document.message_ids & history, history)
        # The statement keeps its file, and cannot be certified with it any more.
        statement.invalidate_recordset()
        self.assertTrue(statement.accepted_evidence_id)
        self.assertFalse(statement.can_certify)

    def test_a_statement_whose_upload_is_gone_does_not_wait_for_ever(self):
        statement, source_file, _content = self._bank_evidence_fixture()
        source_file.write(
            {"paperless_archive_state": "processing", "paperless_operation_id": False},
        )
        statement.action_archive_bank_evidence()
        self.assertEqual(source_file.paperless_archive_state, "failed")
        self.assertIn("Retry Documents", source_file.paperless_archive_error)

    def test_replacement_is_a_new_pinned_version_after_reopening(self):
        statement, source_file, content = self._bank_evidence_fixture()
        document = self._archived_document(source_file)
        duplicate = {"state": "duplicate", "document_id": document.id}
        with (
            patch.object(UslDocumentLifecycle, "upload_from_odoo", return_value=duplicate),
            patch.object(UslDocument, "action_sync_permissions", return_value=True),
        ):
            statement.action_archive_bank_evidence()
        statement.action_certify()

        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"availability_state": "trashed"},
        )
        statement.invalidate_recordset()
        self.assertEqual(statement.review_status, "attention")
        self.assertEqual(statement.bank_evidence_archive_state, "unavailable")
        with self.assertRaisesRegex(UserError, "Restore the original in Documents"):
            statement.action_open_evidence()
        document.sudo().with_context(usl_documents_cache_write=True).write(
            {"availability_state": "available"},
        )

        self.env["account.bank.statement.reopen"].create(
            {
                "statement_id": statement.id,
                "reason": "The bank sent a corrected official PDF.",
            },
        ).action_reopen()
        replacement_content = content + b"\n% corrected synthetic statement\n"
        replacement_attachment = self.env["ir.attachment"].sudo().create(
            {
                "name": "statement-corrected.pdf",
                "raw": replacement_content,
                "mimetype": "application/pdf",
                "res_model": source_file.ingestion_id._name,
                "res_id": source_file.ingestion_id.id,
                "company_id": source_file.company_id.id,
            },
        )
        replacement = (
            self.env["account.bank.ingestion.file"]
            .sudo()
            ._from_attachment(source_file.ingestion_id, replacement_attachment)
        )
        replacement.sudo().write(
            {
                "statement_id": statement.id,
                "period_start": statement.period_start,
                "period_end": statement.period_end,
            },
        )
        replacement._accept_evidence()
        first_version = document.version_ids.filtered(
            lambda version: version.paperless_version_id == "bank-version-1",
        )
        first_version.sudo().write({"is_current": False})
        self.env["usl.document.version"].sudo().create(
            {
                "document_id": document.id,
                "paperless_version_id": "bank-version-2",
                "label": "Corrected official statement",
                "checksum": replacement.sha256,
                "is_current": True,
                "source": "odoo_attachment",
            },
        )
        document.invalidate_recordset(["version_ids"])

        with patch.object(
            UslDocument,
            "action_sync_permissions",
            return_value=True,
        ):
            statement.action_archive_bank_evidence()

        self.assertEqual(source_file.evidence_status, "superseded")
        self.assertEqual(replacement.paperless_document_id, document)
        self.assertEqual(replacement.paperless_version, "bank-version-2")
        self.assertEqual(
            document.link_ids.filtered(
                lambda link: (
                    link.res_model == statement._name and link.res_id == statement.id
                ),
            ).version_id,
            "bank-version-2",
        )
        statement.invalidate_recordset()
        self.assertTrue(statement.can_certify)
        statement.action_certify()
        certification_versions = set(
            statement.certification_ids.filtered(
                lambda event: event.event_type == "certify",
            ).mapped("paperless_version"),
        )
        self.assertEqual(
            certification_versions,
            {"bank-version-1", "bank-version-2"},
        )
