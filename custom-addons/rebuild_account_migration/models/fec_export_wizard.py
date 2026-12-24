import csv
import io
import re

from odoo import Command, api, fields, models
from odoo.exceptions import UserError


class L10nFrFecExportWizard(models.TransientModel):
    _inherit = "l10n_fr.fec.export.wizard"

    _fec_account_number_pattern = re.compile(r"^\d{3}")

    rebuild_closing_company_id = fields.Many2one(
        "res.company", string="Closing Company", readonly=True,
    )
    # Company of the click and its selected branches, active company first.
    # Only Generate writes it. No default: Odoo would also write it on the
    # dialogs opened before the upgrade that adds this column.
    rebuild_export_company_ids = fields.Json("Exported Companies", readonly=True)
    rebuild_can_generate_official_fec = fields.Boolean(
        compute="_compute_rebuild_can_generate_official_fec",
    )

    rebuild_period_entry_count = fields.Integer(
        "Entries in the selected period", compute="_compute_rebuild_entry_counts",
    )
    rebuild_included_entry_count = fields.Integer(
        "Entries to export", compute="_compute_rebuild_entry_counts",
    )
    rebuild_empty_entry_count = fields.Integer(
        "Entries omitted", compute="_compute_rebuild_entry_counts",
    )

    @api.depends("date_from", "date_to", "excluded_journal_ids", "export_type", "test_file", "rebuild_closing_company_id")
    @api.depends_context("company", "uid")
    def _compute_rebuild_entry_counts(self):
        for record in self:
            total = included = 0
            if record.date_from and record.date_to:
                wizard = record
                if record.rebuild_closing_company_id:
                    wizard = record.with_context(allowed_company_ids=record.rebuild_closing_company_id.ids)
                if not wizard.test_file or not wizard._rebuild_can_generate_official_fec():
                    # Saving clears these options, so the file ignores them too.
                    wizard = wizard.new({
                        **{name: wizard[name] for name in ("date_from", "date_to", "test_file")},
                        "export_type": "official", "excluded_journal_ids": [Command.clear()],
                    })
                dates = [("date", ">=", wizard.date_from), ("date", "<=", wizard.date_to)]
                moves = [("company_id", "in", wizard.env.company._accessible_branches().ids), *dates]
                if wizard.export_type == "official":
                    moves.append(("state", "=", "posted"))
                if wizard.excluded_journal_ids:
                    moves.append(("journal_id", "not in", wizard.excluded_journal_ids.ids))
                total = wizard.env["account.move"].search_count(moves)
                [(included,)] = wizard.env["account.move.line"]._read_group(
                    wizard._get_base_domain() + dates, aggregates=["move_id:count_distinct"],
                )
            record.rebuild_period_entry_count = total
            record.rebuild_included_entry_count = included
            record.rebuild_empty_entry_count = total - included

    def _rebuild_can_generate_official_fec(self):
        return self.env.user.has_group("account.group_account_manager")

    @api.depends_context("uid")
    def _compute_rebuild_can_generate_official_fec(self):
        allowed = self._rebuild_can_generate_official_fec()
        for wizard in self:
            wizard.rebuild_can_generate_official_fec = allowed

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        fiscal_dates = self.env.company.compute_fiscalyear_dates(
            fields.Date.context_today(self),
        )
        fiscal_start = fiscal_dates["date_from"]
        fiscal_end = fiscal_dates["date_to"]
        if "date_from" in fields_list and not values.get("date_from"):
            values["date_from"] = fiscal_start
        if "date_to" in fields_list and not values.get("date_to"):
            values["date_to"] = fiscal_end
        if not self._rebuild_can_generate_official_fec():
            values["test_file"] = True
            values["export_type"] = "official"
        return values

    @api.model_create_multi
    def create(self, vals_list):
        if not self._rebuild_can_generate_official_fec():
            for values in vals_list:
                values["test_file"] = True
                values["export_type"] = "official"
                values["excluded_journal_ids"] = [Command.clear()]
        else:
            for values in vals_list:
                if values.get("test_file") is False:
                    values["export_type"] = "official"
                    values["excluded_journal_ids"] = [Command.clear()]
        return super().create(vals_list)

    def write(self, vals):
        if not self._rebuild_can_generate_official_fec():
            if vals.get("test_file") is False:
                raise UserError(
                    self.env._(
                        "Only Accounting Managers can generate a final FEC "
                        "that may update lock dates.",
                    ),
                )
            vals = dict(vals)
            vals["test_file"] = True
            vals["export_type"] = "official"
            vals["excluded_journal_ids"] = [Command.clear()]
        elif vals.get("test_file") is False:
            vals = dict(vals)
            vals["export_type"] = "official"
            vals["excluded_journal_ids"] = [Command.clear()]
        return super().write(vals)

    def generate_fec(self):
        for wizard in self:
            if (
                not wizard._rebuild_can_generate_official_fec()
                and (
                    not wizard.test_file
                    or wizard.export_type != "official"
                    or wizard.excluded_journal_ids
                )
            ):
                raise UserError(
                    self.env._(
                        "Accountant reviewers and finance operators must "
                        "generate a complete posted-entries FEC in test mode.",
                    ),
                )
            if (
                not wizard.test_file
                and (
                    wizard.export_type != "official"
                    or wizard.excluded_journal_ids
                )
            ):
                raise UserError(
                    self.env._(
                        "An official FEC must include all posted journals.",
                    ),
                )
        self.ensure_one()
        wizard = self._rebuild_closing_company_wizard()
        # Refuse before Odoo writes a lock date and before the download starts:
        # a failure while the file streams would reach the browser as a
        # truncated file that looks complete.
        wizard._rebuild_check_unaffected_earnings_account_code()
        result = super(L10nFrFecExportWizard, wizard).generate_fec()
        result["file_name"] = result["file_name"].removesuffix(".txt")
        return result

    @api.model
    def _rebuild_active_company_ids(self):
        return self.env.company._accessible_branches().ids

    def _rebuild_download_wizard(self):
        """This wizard in the companies recorded when Generate was selected.

        The browser downloads the file with a new request that does not say
        which company is active. Odoo would then export, and lock, the user's
        default company. ``env.company`` rechecks access to the recorded ones.
        """
        self.ensure_one()
        if not self.rebuild_export_company_ids:
            raise UserError(
                self.env._(
                    "The company to export is unknown. Open the FEC export "
                    "again and select Generate.",
                ),
            )
        return self.with_context(
            allowed_company_ids=self.rebuild_export_company_ids,
        )

    def _rebuild_closing_company_wizard(self):
        if self.rebuild_closing_company_id:
            # Download starts a new HTTP request. Native env.company rechecks
            # current company access before generating the file or updating a lock.
            return self.with_context(
                allowed_company_ids=self.rebuild_closing_company_id.ids,
            )
        return self

    def _rebuild_check_unaffected_earnings_account_code(self):
        """Refuse an unaffected-earnings account that has no code for the company.

        Odoo picks this account exactly as below and writes its code as the
        opening row's account number, which is ``False`` when the code is empty.
        The check does not wait for a non-zero prior-year result: the account
        is misconfigured either way.
        """
        company = self.env.company
        Account = self.env["account.account"]
        account = Account.search([
            *Account._check_company_domain(company),
            ("account_type", "=", "equity_unaffected"),
        ], order="code desc", limit=1)
        if account and not account.code:
            raise UserError(
                self._rebuild_unaffected_earnings_code_message(
                    account.name, company.display_name,
                ),
            )

    def _rebuild_unaffected_earnings_code_message(self, account, company):
        return self.env._(
            "The account \"%(account)s\" (Current Year Earnings) has "
            "no code for company %(company)s. Enter its code for this "
            "company before exporting the FEC.",
            account=account,
            company=company,
        )

    def _get_fec_stream(self):
        """Validate every row Odoo streams: 18 columns, a real account number."""
        self.ensure_one()
        messages = {
            "malformed": self.env._(
                "The FEC generator emitted a malformed row at line %(line)s.",
            ),
            "invalid": self.env._(
                "The FEC account number of entry %(entry)s is invalid "
                "(account label: %(label)s, line %(line)s). Correct the "
                "account configuration before exporting.",
            ),
        }
        # ``super()`` opens independent cursors while the file is streamed.
        # Resolve every value used by our wrapper before the HTTP request cursor
        # closes, then keep the iterator database-independent.
        return self._rebuild_validated_fec_stream(
            super()._get_fec_stream(), messages,
        )

    def _rebuild_validated_fec_stream(self, source_stream, messages):
        for line_number, chunk in enumerate(source_stream, start=1):
            parsed_rows = list(csv.reader(
                io.StringIO(chunk.decode("utf-8")), delimiter="|",
            ))
            if len(parsed_rows) != 1 or len(parsed_rows[0]) != 18:
                raise UserError(
                    messages["malformed"] % {"line": line_number},
                )
            row = parsed_rows[0]
            if line_number > 1 and not self._fec_account_number_pattern.match(
                row[4] or "",
            ):
                raise UserError(
                    messages["invalid"] % {
                        "entry": row[2], "label": row[5], "line": line_number,
                    },
                )
            yield chunk

    def create_fec_report_action(self):
        self.ensure_one()
        # Refuse here too, so the accountant gets Odoo's normal error dialog
        # with the wizard still open instead of a bare error page after the
        # browser has left the app. ``generate_fec`` repeats the check for the
        # download URL and the report workbench.
        self._rebuild_closing_company_wizard()._rebuild_check_unaffected_earnings_account_code()
        self.write({"rebuild_export_company_ids": self._rebuild_active_company_ids()})
        return {
            "type": "ir.actions.act_url",
            "url": f"/usl/accounting/fec/{self.id}",
            "target": "self",
        }
