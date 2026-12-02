"""Expense receipt copies retain the source email's native visibility."""

import json
import logging
from urllib.parse import urlencode

from odoo import Command, api, fields, models
from odoo.fields import Domain
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.binary import BinaryBytes

from ..tools.expense_receipt_email import MAX_SOURCE_BYTES, incidental_terms, receipt_email

_logger = logging.getLogger(__name__)
REPORT = "usl_accounting.expense_receipt_email"
# Only readable text can be an incidental terms page; images and PDFs are never parsed.
TEXT_MIMETYPES = ("text/html", "text/plain")
# Only the classification and the rendering below set the receipt file role.
# They pass this private object in the context. A request context comes from
# JSON, which cannot carry it, so a client cannot claim to be these paths.
RECEIPT_KIND_CONTEXT = "usl_receipt_kind_internal"
_RECEIPT_KIND_TOKEN = object()
RECEIPT_KIND_MIMETYPES = {"terms": TEXT_MIMETYPES, "rendered_email": ("application/pdf",)}


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    usl_receipt_kind = fields.Selection(
        [("terms", "Provider terms page"), ("rendered_email", "Rendered copy of the receipt email")],
        string="Receipt file role", readonly=True, copy=False,
        help="Set once, when the file reaches an expense: a provider's terms page, or the rendering of the receipt email. "
             "Neither is compared with other receipts by content; a terms page is never selected as the main receipt.",
    )

    # The role removes a file from duplicate detection and from the main
    # receipt choice, so a request cannot set, change or clear it. The two
    # internal paths set it once, on a new or unclassified file, and the role
    # stays on a file of its own kind.
    @api.constrains("usl_receipt_kind")
    def _check_receipt_kind_source(self):
        # Odoo runs this check for every create or write that names the field,
        # with any value, False included.
        if self.env.context.get(RECEIPT_KIND_CONTEXT) is not _RECEIPT_KIND_TOKEN:
            raise AccessError(self.env._("Only Odoo sets the receipt file role."))

    @api.constrains("usl_receipt_kind", "mimetype")
    def _check_receipt_kind_mimetype(self):
        for attachment in self.filtered("usl_receipt_kind"):
            if attachment.mimetype not in RECEIPT_KIND_MIMETYPES[attachment.usl_receipt_kind]:
                raise ValidationError(self.env._("The receipt file role does not match the file type."))

    def _set_attachment_data(self, get_data):
        # A native ``raw`` write stores its content here. A new content under a
        # kept role would leave a real receipt out of duplicate detection. The
        # same bytes, as a storage move writes them, stay allowed.
        if self.env.context.get(RECEIPT_KIND_CONTEXT) is not _RECEIPT_KIND_TOKEN:
            for attachment in self.filtered("usl_receipt_kind"):
                if self._compute_checksum(get_data(attachment)) != attachment.checksum:
                    raise AccessError(self.env._("A file with a receipt file role keeps its content."))
        return super()._set_attachment_data(get_data)

    @api.constrains("db_datas")
    def _check_receipt_kind_db_datas(self):
        # A direct database content write must match the stored checksum, as
        # the native ``raw`` path always writes both together.
        for attachment in self.filtered("usl_receipt_kind"):
            if attachment.db_datas and self._compute_checksum(attachment.db_datas) != attachment.checksum:
                raise AccessError(self.env._("A file with a receipt file role keeps its content."))


class HrExpense(models.Model):
    _inherit = "hr.expense"

    receipt_email_url = fields.Char(compute="_compute_receipt_email_url", string="Receipt email", readonly=True)

    def _receipt_email_info(self):
        self.ensure_one()
        if not self.id or not isinstance(self.id, int) or not self.has_access("read"):
            return None
        if self.company_id not in self.env.companies:
            return None
        source = self.split_expense_origin_id or self
        if source != self and (
            not source.has_access("read") or source.company_id != self.company_id
            or source.split_expense_origin_id != source
        ):
            return None
        messages = self.env["mail.message"].search([
            ("model", "=", self._name), ("res_id", "=", source.id), ("message_type", "=", "email"),
        ], order="id desc")
        found = [(message, info) for message in messages if message.has_access("read") and (info := receipt_email(message.body))]
        if not found or len({info["reference"] for _message, info in found}) != 1:
            return None
        message, info = found[0]
        return dict(info, message=message, source_attachments=messages.browse([item.id for item, _info in found]).attachment_ids)

    def _receipt_email_report_sources(self):
        expenses = self.exists()
        if len(expenses) != len(set(self.ids)):
            raise AccessError(self.env._("The receipt email is unavailable."))
        expenses.check_access("read")
        sources = []
        for expense in expenses:
            info = expense._receipt_email_info()
            if not info:
                raise UserError(self.env._("No single readable receipt email was identified. Open the original conversation or choose the matching receipt manually."))
            info["message"].check_access("read")
            sources.append(info)
        return sources


    def _receipt_email_identities(self):
        """Return {expense id: (provider, reference) or None} in a fixed number of queries.

        Only expenses that hold their own source email are judged; the members
        of a native split family read the original through `_receipt_email_info`.
        """
        result = dict.fromkeys(self.ids)
        expenses = self.filtered(
            lambda expense: isinstance(expense.id, int) and expense.id and expense.split_expense_origin_id in (expense, expense.browse())
        )._filtered_access("read")
        expenses = expenses.filtered(lambda expense: expense.company_id in expense.env.companies)
        if not expenses:
            return result
        messages = self.env["mail.message"].search([
            ("model", "=", self._name), ("res_id", "in", expenses.ids), ("message_type", "=", "email"),
        ], order="id desc")._filtered_access("read")
        found = {}
        for message in messages:
            if info := receipt_email(message.body):
                found.setdefault(message.res_id, []).append((message, info))
        for expense in expenses:
            items = found.get(expense.id)
            if not items or len({info["reference"] for _message, info in items}) != 1:
                continue
            main = expense.message_main_attachment_id
            if main and main.usl_receipt_kind != "terms" and main not in self.env["mail.message"].concat(*(message for message, _info in items)).attachment_ids:
                # A manual receipt correction remains authoritative.
                continue
            result[expense.id] = ("google_play", items[0][1]["reference"])
        return result

    def _receipt_email_identity(self):
        self.ensure_one()
        return self._receipt_email_identities()[self.id]

    def _classify_receipt_attachments(self, attachments):
        """Decide once, when a file reaches the expense, whether it is only a terms page.

        The decision is stored on the file. Duplicate detection and the list
        views never read file contents again, and images or PDFs are not parsed.
        """
        pending = attachments.filtered(
            lambda attachment: attachment.res_model == self._name and attachment.res_id in self.ids and not attachment.usl_receipt_kind
            and attachment.mimetype in TEXT_MIMETYPES and 0 < attachment.file_size <= MAX_SOURCE_BYTES
        )
        incidental = pending.browse()
        for attachment in pending:
            try:
                if incidental_terms(attachment.raw.content):
                    incidental |= attachment
            except (AccessError, OSError):
                # An unreadable file stays an ordinary, unclassified receipt file.
                continue
        if incidental:
            incidental.sudo().with_context(**{RECEIPT_KIND_CONTEXT: _RECEIPT_KIND_TOKEN}).write({"usl_receipt_kind": "terms"})

    @api.depends(
        "company_id", "employee_id", "message_ids.body", "message_ids.message_type", "message_ids.attachment_ids",
        "split_expense_origin_id", "split_expense_origin_id.company_id", "split_expense_origin_id.message_ids.body",
    )
    @api.depends_context("uid", "allowed_company_ids", "lang", "tz")
    def _compute_receipt_email_url(self):
        for expense in self:
            info = expense._receipt_email_info()
            context = {"allowed_company_ids": expense.env.companies.ids, "lang": expense.env.lang}
            if expense.env.context.get("tz"):
                context["tz"] = expense.env.context["tz"]
            expense.receipt_email_url = (
                f"/report/html/{REPORT}/{expense.id}?" + urlencode({"context": json.dumps(context)})
                if info else False
            )

    @api.depends("company_id", "employee_id", "attachment_ids.checksum", "message_main_attachment_id", "message_ids.body", "message_ids.attachment_ids", "split_expense_origin_id")
    @api.depends_context("uid", "allowed_company_ids")
    def _compute_same_receipt_expense_ids(self):
        # Replaces hr_expense.models.hr_expense.HrExpense._compute_same_receipt_expense_ids
        # without calling it: that one only compares attachment checksums and cannot
        # ignore a terms page or match the same provider reference. Lookups are
        # batched for the whole recordset, so the cost does not grow with the rows.
        self.same_receipt_expense_ids = [Command.clear()]
        expenses = self.filtered(lambda expense: isinstance(expense.id, int) and expense.id and not expense.split_expense_origin_id)
        if not expenses:
            return
        Expense = self.env["hr.expense"]
        visible = Expense._search([])
        candidates = expenses.attachment_ids | expenses.message_main_attachment_id
        readable = candidates.filtered("checksum")._filtered_access("read")
        attachments = {
            expense.id: (expense.attachment_ids | expense.message_main_attachment_id).filtered(
                lambda attachment: attachment in readable and not attachment.usl_receipt_kind
            ) for expense in expenses
        }
        checksums = {attachment.checksum for group in attachments.values() for attachment in group}
        grouped = dict(self.env["ir.attachment"]._read_group([
            ("res_model", "=", self._name), ("res_id", "in", visible), ("checksum", "in", list(checksums)),
        ], ["checksum"], ["res_id:array_agg"])) if checksums else {}
        # A source-message attachment can be the native main of an expense,
        # including a shared original. Keep byte-identity warnings symmetric.
        if checksums:
            peers_by_main = Expense.search([("message_main_attachment_id.checksum", "in", list(checksums))])
            readable_mains = peers_by_main.message_main_attachment_id._filtered_access("read")
            for peer in peers_by_main:
                if peer.message_main_attachment_id in readable_mains:
                    grouped.setdefault(peer.message_main_attachment_id.checksum, []).append(peer.id)
        identities = expenses._receipt_email_identities()
        references = {identity[1] for identity in identities.values() if identity}
        if references:
            messages = self.env["mail.message"].search(Domain.AND([
                [("model", "=", self._name), ("res_id", "in", visible), ("message_type", "=", "email")],
                Domain.OR([Domain("body", "ilike", reference) for reference in sorted(references)]),
            ]))
            known = set(identities)
            others = Expense.search([("id", "in", messages.mapped("res_id"))]).filtered(lambda peer: peer.id not in known)
            identities.update(others._receipt_email_identities())
        for expense in expenses:
            peers = {peer for attachment in attachments[expense.id] for peer in grouped.get(attachment.checksum, [])}
            identity = identities.get(expense.id)
            if identity:
                peers.update(peer for peer, other in identities.items() if other == identity)
            expense.same_receipt_expense_ids = [Command.set(sorted(peers - {expense.id}))]

    def _message_set_main_attachment_id(self, attachments, force=False, filter_xml=True):
        self._classify_receipt_attachments(attachments)
        if not force:
            attachments = attachments.filtered(lambda attachment: attachment.usl_receipt_kind != "terms")
        return super()._message_set_main_attachment_id(attachments, force=force, filter_xml=filter_xml)

    def _auto_receipt_email_copy(self, message):
        self.ensure_one()
        if (
            self.state not in {"draft", "submitted"} or self.message_main_attachment_id or self.split_expense_origin_id
            or message.message_type != "email" or message.model != self._name or message.res_id != self.id
            or not self.has_access("write") or not message.has_access("read") or not message.has_access("write")
        ):
            return
        info = self._receipt_email_info()
        if not info or info["message"] != message:
            return
        if self.env["usl.mail.pdf.retrieval"]._message_has_receipt(message):
            return
        # Do not replace a real receipt left without a main selection.
        if (self.attachment_ids - message.attachment_ids).filtered(lambda attachment: attachment.mimetype == "application/pdf" or (attachment.mimetype or "").startswith("image/")):
            return
        try:
            with self.env.cr.savepoint():
                content, output_format = self.env["ir.actions.report"]._render_qweb_pdf(REPORT, res_ids=self.ids)
                if output_format != "pdf" or not isinstance(content, bytes) or not content.startswith(b"%PDF-"):
                    _logger.info("Receipt email renderer returned no PDF; original email and files retained")
                    return
        except AccessError:
            raise
        except (UserError, OSError):
            _logger.info("Receipt email PDF rendering unavailable; original email and files retained")
            return
        attachment = self.env["ir.attachment"].with_context(**{RECEIPT_KIND_CONTEXT: _RECEIPT_KIND_TOKEN}).create({
            "name": self.env._("Receipt email.pdf"),
            "raw": BinaryBytes(content), "mimetype": "application/pdf", "type": "binary",
            "res_model": self._name, "res_id": self.id, "company_id": self.company_id.id,
            "usl_receipt_kind": "rendered_email",
            "public": False, "access_token": False,
            "description": self.env._("Rendered copy of the original receipt email, kept with the expense."),
        }).with_env(self.env)
        message.write({"attachment_ids": [Command.link(attachment.id)]})
        self._message_set_main_attachment_id(attachment)
        self.env["usl.mail.pdf.retrieval"]._supersede_for_expense(self)

    def _message_post_after_hook(self, message, msg_values):
        if len(self) == 1:
            self._auto_receipt_email_copy(message)
        return super()._message_post_after_hook(message, msg_values)
