import base64
import logging

from psycopg2.errors import SerializationFailure, UniqueViolation

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError
from odoo.sql_db import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY

from odoo.addons.usl_accounting.models.bank_statement_review import (
    is_accounting_operator,
)
from odoo.addons.usl_documents.models.paperless_client import PaperlessError

_logger = logging.getLogger(__name__)

BANK_STATEMENT_TAG_NAME = "Bank statement"

# The context of all that the archive of a statement does: the company of the
# statement. ``usl.document.write`` then refuses to replace a chosen access.
STATEMENT_COMPANY = "usl_bank_statement_company_id"


class AccountBankStatement(models.Model):
    _name = "account.bank.statement"
    _inherit = ["account.bank.statement", "usl.document.link.mixin"]

    bank_evidence_document_id = fields.Many2one(
        "usl.document",
        string="Documents record",
        related="accepted_evidence_id.paperless_document_id",
        readonly=True,
    )
    bank_evidence_document_version = fields.Char(
        string="Official version",
        related="accepted_evidence_id.paperless_version",
        readonly=True,
    )

    bank_evidence_archive_state = fields.Selection(
        [
            ("not_requested", "Not in Documents"),
            ("pending", "Waiting for Documents"),
            ("processing", "Filing in Documents"),
            ("archived", "Available"),
            ("unavailable", "Documents unavailable"),
            ("failed", "Needs attention"),
        ],
        string="Documents status",
        compute="_compute_bank_evidence_archive",
    )
    bank_evidence_archive_error = fields.Char(
        string="Documents issue",
        compute="_compute_bank_evidence_archive",
    )

    bank_evidence_match_ids = fields.Many2many(
        "usl.document",
        string="Documents with this official statement",
        compute="_compute_bank_evidence_match_ids",
        groups="usl_documents.group_documents_manager",
    )

    def _document_archive_policy(self, attachment):
        policy = super()._document_archive_policy(attachment)
        self.ensure_one()
        evidence = self.accepted_evidence_id
        if evidence and attachment == evidence.attachment_id:
            policy.update(
                {
                    "archive_mode": "never",
                    "document_role": "evidence",
                    "policy_reason": "managed_bank_statement_evidence",
                    "confidentiality": "accounting",
                    "accounting_evidence": True,
                },
            )
        return policy

    def _document_archive_context(self, attachment=None):
        self.ensure_one()
        values = super()._document_archive_context(attachment)
        values["tags"] = list(
            dict.fromkeys(
                [
                    *(values.get("tags") or []),
                    "Banking",
                    BANK_STATEMENT_TAG_NAME,
                ],
            ),
        )
        return values

    @api.depends(
        "accepted_evidence_id.paperless_archive_state",
        "accepted_evidence_id.paperless_archive_error",
        "accepted_evidence_id.paperless_document_id.availability_state",
        "accepted_evidence_id.paperless_document_id.accounting_evidence",
        "accepted_evidence_id.paperless_document_id.confidentiality",
        "accepted_evidence_id.paperless_document_id.permission_sync_state",
        "accepted_evidence_id.paperless_document_id.retention_hold",
        "accepted_evidence_id.paperless_document_id.review_state",
        "accepted_evidence_id.paperless_document_id.tag_ids",
    )
    def _compute_bank_evidence_archive(self):
        for statement in self:
            evidence = statement.accepted_evidence_id
            state = evidence.paperless_archive_state if evidence else "not_requested"
            error = evidence.paperless_archive_error if evidence else False
            pdf_error = (
                evidence._pdf_integrity_error(evidence._content())
                if evidence and evidence.classification == "pdf"
                else False
            )
            if pdf_error:
                state = "failed"
                error = pdf_error
            integrity_error = (
                evidence._paperless_integrity_error()
                if evidence and state == "archived"
                else False
            )
            if integrity_error:
                state = "unavailable"
                error = integrity_error
            statement.bank_evidence_archive_state = state
            statement.bank_evidence_archive_error = error

    @api.depends("accepted_evidence_id.paperless_archive_state")
    def _compute_bank_evidence_match_ids(self):
        for statement in self:
            evidence = statement.accepted_evidence_id.sudo()
            matches = self.env["usl.document"]
            if (
                evidence.paperless_archive_state == "failed"
                and statement._may_choose_bank_evidence()
            ):
                # Without the file, the document of the statement can get it.
                matches = (
                    evidence._documents_with_same_file()
                    or evidence._linked_documents().filtered(
                        lambda item, company=statement.company_id: item.company_id
                        in (company, item.company_id.browse()),
                    )
                ).with_env(self.env)._filtered_access("read")
            statement.bank_evidence_match_ids = matches.ids

    def _may_choose_bank_evidence(self):
        """Say if this person can give a document to this statement."""
        self.ensure_one()
        return is_accounting_operator(self.env.user) and self.has_access("write")

    def _additional_bank_review_blockers(self):
        self.ensure_one()
        blockers = super()._additional_bank_review_blockers()
        evidence = self.accepted_evidence_id
        if not evidence:
            return blockers
        integrity_error = evidence._paperless_integrity_error()
        if integrity_error:
            blockers.append(integrity_error)
        return blockers

    def _bank_evidence_snapshot_values(self):
        self.ensure_one()
        values = super()._bank_evidence_snapshot_values()
        values["paperless_document_id"] = (
            self.accepted_evidence_id.paperless_document_id.id
        )
        return values

    def action_archive_bank_evidence(self):
        self.ensure_one()
        self._assert_account_user()
        evidence = self.accepted_evidence_id
        if not evidence:
            raise UserError(_("Accept the official statement before saving it in Documents."))
        if evidence.paperless_archive_state != "processing":
            # The queue goes on with the rights of the person who asks now.
            evidence.sudo().paperless_requested_by_id = self.env.user
        evidence._process_bank_evidence_archive()
        self.invalidate_recordset()
        if evidence.paperless_archive_state == "failed":
            return self._bank_review_notification(
                evidence.paperless_archive_error
                or _(
                    "Documents could not save the official PDF. Try again; if the "
                    "problem continues, replace the PDF with the original from the bank.",
                ),
                "danger",
            )
        if evidence.paperless_archive_state == "archived":
            return self._bank_review_notification(
                _("The official statement is saved in Documents and its exact version is verified."),
                "success",
            )
        return self._bank_review_notification(
            _(
                "The official statement was sent to Documents. Certification becomes "
                "available after the exact saved version is verified.",
            ),
            "info",
        )

    def action_open_evidence(self):
        self.ensure_one()
        evidence = self.accepted_evidence_id
        if not evidence:
            return super().action_open_evidence()
        integrity_error = evidence._paperless_integrity_error()
        if integrity_error:
            raise UserError(integrity_error)
        document = evidence.paperless_document_id
        document.check_access("read")
        # The action definition itself is system metadata. Evidence access was
        # already checked on the governed Documents record above.
        action = (
            self.env.ref("usl_documents.action_documents_workspace").sudo().read()[0]
        )
        action["params"] = {
            "res_model": self._name,
            "res_id": self.id,
            "record_name": self.display_name,
            "linked_filter": True,
            "initial_document_id": document.id,
            "initial_version_id": evidence.paperless_version,
        }
        return action


class AccountBankIngestionFile(models.Model):
    _inherit = "account.bank.ingestion.file"

    paperless_archive_state = fields.Selection(
        [
            ("not_requested", "Not sent"),
            ("pending", "Waiting for archive"),
            ("processing", "Archiving"),
            ("archived", "Archived"),
            ("failed", "Archive failed"),
        ],
        default="not_requested",
        required=True,
        copy=False,
        readonly=True,
    )
    paperless_operation_id = fields.Many2one(
        "usl.document.operation",
        copy=False,
        readonly=True,
        check_company=True,
        ondelete="set null",
    )
    paperless_document_id = fields.Many2one(
        "usl.document",
        copy=False,
        readonly=True,
        check_company=True,
        ondelete="set null",
    )
    paperless_archive_error = fields.Char(copy=False, readonly=True)
    paperless_requested_by_id = fields.Many2one(
        "res.users",
        copy=False,
        readonly=True,
    )
    paperless_archived_at = fields.Datetime(copy=False, readonly=True)

    def _bank_evidence_accepted(self):
        result = super()._bank_evidence_accepted()
        self.sudo().write(
            {
                "paperless_archive_state": "pending",
                "paperless_operation_id": False,
                "paperless_archive_error": False,
                "paperless_requested_by_id": self.env.user.id,
                "paperless_archived_at": False,
                "paperless_version": False,
            },
        )
        return result

    @api.model
    def _cron_archive_accepted_bank_evidence(self, limit=10):
        files = self.sudo().search(
            [
                ("classification", "=", "pdf"),
                ("evidence_status", "=", "accepted"),
                ("paperless_archive_state", "in", ("pending", "processing")),
            ],
            order="id",
            limit=limit,
        )
        for source_file in files:
            try:
                with self.env.cr.savepoint():
                    source_file._process_bank_evidence_archive()
            except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY:
                # Another transaction has this statement now: the next run asks.
                _logger.info("Bank statement file %s is busy", source_file.id)
            except Exception as error:  # noqa: BLE001 - isolate each statement
                _logger.warning(
                    "Bank statement file %s stopped", source_file.id, exc_info=True,
                )
                source_file._fail_bank_evidence(error)

    def _process_bank_evidence_archive(self):
        for source_file in self:
            source_file = source_file.with_context(  # noqa: PLW2901
                **{STATEMENT_COMPANY: source_file.sudo().company_id.id},
            )
            self.env.cr.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                [f"account.bank.ingestion.file.archive:{source_file.id}"],
            )
            source_file.invalidate_recordset()
            if not source_file._paperless_integrity_error():
                continue
            if source_file.paperless_archive_state == "failed":
                source_file.sudo().write(
                    {
                        "paperless_archive_state": "pending",
                        "paperless_operation_id": False,
                        "paperless_archive_error": False,
                    },
                )
            try:
                with self.env.cr.savepoint():
                    source_file._archive_or_reconcile_bank_evidence()
            except (PaperlessError, AccessError, LockError) as error:
                source_file._fail_bank_evidence(error)
            except UserError as error:
                source_file.sudo().write(
                    {
                        "paperless_archive_state": "failed",
                        "paperless_archive_error": str(error),
                    },
                )
        return True

    def _archive_or_reconcile_bank_evidence(self):
        self.ensure_one()
        pdf_error = self._pdf_integrity_error(self._content())
        if pdf_error:
            self.sudo().write(
                {
                    "paperless_archive_state": "failed",
                    "paperless_archive_error": pdf_error,
                },
            )
            return None
        if self.paperless_archive_state == "processing":
            return self._reconcile_bank_evidence_operation()
        statement = self.statement_id
        if not statement or statement.accepted_evidence_id != self:
            return None
        exact_link = self._exact_linked_evidence()
        if exact_link:
            if not self._link_decides(exact_link.document_id):
                self._fail_bank_evidence()
                return None
            competing_links = self.env["usl.document.link"].sudo().search(
                [
                    ("res_model", "=", statement._name),
                    ("res_id", "=", statement.id),
                    ("active", "=", True),
                    ("id", "!=", exact_link.id),
                ],
            )
            if competing_links:
                competing_links.sudo().write({"active": False})
                statement.message_post(
                    body=_(
                        "Documents evidence repaired: the exact official statement "
                        "version was retained and %(count)s conflicting link(s) were "
                        "deactivated without deleting their documents.",
                        count=len(competing_links),
                    ),
                )
            self._pin_paperless_version(exact_link.document_id)
            return None
        upload = self._upload_to_follow()
        if upload:
            self.sudo().write(
                {
                    "paperless_archive_state": "processing",
                    "paperless_operation_id": upload.id,
                },
            )
            return self._reconcile_bank_evidence_operation()
        content_base64 = base64.b64encode(self._content()).decode()
        existing_link = (
            self.env["usl.document.link"]
            .sudo()
            .search(
                [
                    ("res_model", "=", statement._name),
                    ("res_id", "=", statement.id),
                    ("active", "=", True),
                ],
                order="id",
                limit=1,
            )
        )
        if not existing_link and not self._paperless_banking_tags():
            raise UserError(
                _(
                    "Documents has no Banking classification. Synchronize "
                    "its Paperless catalogs before retrying the archive.",
                ),
            )
        matches = self._documents_with_same_file()
        usable = matches.filtered(self._may_use_document)
        linked = existing_link.document_id
        if linked:
            allowed = (
                self._link_decides(linked)
                if linked._version_with_checksum(self.sha256)
                else self._may_use_document(linked, change=True)
            )
        else:
            allowed = usable or not matches
        if not allowed:
            self._fail_bank_evidence()
            return None
        try:
            if existing_link:
                result = linked.upload_new_version(
                    self.filename,
                    content_base64,
                    self.mimetype or "application/pdf",
                    version_label=_(
                        "Bank statement %(period)s",
                        period=self.period_end,
                    ),
                )
            else:
                required_tags = (
                    self._paperless_banking_tags()
                    | self._paperless_bank_statement_tag(ensure=True)
                )
                result = (
                    self.env["usl.document"]
                    .sudo()
                    .with_context(usl_documents_reuse_only=tuple(usable.ids))
                    .upload_from_odoo(
                        self.filename,
                        content_base64,
                        self.mimetype or "application/pdf",
                        company_id=self.company_id.id,
                        confidentiality="accounting",
                        source="odoo_attachment",
                        tag_ids=required_tags.ids,
                    )
                )
        except (PaperlessError, AccessError, UserError) as error:
            self._fail_bank_evidence(error)
            return None
        operation = (
            self.env["usl.document.operation"].sudo().browse(result.get("operation_id"))
        )
        operation.write(
            {
                "bank_evidence_file_id": self.id,
                "bank_evidence_requested_by_id": self._person_who_asks().id,
                "accounting_evidence": True,
            },
        )
        document = self.env["usl.document"].sudo().browse(result.get("document_id"))
        if result.get("state") == "duplicate" and not document:
            raise UserError(self._ask_administrator_message())
        self.sudo().write(
            {
                "paperless_archive_state": (
                    "archived"
                    if result.get("state") == "duplicate" and document
                    else "processing"
                ),
                "paperless_operation_id": operation.id,
                "paperless_document_id": document.id,
                "paperless_archive_error": False,
            },
        )
        if document:
            self._pin_paperless_version(document)
        return None

    def _exact_linked_evidence(self):
        """Return the sole linked document version matching the retained PDF."""
        self.ensure_one()
        links = self.env["usl.document.link"].sudo().search(
            [
                ("res_model", "=", self.statement_id._name),
                ("res_id", "=", self.statement_id.id),
                ("active", "=", True),
            ],
        )
        exact_links = links.filtered(
            lambda link: any(
                version.paperless_version_id == link.version_id
                and version.checksum == self.sha256
                for version in link.document_id.version_ids
            ),
        )
        if len(exact_links) > 1:
            raise UserError(
                _(
                    "Several Documents records are linked to this statement with "
                    "the exact official PDF. A Documents administrator must choose "
                    "one before retrying.",
                ),
            )
        return exact_links

    def _reconcile_bank_evidence_operation(self):
        self.ensure_one()
        operation = self.paperless_operation_id.sudo()
        if operation and operation.state == "processing":
            operation.poll()
        if operation.state in ("failed", "duplicate"):
            self._fail_bank_evidence(f"see upload {operation.id}")
            return
        if operation.state in ("pending", "uploading", "processing"):
            # Also for a new version: its document has the file only afterwards.
            return
        document = (
            operation.document_id
            or operation.target_document_id
            or self.paperless_document_id
        )
        if not document:
            raise UserError(
                _(
                    "Documents does not follow this upload any more. Choose "
                    "Retry Documents to send the official statement again.",
                ),
            )
        if not self._may_use_document(
            document, operation, change=bool(operation.target_document_id),
        ):
            self._fail_bank_evidence()
            return
        self._pin_paperless_version(document)

    def _documents_with_same_file(self):
        """Return each document with this file, also in Trash. Elevated search."""
        self.ensure_one()
        return self.env["usl.document"]._find_same_content(
            self.sha256,
            self.company_id,
            states=("available", "permission_error", "trashed"),
        )

    def _linked_documents(self):
        """Return the documents that the statement has now. Elevated search."""
        self.ensure_one()
        return self.env["usl.document.link"].sudo().search(
            [
                ("res_model", "=", self.statement_id._name),
                ("res_id", "=", self.statement_id.id),
                ("active", "=", True),
            ],
        ).document_id

    def _upload_to_follow(self):
        """Return the upload of this file that a retry goes on with.

        Paperless can have the file already when an upload ends badly for the
        statement, so a retry asks for that upload before it sends another one.
        """
        self.ensure_one()
        uploads = self.env["usl.document.operation"].sudo().search(
            [
                ("bank_evidence_file_id", "=", self.id),
                ("checksum", "=", self.sha256),
            ],
            order="id desc",
        )
        linked = self._linked_documents()
        last = uploads[:1]
        if last.state == "failed" and last.paperless_task_id:
            last.write(
                {"state": "processing", "processing_started_at": last.create_date},
            )
            last.poll()
            last.acknowledged = last.state in ("failed", "duplicate")
        for upload in uploads.filtered(
            lambda item: item.state in ("processing", "archived"),
        ):
            document = upload.document_id or upload.target_document_id
            if linked and document != linked:
                continue
            if upload.state == "processing" or (
                document.availability_state in ("available", "permission_error")
                and document._version_with_checksum(self.sha256)
                and self._may_use_document(
                    document, upload, change=bool(upload.target_document_id),
                )
            ):
                return upload
        return uploads.browse()

    def _person_who_asks(self):
        """Return the person whose rights count for this file, if there is one.

        That is the last one who sent the statement, or who follows the bank
        account. The queue itself is not a person.
        """
        self.ensure_one()
        source = self.sudo()
        return (
            source.paperless_requested_by_id
            | source.ingestion_id.config_id.responsible_user_id
        ).filtered(lambda user: user.active and user.id != SUPERUSER_ID)[:1]

    def _may_use_document(self, document, upload=None, *, change=False):
        """Say if this document can support the statement without a decision.

        Each path asks this one question: the first send, the queues, the answer
        of Paperless, a retry, and a new version (``change``). The access that
        a person chose comes first, whatever the rights of the one who asks.

        The statement can use the document that one of its own uploads created,
        while it is accounting evidence. For another document, the person who
        asked must read it already, and must be able to change it when it gets a
        new version or the level of accounting evidence. An ``upload`` keeps the
        person who asked for it. Without a person, an administrator decides.
        """
        self.ensure_one()
        document = document.sudo()
        if not document._open_to_bank_statement(self.company_id):
            return False
        evidence = document._is_accounting_evidence()
        if evidence and self.env["usl.document.operation"].sudo().search_count(
            [
                ("bank_evidence_file_id.statement_id", "=", self.statement_id.id),
                ("created_document", "=", True),
                ("document_id", "=", document.id),
            ],
            limit=1,
        ):
            self._lock_document(document)
            return True
        person = (
            upload.sudo().bank_evidence_requested_by_id.filtered("active")
            if upload
            else self._person_who_asks()
        )
        if not person:
            return False
        readable = document._readable_by(person, self.company_id)
        allowed = bool(readable) and (
            bool(evidence and not change) or readable.has_access("write")
        )
        if allowed:
            self._lock_document(document)
        return allowed

    def _link_decides(self, document):
        """Say if the link to this document is enough to use it.

        A person who can change the document made the link, and that is their
        decision. It ends when the statement used the document already and
        someone gave it another level since then: the rights decide again. An
        access that a person chose comes first here too.
        """
        self.ensure_one()
        document = document.sudo()
        if not document._open_to_bank_statement(self.company_id):
            return False
        if document._is_accounting_evidence() or not self.sudo().search_count(
            [
                ("statement_id", "=", self.statement_id.id),
                ("paperless_document_id", "=", document.id),
            ],
            limit=1,
        ):
            self._lock_document(document)
            return True
        return self._may_use_document(document, change=True)

    @api.model
    def _lock_document(self, document):
        """Keep the decision about this document valid until the transaction ends.

        A change that another transaction made since our snapshot, or makes now,
        refuses the lock. Then nothing is written, and a later try decides again.
        """
        try:
            with self.env.cr.savepoint():
                document.lock_for_update(allow_referencing=True)
        except SerializationFailure as error:
            raise LockError(self._ask_administrator_message()) from error

    @api.model
    def _ask_administrator_message(self):
        """Say what to do. The text is the same for each cause."""
        return _(
            "Documents cannot store this official statement now. Try again in a few "
            "minutes. If it does not work, ask a Documents administrator to open this "
            "bank statement.",
        )

    def _fail_bank_evidence(self, cause="needs a decision of an administrator"):
        """End the archive of this file; only the log gives the cause."""
        _logger.warning("Bank statement file %s is not archived: %s", self.id, cause)
        self.sudo().write(
            {
                "paperless_archive_state": "failed",
                "paperless_archive_error": self._ask_administrator_message(),
            },
        )
        # The statement shows the problem and the way on. Without a record of
        # its own, a held upload would wait for ever in Documents.
        self.env["usl.document.operation"].sudo().search(
            [
                ("bank_evidence_file_id", "=", self.id),
                ("state", "=", "duplicate"),
                ("acknowledged", "=", False),
            ],
        ).write({"acknowledged": True, "acknowledged_at": fields.Datetime.now()})

    def _paperless_version_record(self):
        self.ensure_one()
        document = self.paperless_document_id.sudo()
        if not document or not self.paperless_version:
            return self.env["usl.document.version"]
        version = document.version_ids.filtered(
            lambda item: (
                item.paperless_version_id == self.paperless_version
                and item.checksum == self.sha256
            ),
        )[:1]
        # Return the matching cache row in the caller's environment. The checksum
        # comparison may use elevated rights, but preview/download must still apply
        # the accountant's Documents record rules.
        return self.env["usl.document.version"].browse(version.id)

    def _paperless_integrity_error(self):
        self.ensure_one()
        pdf_error = self._pdf_integrity_error(self._content())
        if pdf_error:
            return pdf_error
        if self.paperless_archive_state == "failed":
            return self.paperless_archive_error or _(
                "Documents could not save the official PDF. Try again; if the "
                "problem continues, replace the PDF with the original from the bank.",
            )
        if self.paperless_archive_state == "not_requested":
            return _(
                "The official PDF has been received but is not yet saved in Documents. "
                "Choose Save in Documents.",
            )
        if self.paperless_archive_state in ("pending", "processing"):
            return _(
                "Documents is saving and verifying the official PDF. Wait for this "
                "check to finish before certification.",
            )
        document = self.paperless_document_id.sudo()
        if not document or not self.paperless_version or not self._paperless_version_record():
            return _(
                "Documents has not verified a version with the exact official "
                "statement checksum.",
            )
        if document.company_id != self.company_id:
            return _("The Documents record belongs to a different company.")
        if (
            document.confidentiality != "accounting"
            or not document.accounting_evidence
            or document.review_state != "reviewed"
        ):
            return _(
                "Classify and review the original in Documents as accounting evidence "
                "before certification.",
            )
        if not document.retention_hold:
            return _(
                "Apply the accounting evidence retention hold before certification.",
            )
        if document.availability_state != "available":
            return _(
                "Restore the original in Documents before certification.",
            )
        if document.permission_sync_state != "synchronized":
            return _(
                "Synchronize access to the original in Documents before "
                "certification.",
            )
        banking_tags = self._paperless_banking_tags()
        if not banking_tags:
            return _(
                "Configure the Documents Banking classification before certification.",
            )
        statement_tag = self._paperless_bank_statement_tag()
        if not statement_tag:
            return _(
                "Documents has no Bank statement classification. Synchronize its "
                "Paperless catalogs before certification.",
            )
        if (banking_tags | statement_tag) - document.tag_ids:
            return _(
                "Apply the Banking and Bank statement tags to the original in "
                "Documents before certification.",
            )
        link = self.env["usl.document.link"].sudo().search(
            [
                ("document_id", "=", document.id),
                ("res_model", "=", self.statement_id._name),
                ("res_id", "=", self.statement_id.id),
                ("active", "=", True),
            ],
            limit=1,
        )
        if not link or link.version_id != self.paperless_version:
            return _(
                "The exact Documents version is not linked to this bank statement.",
            )
        return False

    def _paperless_banking_tags(self):
        """Return the Paperless-owned metadata behind the Banking workspace."""
        self.ensure_one()
        banking_view = (
            self.env["usl.document.smart.view"]
            .sudo()
            .search(
                [
                    ("key", "=", "banking"),
                    ("active", "=", True),
                ],
                limit=1,
            )
        )
        return banking_view.tag_ids.filtered("active")

    def _paperless_bank_statement_tag(self, *, ensure=False):
        """Return the specific statement tag, creating it in Paperless when needed."""
        self.ensure_one()
        tag = (
            self.env["usl.paperless.tag"]
            .sudo()
            .search(
                [
                    ("name", "=ilike", BANK_STATEMENT_TAG_NAME),
                    ("active", "=", True),
                ],
                limit=1,
            )
        )
        if not tag and ensure:
            tag = self.env["usl.document"]._ensure_context_tag(
                BANK_STATEMENT_TAG_NAME,
            )
        return tag

    def _pin_paperless_version(self, document):
        self.ensure_one()
        document = document.sudo()
        version = document.version_ids.filtered(
            lambda item: item.checksum == self.sha256,
        )[:1]
        if not version:
            raise UserError(
                _(
                    "Documents did not return a file version matching the exact "
                    "official statement checksum.",
                ),
            )
        Link = self.env["usl.document.link"].sudo()
        links = Link.search(
            [
                ("res_model", "=", self.statement_id._name),
                ("res_id", "=", self.statement_id.id),
                ("active", "=", True),
            ],
        )
        if links and any(link.document_id != document for link in links):
            raise UserError(
                _(
                    "This statement is already linked to another Documents "
                    "record. A Documents administrator must resolve it.",
                ),
            )
        policy_values = {}
        if document.company_id != self.company_id:
            policy_values["company_id"] = self.company_id.id
        if document.confidentiality != "accounting":
            policy_values["confidentiality"] = "accounting"
        if not document.accounting_evidence:
            policy_values["accounting_evidence"] = True
        if not document.retention_hold:
            policy_values["retention_hold"] = True
        if document.review_state != "reviewed":
            policy_values["review_state"] = "reviewed"
        if policy_values:
            document.with_context(usl_documents_policy_write=True).write(policy_values)
        banking_tags = self._paperless_banking_tags()
        if not banking_tags:
            raise UserError(
                _(
                    "Documents has no Banking classification. Synchronize its "
                    "Paperless catalogs before retrying the archive.",
                ),
            )
        required_tags = banking_tags | self._paperless_bank_statement_tag(ensure=True)
        if required_tags - document.tag_ids:
            document.with_user(self.env.ref("base.user_root")).update_archive_metadata(
                {"tag_ids": (document.tag_ids | required_tags).ids},
            )
            document.invalidate_recordset(["tag_ids"])
        if links:
            links.write({"version_id": version.paperless_version_id})
        else:
            Link.create(
                {
                    "document_id": document.id,
                    "res_model": self.statement_id._name,
                    "res_id": self.statement_id.id,
                    "record_name": self.statement_id.display_name,
                    "company_id": self.company_id.id,
                    "linked_by_id": (
                        self.paperless_requested_by_id
                        or self.ingestion_id.config_id.responsible_user_id
                    ).id,
                    "version_id": version.paperless_version_id,
                },
            )
        document.with_user(self.env.ref("base.user_root")).action_sync_permissions()
        document.invalidate_recordset(["permission_sync_state"])
        if document.permission_sync_state != "synchronized":
            raise UserError(
                _(
                    "Documents stored the original but could not synchronize its "
                    "accounting access.",
                ),
            )
        self.sudo().write(
            {
                "paperless_archive_state": "archived",
                "paperless_document_id": document.id,
                "paperless_version": version.paperless_version_id,
                "paperless_archive_error": False,
                "paperless_archived_at": fields.Datetime.now(),
            },
        )


class AccountBankStatementCertification(models.Model):
    _inherit = "account.bank.statement.certification"

    paperless_document_id = fields.Many2one(
        "usl.document",
        readonly=True,
        check_company=True,
        ondelete="restrict",
    )


class UslDocumentOperation(models.Model):
    _inherit = "usl.document.operation"

    # The statement can stop to follow an upload, and the queue of Documents goes
    # on with it. So the upload itself keeps the file and the person.
    bank_evidence_file_id = fields.Many2one(
        "account.bank.ingestion.file",
        string="Official statement file",
        readonly=True,
        index="btree_not_null",
        ondelete="cascade",
    )
    bank_evidence_requested_by_id = fields.Many2one(
        "res.users",
        string="Official statement sent by",
        readonly=True,
    )

    def _poll_succeeded_task(self, task):
        return super(
            UslDocumentOperation, self._for_bank_statement(),
        )._poll_succeeded_task(task)

    def _poll_failed_task(self, task):
        return super(
            UslDocumentOperation, self._for_bank_statement(),
        )._poll_failed_task(task)

    def _for_bank_statement(self):
        """Name the statement company when this is the upload of a statement."""
        source_file = self.sudo().bank_evidence_file_id
        if not source_file:
            return self
        return self.with_context(**{STATEMENT_COMPANY: source_file.company_id.id})

    def _adopt_synchronized_document(self, document):
        """Give the level of the statement only when nobody chose another one.

        The synchronization gives one level only, so another one is a choice,
        also from before Documents recorded the choices.
        """
        source_file = self.sudo().bank_evidence_file_id
        if not source_file:
            return super()._adopt_synchronized_document(document)
        document = document.sudo()
        source_file._lock_document(document)
        if not document._open_to_bank_statement(source_file.company_id):
            return False
        if document._is_accounting_evidence():
            return True
        if (
            document.confidentiality != "internal"
            or document.accounting_evidence
            or document.access_scope != "company"
        ):
            return False
        document.with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "accounting", "accounting_evidence": True},
        )
        return True


class UslDocument(models.Model):
    _inherit = "usl.document"

    def _is_accounting_evidence(self):
        self.ensure_one()
        return self.accounting_evidence and self.confidentiality == "accounting"

    def _open_to_bank_statement(self, company):
        """Say if the archive of a statement of this company can change the access.

        It never replaces the access that a person chose, whatever the rights of
        the one who sends the statement. Only ``action_use_for_bank_statement``
        does that. A document of another company stays as it is.
        """
        self.ensure_one()
        return self.company_id in (company, self.company_id.browse()) and (
            not self.access_chosen or bool(self._is_accounting_evidence())
        )

    def write(self, vals):
        """Refuse each new access that the archive of a statement must not give.

        All paths end here, so a path that did not ask before cannot pass.
        """
        company = self.env["res.company"].browse(
            self.env.context.get(STATEMENT_COMPANY),
        )
        if (
            company
            and {
                "company_id", "confidentiality", "accounting_evidence",
                "access_scope", "permitted_user_ids",
            }.intersection(vals)
            and not all(
                document._open_to_bank_statement(company) for document in self.sudo()
            )
        ):
            raise AccessError(
                self.env["account.bank.ingestion.file"]._ask_administrator_message(),
            )
        return super().write(vals)

    def _upload_can_reuse(self, document, operation, archive_context, source_record):
        """Apply the rule of the statement when the upload is one of a statement.

        The queue makes that upload, and it can read each document. So the
        rights of the person who asked for the archive count here too.
        """
        usable = super()._upload_can_reuse(
            document, operation, archive_context, source_record,
        )
        source_file = operation.sudo().bank_evidence_file_id if operation else False
        if not usable or not source_file:
            return usable
        return source_file._may_use_document(document, operation)

    def action_use_for_bank_statement(self):
        """Make this document the evidence of the failed statement.

        This is the decision of an administrator: it gives the level itself, and
        the archive of the statement then finds accounting evidence. As for each
        choice of evidence, the other links of the statement are deactivated.
        Paperless gets the readers only when the statement can use the document.
        """
        self.ensure_one()
        self._require_manager()
        statement = self.env["account.bank.statement"].browse(
            int(self.env.context.get("bank_statement_id") or 0),
        ).exists()
        statement._assert_account_user()
        statement.check_access("write")
        gone = _(
            "This document does not contain the official statement any more. "
            "Open the bank statement again.",
        )
        if not statement or self not in statement.bank_evidence_match_ids:
            raise UserError(gone)
        if not self._is_accounting_evidence():
            self.write({"confidentiality": "accounting", "accounting_evidence": True})
        evidence = statement.accepted_evidence_id.sudo()
        evidence.paperless_requested_by_id = self.env.user
        version = self._version_with_checksum(evidence.sha256)
        try:
            with self.env.cr.savepoint():
                self.with_context(usl_documents_defer_access_sync=True).link_to_record(
                    statement._name,
                    statement.id,
                    version_id=version.paperless_version_id,
                    policy_role="evidence",
                    policy_reason="managed_bank_statement_evidence",
                )
        except UniqueViolation as error:
            # Another click made the link a moment ago.
            raise UserError(gone) from error
        others = self.env["usl.document.link"].sudo().search(
            [
                ("res_model", "=", statement._name),
                ("res_id", "=", statement.id),
                ("active", "=", True),
                ("document_id", "!=", self.id),
            ],
        )
        if others:
            others.with_context(usl_documents_defer_access_sync=True).write(
                {"active": False},
            )
            statement.message_post(
                body=_(
                    "An administrator chose the document of the official statement. "
                    "%(count)s other link(s) were deactivated without deleting "
                    "their documents.",
                    count=len(others),
                ),
            )
        evidence._process_bank_evidence_archive()
        if evidence.paperless_archive_state not in ("processing", "archived"):
            raise UserError(
                evidence.paperless_archive_error or evidence._ask_administrator_message(),
            )
        (self.sudo() | others.document_id)._recompute_linked_record_access(
            sync_permissions=True,
        )
        return {"type": "ir.actions.client", "tag": "soft_reload"}


class UslDocumentLink(models.Model):
    _inherit = "usl.document.link"

    @api.model
    def _allowed_models(self):
        return super()._allowed_models() | {"account.bank.statement"}
