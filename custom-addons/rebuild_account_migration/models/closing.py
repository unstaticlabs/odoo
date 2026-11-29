import calendar
import hashlib
import json

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.exceptions import AccessError, UserError
from odoo.tools import BinaryBytes, format_date

PROFIT_AND_LOSS_ACCOUNT_TYPES = (
    "income",
    "income_other",
    "expense",
    "expense_other",
    "expense_depreciation",
    "expense_direct_cost",
)

CLOSING_CONTROL_CATEGORIES = [
    ("accounting", "Accounting"),
    ("documents", "Documents"),
    ("reconciliation", "Reconciliation"),
    ("tax", "Tax and Declarations"),
    ("payroll", "Payroll"),
    ("assets", "Assets and Deferrals"),
    ("currency", "Currency"),
    ("analytic", "Analytics"),
    ("issues", "Issues"),
    ("reports", "Reports"),
    ("fec", "FEC"),
    ("locks", "Lock Dates"),
]

CLOSING_CONTROL_OWNERS = [
    ("accounting_manager", "Accounting Manager"),
    ("accountant_reviewer", "Accountant Reviewer"),
    ("finance_operator", "Finance Operator / Agent"),
]

CLOSING_CONTROL_IMPACT_POLICIES = [
    ("evaluator", "Dynamic — Use Evaluator Recommendation"),
    ("informational", "Informational — Does Not Affect Readiness"),
    ("advisory", "Advisory — Creates a Readiness Warning"),
    ("blocking", "Blocking — Prevents Readiness"),
]

CLOSING_CONTROL_DEFINITIONS = (
    ("accounting_completeness", "accounting", "Accounting completeness", "Checks for draft miscellaneous journal entries in the period.", "Unreviewed drafts can change the final ledger after the close.", "accounting_manager"),
    ("document_completeness", "documents", "Document completeness", "Checks for draft invoices and bills and posted documents without primary evidence.", "Incomplete documents weaken balances, tax support and the audit trail.", "accounting_manager"),
    ("bank_reconciliation", "reconciliation", "Bank reconciliation", "Checks for bank transactions that still have an unmatched residual.", "Unmatched cash movements make cash and counterpart balances unreliable.", "accounting_manager"),
    ("partner_open_items", "reconciliation", "Receivable and payable review", "Surfaces customer and supplier balances still open at period end.", "Old or unexplained residuals can misstate receivables, payables and cash collection.", "finance_operator"),
    ("unusual_balances", "accounting", "Unusual account balances", "Finds accounts whose aggregate balance is opposite to their configured natural side.", "Wrong-way balances often reveal classification, sign or reconciliation problems.", "finance_operator"),
    ("tax_declarations", "tax", "Tax and declaration readiness", "Checks applicable declarations and their preparation status for the period.", "Late or unsupported declarations create compliance and payment risk.", "accounting_manager"),
    ("payroll", "payroll", "Payroll accounting", "Checks payroll-related postings and review evidence when payroll accounts are used.", "Missing or unexplained payroll entries can understate liabilities and expenses.", "accounting_manager"),
    ("assets_deferrals", "assets", "Assets and deferrals", "Checks asset, depreciation and deferred-recognition schedules used by the period.", "Incomplete schedules can misstate assets, liabilities and period results.", "accounting_manager"),
    ("currency", "currency", "Foreign-currency review", "Checks foreign-currency activity and the supporting rate coverage.", "Missing rates or valuation review can misstate balances and exchange differences.", "accounting_manager"),
    ("analytic", "analytic", "Analytic completeness", "Checks whether relevant posted expense and revenue lines have analytic allocation.", "Missing allocation weakens management reporting without changing the general ledger.", "finance_operator"),
    ("issues", "issues", "Accounting Hygiene issues", "Checks unresolved Accounting Hygiene exceptions affecting the period.", "Known exceptions should be resolved or explicitly documented before closing.", "accounting_manager"),
    ("reports", "reports", "Closing reports", "Checks availability of the core reports needed to review the period.", "A close cannot be reviewed consistently without reproducible supporting reports.", "accounting_manager"),
    ("fec", "fec", "FEC readiness", "Checks whether the statutory accounting export can be generated for the period.", "An unavailable or invalid FEC is a material French compliance risk.", "accounting_manager"),
    ("lock_dates", "locks", "Lock-date readiness", "Checks the current lock dates and whether they protect the reviewed period.", "Unlocked reviewed periods can be changed inadvertently after sign-off.", "accounting_manager"),
)

HYGIENE_CONTROL_DEFINITIONS = (
    (
        "hygiene_bank_statement",
        "reconciliation",
        "Monthly bank statement evidence",
        "Checks scheduled bank exports, statement evidence, balance agreement and certified continuity.",
        "An incomplete checkpoint weakens confidence that every bank movement for the month is present.",
        "accountant_reviewer",
    ),
    (
        "hygiene_bank_unmatched",
        "reconciliation",
        "Unmatched bank transactions",
        "Finds bank transactions whose accounting counterpart or category is incomplete.",
        "Cash can be correct while counterpart accounts, partners, taxes or open-item statuses remain incomplete.",
        "finance_operator",
    ),
    (
        "hygiene_vendor_evidence",
        "documents",
        "Supplier document evidence",
        "Finds new supplier documents without a main invoice, receipt or supporting file.",
        "Unsupported supplier documents weaken deductibility, VAT support and the audit trail.",
        "finance_operator",
    ),
    (
        "hygiene_stale_documents",
        "documents",
        "Stale draft documents",
        "Finds draft invoices, bills and receipts that have remained unfinished beyond the configured evaluator window.",
        "Old drafts may hide missing liabilities, receivables or corrections from posted-ledger reporting.",
        "finance_operator",
    ),
    (
        "hygiene_expense_evidence",
        "documents",
        "Expense receipt evidence",
        "Finds new expenses without a receipt or supporting file.",
        "Unsupported expenses and deductible VAT are difficult to review or substantiate.",
        "finance_operator",
    ),
    (
        "hygiene_stale_expenses",
        "documents",
        "Stale expense workflows",
        "Finds expense workflows that have not reached accounting within the configured evaluator window.",
        "Unfinished expenses delay reimbursement and omit costs from management reporting.",
        "finance_operator",
    ),
    (
        "hygiene_analytic_allocation",
        "analytic",
        "Missing analytic allocation",
        "Finds posted profit-and-loss journal items without an analytic distribution.",
        "General accounting remains balanced, but activity and profitability reporting can be incomplete.",
        "finance_operator",
    ),
    (
        "hygiene_duplicate_documents",
        "documents",
        "Possible duplicate supplier documents",
        "Finds posted supplier documents sharing the same partner, reference, date and signed total.",
        "A confirmed duplicate overstates expense, VAT and supplier liability.",
        "accounting_manager",
    ),
)

CANONICAL_CLOSING_REPORT_ACTIONS = (
    "action_rebuild_interactive_trial_balance",
    "action_rebuild_interactive_general_ledger",
    "action_rebuild_interactive_journal_report",
    "action_rebuild_interactive_partner_ledger",
    "action_rebuild_interactive_open_items",
    "action_rebuild_interactive_aged_receivable",
    "action_rebuild_interactive_aged_payable",
    "action_rebuild_interactive_balance_sheet",
    "action_rebuild_interactive_profit_loss",
    "action_rebuild_interactive_french_balance_sheet_2024",
    "action_rebuild_interactive_french_profit_loss_2024",
    "action_rebuild_interactive_tax_report",
    "action_rebuild_interactive_fixed_assets",
    "action_rebuild_interactive_depreciation_schedule",
    "action_rebuild_interactive_sig_caf_2024",
    "action_rebuild_interactive_analytic_report",
)


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    def _has_current_accepted_closing_snapshot(self):
        if not self:
            return False
        return bool(
            self.env["rebuild.account.closing.snapshot"].sudo().search_count([
                ("source_attachment_id", "in", self.ids),
                ("review_decision_id.state", "=", "recorded"),
                (
                    "review_decision_id.conclusion",
                    "in",
                    ["accepted", "accepted_with_difference"],
                ),
            ]),
        )

    def write(self, vals):
        protected_fields = {
            "name",
            "datas",
            "raw",
            "db_datas",
            "store_fname",
            "checksum",
            "file_size",
            "mimetype",
            "type",
            "url",
            "res_model",
            "res_id",
        }
        if (
            protected_fields & set(vals)
            and self._has_current_accepted_closing_snapshot()
        ):
            raise UserError(
                "An attachment captured by the current accepted closing "
                "decision is locked. Supersede that decision before changing "
                "the package file.",
            )
        return super().write(vals)

    def unlink(self):
        if self._has_current_accepted_closing_snapshot():
            raise UserError(
                "An attachment captured by the current accepted closing "
                "decision cannot be deleted.",
            )
        return super().unlink()


class AccountAccount(models.Model):
    _inherit = "account.account"

    rebuild_hygiene_balance_policy = fields.Selection(
        [
            ("auto", "Automatic from Account Type"),
            ("debit", "Debit Balance Expected"),
            ("credit", "Credit Balance Expected"),
            ("either", "Debit or Credit Is Expected"),
        ],
        string="Hygiene Balance Policy",
        required=True,
        default="auto",
        help=(
            "Controls whether Accounting Hygiene flags a wrong-way aggregate "
            "balance. Automatic mode uses the account type and common French "
            "contra-account prefixes. This is a review signal, not an "
            "automatic accounting correction."
        ),
    )

    def _rebuild_hygiene_expected_balance_side(self):
        self.ensure_one()
        if self.rebuild_hygiene_balance_policy != "auto":
            return self.rebuild_hygiene_balance_policy

        code = self.code or ""
        if self.account_type in {"off_balance", "equity_unaffected"}:
            return "either"
        if code.startswith(("603", "71", "72")):
            return "either"
        if code.startswith(("28", "29", "39", "49", "59", "609", "619", "629")):
            return "credit"
        if code.startswith("709"):
            return "debit"
        if self.account_type.startswith(("asset", "expense")):
            return "debit"
        if self.account_type.startswith(("liability", "income")) or self.account_type == "equity":
            return "credit"
        return "either"


class RebuildAccountClosingPeriod(models.Model):
    _name = "rebuild.account.closing.period"
    _description = "USL Accounting Closing Workspace"
    _order = "date_to desc, period_type, company_id"

    _unique_closing_period = models.Constraint(
        "UNIQUE (company_id, period_type, date_from, date_to)",
        "This closing workspace already exists for the company and period.",
    )

    name = fields.Char(required=True)
    review_title = fields.Char(
        string="Period Title",
        compute="_compute_review_title",
        inverse="_inverse_review_title",
        search="_search_review_title",
    )
    company_id = fields.Many2one("res.company", required=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id", readonly=True)
    period_type = fields.Selection(
        [("month", "Month End"), ("quarter", "Quarter End"), ("annual", "Annual Statutory Close")],
        required=True,
        index=True,
    )
    date_from = fields.Date(required=True, index=True)
    date_to = fields.Date(required=True, index=True)
    fiscalyear_start = fields.Date(required=True, index=True)
    fiscalyear_end = fields.Date(required=True, index=True)
    state = fields.Selection(
        [
            ("open", "Open"),
            ("preparing", "Preparing"),
            ("blocked", "Blocked"),
            ("internal_review", "Internal Review"),
            ("accountant_review", "Accountant Review"),
            ("ready", "Ready to Close"),
            ("closed", "Closed and Locked"),
            ("archived", "Archived"),
        ],
        required=True,
        default="open",
        index=True,
    )
    review_status = fields.Selection(
        [
            ("not_started", "Not Started"),
            ("internal_ready", "Internal Ready"),
            ("accountant_requested", "Accountant Review Requested"),
            ("accepted", "Accepted by Reviewer"),
            ("accepted_with_difference", "Accepted with Difference"),
            ("rejected", "Changes Required"),
        ],
        required=True,
        default="not_started",
    )
    readiness_status = fields.Selection(
        [("not_run", "Not Run"), ("ready", "Ready"), ("warning", "Warnings"), ("blocked", "Blocked")],
        required=True,
        default="not_run",
        index=True,
    )
    annual_posted_move_count = fields.Integer(
        string="Posted Entries in the Annual Close", compute="_compute_annual_coverage",
    )
    annual_journal_count = fields.Integer(
        string="Journals Used in the Annual Close", compute="_compute_annual_coverage",
    )
    annual_archived_journal_count = fields.Integer(
        string="Archived Journals Used in the Annual Close", compute="_compute_annual_coverage",
    )
    control_line_ids = fields.One2many("rebuild.account.closing.control", "closing_period_id", string="Closing Controls")
    blocking_count = fields.Integer(compute="_compute_control_counts")
    warning_count = fields.Integer(compute="_compute_control_counts")
    information_count = fields.Integer(compute="_compute_control_counts")
    technical_failure_count = fields.Integer(compute="_compute_control_counts")
    passed_count = fields.Integer(compute="_compute_control_counts")
    available_export_count = fields.Integer(string="Of Which Export Availability Checks", compute="_compute_control_counts")
    readiness_summary = fields.Text()
    actions_awaiting_valentin = fields.Text()
    accountant_information = fields.Text()
    closing_notes = fields.Text()
    package_reference = fields.Char()
    package_attachment_ids = fields.Many2many(
        "ir.attachment",
        "rebuild_closing_attachment_rel",
        "closing_period_id",
        "attachment_id",
        string="Closing Package Evidence",
    )
    snapshot_ids = fields.One2many(
        "rebuild.account.closing.snapshot",
        "closing_period_id",
        string="Accepted Closing Snapshots",
        readonly=True,
    )
    snapshot_count = fields.Integer(compute="_compute_snapshot_count")
    previous_lock_dates = fields.Text(readonly=True)
    final_lock_dates = fields.Text(readonly=True)
    last_refreshed_at = fields.Datetime(readonly=True)
    closed_at = fields.Datetime(readonly=True)
    closed_by_id = fields.Many2one("res.users", readonly=True)

    @api.depends("company_id", "period_type", "date_from", "date_to")
    @api.depends_context("uid", "company", "allowed_company_ids")
    def _compute_annual_coverage(self):
        Move = self.env["account.move"]
        Journal = self.env["account.journal"].with_context(active_test=False)
        for closing in self:
            closing.annual_posted_move_count = 0
            closing.annual_journal_count = 0
            closing.annual_archived_journal_count = 0
            if closing.period_type != "annual" or not (closing.company_id and closing.date_from and closing.date_to):
                continue
            # Use Accounting Overview's scope through the reader's native accounting rules.
            groups = Move._read_group([
                ("company_id", "=", closing.company_id.id),
                ("state", "=", "posted"),
                ("date", ">=", closing.date_from),
                ("date", "<=", closing.date_to),
            ], ["journal_id"], ["__count"])
            journals = Journal.search([("id", "in", [journal.id for journal, _count in groups])])
            closing.annual_posted_move_count = sum(count for _journal, count in groups)
            closing.annual_journal_count = len(journals)
            closing.annual_archived_journal_count = len(journals.filtered(lambda journal: not journal.active))

    @api.depends("control_line_ids", "control_line_ids.status", "control_line_ids.code")
    def _compute_control_counts(self):
        for closing in self:
            closing.blocking_count = len(closing.control_line_ids.filtered(lambda line: line.status == "block"))
            closing.warning_count = len(closing.control_line_ids.filtered(lambda line: line.status == "warning"))
            closing.information_count = len(
                closing.control_line_ids.filtered(lambda line: line.status == "info"),
            )
            closing.technical_failure_count = len(
                closing.control_line_ids.filtered(
                    lambda line: line.status == "technical_error",
                ),
            )
            passed = closing.control_line_ids.filtered(lambda line: line.status == "pass")
            closing.passed_count = len(passed)
            closing.available_export_count = len(passed.filtered(lambda line: line.code in {"reports", "fec"}))

    @api.depends("snapshot_ids")
    def _compute_snapshot_count(self):
        for closing in self:
            closing.snapshot_count = len(closing.snapshot_ids)

    def write(self, vals):
        if {"package_attachment_ids", "package_reference"} & set(vals):
            locked = self.filtered(
                lambda closing: any(
                    snapshot.review_decision_id.state == "recorded"
                    for snapshot in closing.snapshot_ids
                ),
            )
            if locked:
                raise UserError(
                    "Accepted closing-package evidence is locked. Supersede "
                    "the recorded closing decision before changing the "
                    "package reference or attachments.",
                )
        return super().write(vals)

    @api.model
    def sync_for_company(self, company):
        company.ensure_one()
        if not company.rebuild_declaration_profile_active:
            return self.browse()
        today = fields.Date.context_today(self)
        max_move = self.env["account.move"].search([
            ("company_id", "=", company.id),
            ("state", "=", "posted"),
        ], order="date desc", limit=1)
        data_end = min(max_move.date or today, today)
        fiscal_start, fiscal_end = (
            company.rebuild_compute_fiscalyear_dates(data_end)
        )
        closings = self.browse()
        cursor = fiscal_start
        while cursor <= data_end:
            month_end = cursor.replace(day=calendar.monthrange(cursor.year, cursor.month)[1])
            period_end = min(month_end, fiscal_end)
            closings |= self._upsert_period(company, "month", cursor, period_end, fiscal_start, fiscal_end)
            cursor = period_end + relativedelta(days=1)
        quarter_start = fiscal_start
        while quarter_start <= data_end:
            quarter_end = min(quarter_start + relativedelta(months=3, days=-1), fiscal_end)
            closings |= self._upsert_period(company, "quarter", quarter_start, quarter_end, fiscal_start, fiscal_end)
            quarter_start = quarter_end + relativedelta(days=1)
        closings |= self._upsert_period(company, "annual", fiscal_start, fiscal_end, fiscal_start, fiscal_end)
        if company.fiscalyear_lock_date:
            locked_start, locked_end = (
                company.rebuild_compute_fiscalyear_dates(
                    company.fiscalyear_lock_date,
                )
            )
            closings |= self._upsert_period(company, "annual", locked_start, locked_end, locked_start, locked_end)
        closings.action_refresh_controls()
        return closings

    @api.model
    def _period_title(self, period_type, date_from, date_to):
        if period_type == "month":
            return self.env._("%(month)s close", month=format_date(self.env, date_from, date_format="MMMM y"))
        dates = {
            "start": format_date(self.env, date_from, date_format="dd MMM y"),
            "end": format_date(self.env, date_to, date_format="dd MMM y"),
        }
        if period_type == "quarter":
            return self.env._("Quarter close %(start)s - %(end)s", **dates)
        return self.env._("Annual statutory close %(start)s - %(end)s", **dates)

    @api.depends("name", "period_type", "date_from", "date_to")
    @api.depends_context("lang")
    def _compute_display_name(self):
        english = self.with_context(lang="en_US")
        for period in self:
            title = period.name
            if period.period_type and period.date_from and period.date_to:
                dates = (period.period_type, period.date_from, period.date_to)
                if title == english._period_title(*dates):
                    title = period._period_title(*dates)
            period.display_name = title

    def _order_field_to_sql(self, table, field_expr, direction, nulls):
        # The list still sorts on its original title column, including names
        # entered by an accountant. Translated display names are never stored.
        if field_expr == "display_name":
            field_expr = "name"
        return super()._order_field_to_sql(table, field_expr, direction, nulls)

    @api.depends("display_name")
    @api.depends_context("lang")
    def _compute_review_title(self):
        for period in self:
            period.review_title = period.display_name

    @api.model
    def _search_review_title(self, operator, value):
        stored_title = Domain("name", operator, value)
        if not self.env.lang or self.env.lang == "en_US":
            return stored_title

        # A company has only monthly, quarterly and yearly periods.
        # Match the computed title under the caller's normal read rules.
        periods = self.search_fetch([], ["name", "period_type", "date_from", "date_to"], order="id")
        display_matches = periods.filtered_domain(Domain("display_name", operator, value))
        displayed_title = Domain("id", "in", display_matches.ids)
        if operator in Domain.NEGATIVE_OPERATORS:
            return stored_title & displayed_title
        return stored_title | displayed_title

    def _inverse_review_title(self):
        for period in self:
            if period.review_title != period.display_name:
                period.name = period.review_title

    @api.model
    def _upsert_period(self, company, period_type, date_from, date_to, fiscal_start, fiscal_end):
        closing = self.search([
            ("company_id", "=", company.id),
            ("period_type", "=", period_type),
            ("date_from", "=", date_from),
            ("date_to", "=", date_to),
        ], limit=1)
        fiscal_year = {"fiscalyear_start": fiscal_start, "fiscalyear_end": fiscal_end}
        if closing:
            if closing.fiscalyear_start != fiscal_start or closing.fiscalyear_end != fiscal_end:
                closing.write(fiscal_year)
            return closing
        return self.create({
            **fiscal_year,
            "company_id": company.id, "period_type": period_type,
            "date_from": date_from, "date_to": date_to,
            "name": self.with_context(lang="en_US")._period_title(period_type, date_from, date_to),
        })

    def action_refresh_controls(self):
        for company in self.company_id:
            self.env["rebuild.account.hygiene.issue"].sync_for_company(company)
        for closing in self:
            closing._refresh_controls()
        return True

    def _refresh_controls(self, *, filing_control=None):
        self.ensure_one()
        Definition = self.env["rebuild.account.closing.control.definition"]
        definitions = filing_control.definition_id if filing_control else Definition._ensure_for_company(self.company_id)
        definitions = definitions.filtered(
            lambda definition: definition.enabled
            and definition.applies_to_closing
            and definition._is_effective(self.date_to)
            and definition._applies_to_period_type(self.period_type),
        )
        evaluator_registry = self._closing_control_evaluator_registry()
        controls = []
        for definition in definitions:
            evaluator_name = evaluator_registry.get(definition.evaluator_key)
            try:
                control = self._run_closing_control_evaluator(
                    definition,
                    evaluator_name,
                )
                control = definition._apply_result_policy(control)
            except Exception as exc:  # noqa: BLE001 - persist a governed technical result.
                control = self._control_values(
                    definition.code,
                    definition.category,
                    definition.name,
                    "technical_error",
                    1,
                    0.0,
                    (
                        "This control could not be evaluated. No accounting "
                        f"failure is asserted. Technical error: {type(exc).__name__}: {exc}"
                    ),
                    "Ask a Technical Administrator to inspect the configured evaluator.",
                    owner=definition.owner,
                    accountant_visible=definition.accountant_visible,
                )
            controls.append({
                **control,
                "definition_id": definition.id,
                "sequence": definition.sequence,
                "category": definition.category,
                "name": definition.name,
                "owner": definition.owner,
                "accountant_visible": definition.accountant_visible,
                "definition_version": definition.definition_version,
                "definition_snapshot": definition._definition_snapshot(),
            })
        seen = set()
        Control = self.env["rebuild.account.closing.control"]
        for values in controls:
            seen.add(values["code"])
            Control._upsert(self, values["code"], values)
        if filing_control:
            # Recalculate the overall summary from saved results. Other controls
            # retain their evidence and the time of the last full evaluation.
            controls = self.control_line_ids.read(["code", "status", "next_action", "owner", "summary", "accountant_visible"])
        else:
            self.control_line_ids.filtered(lambda line: line.code not in seen).unlink()
        blocking = [control for control in controls if control["status"] == "block"]
        warnings = [control for control in controls if control["status"] == "warning"]
        technical_failures = [
            control for control in controls if control["status"] == "technical_error"
        ]
        information = [control for control in controls if control["status"] == "info"]
        passed = [control for control in controls if control["status"] == "pass"]
        available_exports = sum(control["code"] in {"reports", "fec"} for control in passed)
        not_applicable = sum(control["status"] == "not_applicable" for control in controls)
        readiness = (
            "blocked"
            if blocking or technical_failures
            else "warning"
            if warnings
            else "ready"
        )
        actions = [
            control["next_action"]
            for control in blocking + technical_failures + warnings
            if control.get("owner") == "accounting_manager"
        ]
        accountant = [control["summary"] for control in controls if control.get("accountant_visible")]
        vals = {
            "readiness_status": readiness,
            "readiness_summary": self.env._(
                "Blockers: %(blocks)s. Technical failures: %(errors)s. Warnings: %(warnings)s. "
                "Information: %(info)s. Passed: %(passed)s, including %(exports)s export availability checks. "
                "Not applicable: %(na)s.",
                blocks=len(blocking), errors=len(technical_failures), warnings=len(warnings),
                info=len(information), passed=len(passed), exports=available_exports, na=not_applicable,
            ),
            "actions_awaiting_valentin": "\n".join(actions),
            "accountant_information": "\n".join(accountant),
        }
        if not filing_control:
            vals["last_refreshed_at"] = fields.Datetime.now()
        if self.state in {"open", "preparing", "blocked", "internal_review"}:
            vals["state"] = (
                "blocked" if blocking or technical_failures else "internal_review"
            )
        self.write(vals)

    def _run_closing_control_evaluator(self, definition, evaluator_name):
        if not evaluator_name or not hasattr(self, evaluator_name):
            message = (
                "No installed evaluator is registered for "
                f"{definition.evaluator_key or definition.code}."
            )
            raise UserError(message)
        return getattr(self, evaluator_name)()

    @api.model
    def _closing_control_evaluator_registry(self):
        """Whitelisted evaluator extension point for installed modules."""
        return {
            code: f"_control_{code}"
            for code, _category, _name, _description, _consequence, _owner
            in CLOSING_CONTROL_DEFINITIONS
        }

    def action_prepare(self):
        self.action_refresh_controls()
        self.filtered(lambda closing: closing.state != "blocked").write({"state": "internal_review", "review_status": "internal_ready"})
        return True

    def action_request_accountant_review(self):
        self.action_refresh_controls()
        for closing in self:
            if closing.readiness_status == "blocked":
                message = (
                    "Resolve accounting blockers and technical control failures "
                    "before requesting accountant review."
                )
                raise UserError(message)
        self.write({"state": "accountant_review", "review_status": "accountant_requested"})
        return True

    def action_mark_ready_to_close(self):
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(
                "Only an Accounting Manager can approve a workspace as ready to close.",
            )
        self.action_refresh_controls()
        for closing in self:
            if closing.readiness_status == "blocked":
                raise UserError(
                    "Resolve accounting blockers and technical control failures "
                    "before approving this workspace as ready to close.",
                )
        self.write({"state": "ready", "review_status": "internal_ready"})
        return True

    def action_record_review_decision(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Closing Review Decision",
            "res_model": "rebuild.account.assurance.decision",
            "view_mode": "form",
            "target": "current",
            "context": {
                "default_gate": "closing_review",
                "default_conclusion": "pending",
                "default_required_authority": "accountant",
                "default_company_id": self.company_id.id,
                "default_period_key": f"{self.date_from}:{self.date_to}",
                "default_closing_period_id": self.id,
                "default_evidence_key": f"closing:{self.period_type}:{self.date_to}",
                "default_source_value": self.readiness_summary,
                "default_decision_summary": "Pending review.",
                "default_evidence_summary": self.accountant_information,
                "default_remaining_risk": self.actions_awaiting_valentin,
                "default_next_action": "Accept, accept with a documented difference, or require closing changes.",
            },
        }

    def action_close_and_apply_lock_dates(self):
        if not self.env.user.has_group("account.group_account_manager"):
            message = "Only an Accounting Manager can close a period and update lock dates."
            raise AccessError(message)
        for closing in self:
            closing.action_refresh_controls()
            if closing.readiness_status == "blocked":
                message = (
                    "The period cannot close while accounting blockers or "
                    "technical control failures remain."
                )
                raise UserError(message)
            if closing.review_status not in {"accepted", "accepted_with_difference"}:
                message = "A recorded closing review decision is required before lock dates can be applied."
                raise UserError(message)
            accepted_snapshots = closing.snapshot_ids.filtered(
                lambda snapshot: (
                    snapshot.review_decision_id.state == "recorded"
                    and snapshot.review_decision_id.conclusion in {
                        "accepted",
                        "accepted_with_difference",
                    }
                ),
            )
            if not accepted_snapshots:
                message = (
                    "Capture at least one immutable closing-package snapshot "
                    "for the current recorded acceptance before applying lock "
                    "dates."
                )
                raise UserError(message)
            previous = {
                key: fields.Date.to_string(closing.company_id[key]) if closing.company_id[key] else None
                for key in ["fiscalyear_lock_date", "tax_lock_date", "sale_lock_date", "purchase_lock_date", "hard_lock_date"]
            }
            lock_vals = {}
            for key in ["fiscalyear_lock_date", "tax_lock_date", "sale_lock_date", "purchase_lock_date"]:
                if not closing.company_id[key] or closing.company_id[key] < closing.date_to:
                    lock_vals[key] = closing.date_to
            if lock_vals:
                closing.company_id.write(lock_vals)
            final = {
                key: fields.Date.to_string(closing.company_id[key]) if closing.company_id[key] else None
                for key in ["fiscalyear_lock_date", "tax_lock_date", "sale_lock_date", "purchase_lock_date", "hard_lock_date"]
            }
            closing.write({
                "state": "closed",
                "readiness_status": "ready",
                "previous_lock_dates": json.dumps(previous, sort_keys=True),
                "final_lock_dates": json.dumps(final, sort_keys=True),
                "closed_at": fields.Datetime.now(),
                "closed_by_id": self.env.user.id,
            })
        return True

    def action_open_closing_package(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Closing Review Package"),
            "res_model": "rebuild.account.report.export.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_report_type": "closing_package",
                "default_company_id": self.company_id.id,
                "default_company_ids": self.company_id.ids,
                "default_date_from": fields.Date.to_string(self.date_from),
                "default_date_to": fields.Date.to_string(self.date_to),
                "default_export_format": "xlsx",
                "default_closing_period_id": self.id,
            },
        }

    def _capture_accepted_snapshots(self, decision):
        self.ensure_one()
        decision.ensure_one()
        if (
            decision.closing_period_id != self
            or decision.state != "recorded"
            or decision.conclusion not in {
                "accepted",
                "accepted_with_difference",
            }
        ):
            raise UserError(
                "Accepted snapshots require a recorded closing decision "
                "linked to this workspace.",
            )
        if not self.package_attachment_ids:
            raise UserError(
                "Attach at least one generated closing package before "
                "recording an accepted closing decision.",
            )
        Snapshot = self.env["rebuild.account.closing.snapshot"].sudo()
        snapshots = Snapshot.browse()
        for attachment in self.package_attachment_ids.sorted("id"):
            raw = bytes(attachment.raw or b"")
            if not raw:
                raise UserError(
                    f"Closing package attachment {attachment.name} has no "
                    "binary content and cannot be accepted as a snapshot.",
                )
            sha256 = hashlib.sha256(raw).hexdigest()
            snapshot = Snapshot.search([
                ("closing_period_id", "=", self.id),
                ("review_decision_id", "=", decision.id),
                ("source_attachment_id", "=", attachment.id),
                ("sha256", "=", sha256),
            ], limit=1)
            if not snapshot:
                snapshot = Snapshot.create({
                    "closing_period_id": self.id,
                    "review_decision_id": decision.id,
                    "source_attachment_id": attachment.id,
                })
            snapshots |= snapshot
        return snapshots

    def action_capture_accepted_snapshots(self):
        self.ensure_one()
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(
                "Only an Accounting Manager can capture accepted closing "
                "snapshots.",
            )
        decision = self.env["rebuild.account.assurance.decision"].search([
            ("closing_period_id", "=", self.id),
            ("gate", "=", "closing_review"),
            ("state", "=", "recorded"),
            (
                "conclusion",
                "in",
                ["accepted", "accepted_with_difference"],
            ),
        ], order="reviewed_at desc, id desc", limit=1)
        if not decision:
            raise UserError(
                "Record an accepted closing review decision before "
                "capturing snapshots.",
            )
        self._capture_accepted_snapshots(decision)
        return self.action_open_snapshots()

    def action_open_snapshots(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Accepted Closing Snapshots",
            "res_model": "rebuild.account.closing.snapshot",
            "view_mode": "list,form",
            "domain": [("closing_period_id", "=", self.id)],
            "context": {"create": False, "delete": False},
        }

    def action_open_declarations(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Declarations for Fiscal Close",
            "res_model": "rebuild.account.declaration",
            "view_mode": "list,form,calendar",
            "domain": [
                ("company_id", "=", self.company_id.id),
                ("fiscalyear_start", "=", self.fiscalyear_start),
                ("fiscalyear_end", "=", self.fiscalyear_end),
            ],
            "context": {"create": False, "delete": False},
        }


class RebuildAccountClosingSnapshot(models.Model):
    _name = "rebuild.account.closing.snapshot"
    _description = "Immutable Accepted Closing Snapshot"
    _order = "captured_at desc, id desc"

    _unique_snapshot = models.Constraint(
        "UNIQUE (closing_period_id, review_decision_id, "
        "source_attachment_id, sha256)",
        "This accepted closing snapshot already exists.",
    )

    closing_period_id = fields.Many2one(
        "rebuild.account.closing.period",
        required=True,
        index=True,
        ondelete="restrict",
    )
    company_id = fields.Many2one(
        related="closing_period_id.company_id",
        store=True,
        readonly=True,
        index=True,
    )
    review_decision_id = fields.Many2one(
        "rebuild.account.assurance.decision",
        required=True,
        index=True,
        ondelete="restrict",
    )
    source_attachment_id = fields.Many2one(
        "ir.attachment",
        required=True,
        index=True,
        ondelete="restrict",
    )
    name = fields.Char(required=True, readonly=True)
    mimetype = fields.Char(readonly=True)
    payload = fields.Binary(
        string="Accepted File",
        attachment=False,
        required=True,
        readonly=True,
    )
    sha256 = fields.Char(required=True, readonly=True, index=True)
    file_size = fields.Integer(required=True, readonly=True)
    package_reference = fields.Char(readonly=True)
    decision_conclusion = fields.Selection(
        [
            ("accepted", "Accepted"),
            ("accepted_with_difference", "Accepted with Difference"),
        ],
        required=True,
        readonly=True,
    )
    decision_summary = fields.Text(required=True, readonly=True)
    evidence_summary = fields.Text(readonly=True)
    reviewer_name = fields.Char(required=True, readonly=True)
    reviewed_at = fields.Datetime(required=True, readonly=True)
    captured_at = fields.Datetime(required=True, readonly=True)
    captured_by_id = fields.Many2one(
        "res.users",
        required=True,
        readonly=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            closing = self.env["rebuild.account.closing.period"].browse(
                vals.get("closing_period_id"),
            ).exists()
            decision = self.env["rebuild.account.assurance.decision"].browse(
                vals.get("review_decision_id"),
            ).exists()
            attachment = self.env["ir.attachment"].browse(
                vals.get("source_attachment_id"),
            ).exists()
            if not closing or not decision or not attachment:
                raise UserError(
                    "A closing workspace, recorded decision and package "
                    "attachment are required.",
                )
            if (
                decision.closing_period_id != closing
                or decision.state != "recorded"
                or decision.conclusion not in {
                    "accepted",
                    "accepted_with_difference",
                }
            ):
                raise UserError(
                    "The snapshot decision must be a recorded acceptance "
                    "linked to the same closing workspace.",
                )
            if attachment not in closing.package_attachment_ids:
                raise UserError(
                    "Only an attachment in the closing package can be "
                    "captured as accepted evidence.",
                )
            raw = bytes(attachment.raw or b"")
            if not raw:
                raise UserError(
                    "The accepted closing attachment must contain binary data.",
                )
            prepared.append({
                **vals,
                "name": attachment.name,
                "mimetype": attachment.mimetype,
                "payload": BinaryBytes(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "file_size": len(raw),
                "package_reference": closing.package_reference,
                "decision_conclusion": decision.conclusion,
                "decision_summary": decision.decision_summary,
                "evidence_summary": decision.evidence_summary,
                "reviewer_name": (
                    decision.reviewer_name
                    or decision.reviewer_user_id.name
                    or self.env.user.name
                ),
                "reviewed_at": decision.reviewed_at or fields.Datetime.now(),
                "captured_at": fields.Datetime.now(),
                "captured_by_id": (
                    decision.reviewer_user_id.id or self.env.user.id
                ),
            })
        return super().create(prepared)

    def write(self, vals):
        raise UserError(
            "Accepted closing snapshots are immutable. Create a new review "
            "decision and snapshot instead.",
        )

    def unlink(self):
        raise UserError("Accepted closing snapshots cannot be deleted.")
