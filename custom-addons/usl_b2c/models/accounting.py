import calendar
import hashlib
from datetime import datetime, time
from itertools import chain

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .constants import REVIEW_STATES, SOURCE_PROVIDERS


SESSION_SCOPE_FIELDS = ("company_id", "channel_id", "source_provider", "period_start", "period_end")
SESSION_METRIC_FIELDS = (
    "order_count", "units_sold", "revenue_company_amount", "refund_company_amount",
    "fee_company_amount", "cogs_company_amount", "gross_margin_company_amount",
    "unallocated_revenue_company_amount", "unknown_amount_company_amount",
    "line_revenue_coverage_percent", "accounting_link_coverage_percent",
    "direct_accounting_link_coverage_percent", "direct_accounting_link_count",
    "aggregate_covered_count", "not_applicable_link_count", "pending_mapping_count",
    "pending_link_count", "pending_conversion_count",
)


class B2cAccountingSession(models.Model):
    _name = "b2c.accounting.session"
    _description = "Monthly B2C Accounting Session"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "period_start desc, company_id, id desc"
    _check_company_auto = True

    name = fields.Char(compute="_compute_identity", store=True, index=True)
    session_key = fields.Char(compute="_compute_identity", store=True, index=True)
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
        ondelete="cascade",
    )
    channel_id = fields.Many2one(
        "b2c.channel",
        check_company=True,
        index=True,
        ondelete="restrict",
        help="Leave empty for the complete company/channel perimeter.",
    )
    source_provider = fields.Selection(
        SOURCE_PROVIDERS,
        index=True,
        help="Leave empty for all commerce and processor providers.",
    )
    period_start = fields.Date(
        required=True,
        default=lambda self: fields.Date.start_of(
            fields.Date.context_today(self),
            "month",
        ),
    )
    period_end = fields.Date(compute="_compute_period_end", store=True)
    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("reviewed", "Reviewed"),
            ("locked", "Locked"),
        ],
        required=True,
        default="draft",
        index=True,
        tracking=True,
        help=(
            "Draft: totals computed, not yet reviewed by a person. Reviewed: a "
            "B2C operator checked the totals and evidence. Locked: the month is "
            "frozen. Coverage percentages never change this state by themselves."
        ),
    )
    company_currency_id = fields.Many2one(
        related="company_id.currency_id",
        store=True,
    )
    order_count = fields.Integer(readonly=True)
    units_sold = fields.Float(readonly=True, digits="Product Unit")
    revenue_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    refund_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    fee_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    cogs_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    gross_margin_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    unallocated_revenue_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    unknown_amount_company_amount = fields.Monetary(
        currency_field="company_currency_id",
        readonly=True,
    )
    line_revenue_coverage_percent = fields.Float(
        string="Line Revenue Coverage (%)",
        readonly=True,
    )
    accounting_link_coverage_percent = fields.Float(
        string="Accounting Disposition Coverage (%)",
        readonly=True,
        help=(
            "Share of scoped records with an honest accounting disposition: "
            "a verified direct link, verified aggregate coverage, or an explicit "
            "not-applicable decision."
        ),
    )
    direct_accounting_link_coverage_percent = fields.Float(
        string="Direct Accounting Link Coverage (%)",
        readonly=True,
    )
    direct_accounting_link_count = fields.Integer(readonly=True)
    aggregate_covered_count = fields.Integer(readonly=True)
    not_applicable_link_count = fields.Integer(readonly=True)
    pending_mapping_count = fields.Integer(readonly=True)
    pending_link_count = fields.Integer(readonly=True)
    pending_conversion_count = fields.Integer(
        readonly=True,
        help=(
            "Records whose transaction-currency value cannot yet be represented "
            "as an evidenced historical company-currency value."
        ),
    )
    refreshed_at = fields.Datetime(readonly=True, copy=False)
    reviewed_by_id = fields.Many2one("res.users", readonly=True, copy=False)
    reviewed_at = fields.Datetime(readonly=True, copy=False)
    locked_by_id = fields.Many2one("res.users", readonly=True, copy=False)
    locked_at = fields.Datetime(readonly=True, copy=False)
    review_note = fields.Text()
    review_status = fields.Char(
        compute="_compute_review_next_step",
        help=(
            "Short answer to \"is this month incomplete, or just not reviewed?\" "
            "for lists. The sentence on the form says what to do about it."
        ),
    )
    review_session_label = fields.Html(
        compute="_compute_review_next_step",
        sanitize=False,
        help=(
            "Session name for the review list. On narrow screens it also shows "
            "the short next step underneath, so no sideways scrolling is needed."
        ),
    )
    review_next_step_short = fields.Char(
        compute="_compute_review_next_step",
        help=(
            "The list-sized version of the next step: only what is missing. "
            "The form carries the full sentence."
        ),
    )
    review_next_step = fields.Char(
        compute="_compute_review_next_step",
        help=(
            "What stands between this session and the next state. Coverage "
            "percentages measure evidence; moving from Draft to Reviewed is a "
            "person's decision and never follows from a percentage."
        ),
    )
    accounting_link_ids = fields.One2many(
        "b2c.accounting.link",
        "session_id",
        string="Session Accounting Evidence",
    )

    _company_session_key_unique = models.Constraint(
        "UNIQUE(company_id, session_key)",
        "A monthly B2C accounting session scope must be unique per company.",
    )

    @api.depends("company_id", "channel_id", "source_provider", "period_start")
    def _compute_identity(self):
        for session in self:
            month = session.period_start.strftime("%Y-%m") if session.period_start else "pending"
            channel = session.channel_id.code if session.channel_id else "all-channels"
            provider = session.source_provider or "all-providers"
            session.name = f"B2C {month} · {channel} · {provider}"
            session.session_key = f"{month}:{channel}:{provider}"

    @api.depends("period_start")
    def _compute_period_end(self):
        for session in self:
            if not session.period_start:
                session.period_end = False
                continue
            last_day = calendar.monthrange(
                session.period_start.year,
                session.period_start.month,
            )[1]
            session.period_end = session.period_start.replace(day=last_day)

    @api.constrains("period_start")
    def _check_period_start(self):
        for session in self:
            if session.period_start and session.period_start.day != 1:
                raise ValidationError(
                    self.env._("A B2C accounting session must start on the first day of a month."),
                )

    def _scope_domain(self, date_field):
        self.ensure_one()
        start = datetime.combine(self.period_start, time.min)
        end = datetime.combine(self.period_end, time.max)
        domain = [
            ("company_id", "=", self.company_id.id),
            (date_field, ">=", start),
            (date_field, "<=", end),
        ]
        if self.channel_id:
            domain.append(("channel_id", "=", self.channel_id.id))
        if self.source_provider:
            domain.append(("source_provider", "=", self.source_provider))
        return domain

    @api.depends(
        "name",
        "state",
        "refreshed_at",
        "pending_link_count",
        "pending_mapping_count",
        "pending_conversion_count",
        "reviewed_by_id",
    )
    def _compute_review_next_step(self):
        for session in self:
            open_gaps = (
                session.pending_link_count
                + session.pending_mapping_count
                + session.pending_conversion_count
            )
            short = ""
            if session.state == "locked":
                status = self.env._("Locked")
                step = self.env._(
                    "Locked: the session is closed and immutable. "
                    "A B2C manager can unlock it.",
                )
            elif session.state == "reviewed":
                status = self.env._("Ready to lock")
                short = self.env._("Lock the session")
                step = self.env._(
                    "Reviewed by %(user)s. Next step: Lock the session "
                    "to freeze the month.",
                    user=session.reviewed_by_id.name or "-",
                )
            elif not session.refreshed_at:
                status = self.env._("Not refreshed")
                short = self.env._("Refresh the totals")
                step = self.env._(
                    "Not refreshed yet. Refresh the evidenced totals, "
                    "then review them.",
                )
            else:
                gaps = []
                if session.pending_link_count:
                    gaps.append(
                        self.env._(
                            "%(count)s record(s) without an accounting disposition",
                            count=session.pending_link_count,
                        ),
                    )
                if session.pending_mapping_count:
                    gaps.append(
                        self.env._(
                            "%(count)s order line(s) not mapped",
                            count=session.pending_mapping_count,
                        ),
                    )
                if session.pending_conversion_count:
                    gaps.append(
                        self.env._(
                            "%(count)s record(s) awaiting currency conversion",
                            count=session.pending_conversion_count,
                        ),
                    )
                if open_gaps == 1:
                    status = self.env._("1 open gap")
                elif open_gaps:
                    status = self.env._("%(count)s open gaps", count=open_gaps)
                else:
                    status = self.env._("Awaiting review")
                if gaps:
                    short = "; ".join(gaps)
                    step = self.env._(
                        "Resolve: %(gaps)s, then Refresh Evidenced Totals before Mark Reviewed.",
                        gaps=short,
                    )
                else:
                    short = self.env._("Check totals, then Mark Reviewed")
                    step = self.env._(
                        "No open gaps. Check totals and evidence, then press Mark Reviewed.",
                    )
            session.review_status = status
            session.review_next_step = step
            session.review_next_step_short = short
            session.review_session_label = Markup(
                '<span>%s</span><small class="d-md-none d-block text-muted">%s</small>'
            ) % (session.name or "", short)

    def action_refresh(self):
        for session in self:
            if session.state == "locked":
                raise UserError(self.env._("Unlock the session before refreshing it."))
            orders = self.env["b2c.order"].search(session._scope_domain("order_date"))
            lines = self.env["b2c.order.line"].search(
                session._scope_domain("order_date"),
            )
            payments = self.env["b2c.payment.event"].search(
                session._scope_domain("event_date"),
            )
            fulfilments = self.env["b2c.fulfilment.event"].search(
                session._scope_domain("event_date"),
            )
            revenue = sum(orders.mapped("revenue_company_amount"))
            refunds = sum(payments.mapped("refund_company_amount"))
            fees = sum(payments.mapped("fee_company_amount"))
            cogs = sum(fulfilments.mapped("company_cogs_amount"))
            allocated = sum(lines.mapped("revenue_company_amount"))
            relevant = len(orders) + len(payments) + len(fulfilments)
            records = tuple(chain(orders, payments, fulfilments))
            directly_linked = sum(
                bool(
                    record.accounting_link_ids.filtered(
                        lambda link: link.link_state == "verified"
                        and any(
                            (
                                link.account_move_id,
                                link.account_move_line_id,
                                link.bank_statement_line_id,
                                link.account_payment_id,
                                link.payment_transaction_id,
                            ),
                        ),
                    ),
                )
                for record in records
            )
            aggregate_covered = sum(
                record.accounting_link_state == "partial"
                for record in records
            )
            not_applicable = sum(
                record.accounting_link_state == "not_applicable"
                for record in records
            )
            disposed = directly_linked + aggregate_covered + not_applicable
            unknown = sum(
                abs(order.revenue_company_amount)
                for order in orders
                if order.amount_completeness != "complete"
            ) + sum(
                abs(event.net_company_amount)
                for event in payments
                if event.completeness_state != "complete"
            ) + sum(
                abs(event.company_cogs_amount)
                for event in fulfilments
                if event.completeness_state != "complete"
            )
            session.write(
                {
                    "order_count": len(orders),
                    "units_sold": sum(lines.mapped("quantity")),
                    "revenue_company_amount": revenue,
                    "refund_company_amount": refunds,
                    "fee_company_amount": fees,
                    "cogs_company_amount": cogs,
                    "gross_margin_company_amount": revenue + refunds - fees - cogs,
                    "unallocated_revenue_company_amount": revenue - allocated,
                    "unknown_amount_company_amount": unknown,
                    "line_revenue_coverage_percent": (
                        min(100.0, abs(allocated) / abs(revenue) * 100.0)
                        if revenue
                        else 0.0
                    ),
                    "accounting_link_coverage_percent": (
                        min(100.0, disposed / relevant * 100.0)
                        if relevant
                        else 0.0
                    ),
                    "direct_accounting_link_coverage_percent": (
                        directly_linked / relevant * 100.0
                        if relevant
                        else 0.0
                    ),
                    "direct_accounting_link_count": directly_linked,
                    "aggregate_covered_count": aggregate_covered,
                    "not_applicable_link_count": not_applicable,
                    "pending_mapping_count": len(
                        lines.filtered(lambda line: line.mapping_state == "pending"),
                    ),
                    "pending_link_count": max(0, relevant - disposed),
                    "pending_conversion_count": len(
                        orders.filtered(lambda order: order.conversion_state == "pending"),
                    )
                    + len(
                        payments.filtered(lambda event: event.conversion_state == "pending"),
                    )
                    + len(
                        fulfilments.filtered(
                            lambda event: event.conversion_state == "pending",
                        ),
                    ),
                    "refreshed_at": fields.Datetime.now(),
                    "state": "draft",
                    "reviewed_by_id": False,
                    "reviewed_at": False,
                },
            )

    def action_mark_reviewed(self):
        for session in self:
            if not session.refreshed_at:
                raise UserError(self.env._("Refresh the session before reviewing it."))
            session.write(
                {
                    "state": "reviewed",
                    "reviewed_by_id": self.env.user.id,
                    "reviewed_at": fields.Datetime.now(),
                },
            )

    def action_lock(self):
        for session in self:
            if session.state != "reviewed":
                raise UserError(self.env._("Review the session before locking it."))
            session.write(
                {
                    "state": "locked",
                    "locked_by_id": self.env.user.id,
                    "locked_at": fields.Datetime.now(),
                },
            )

    def action_unlock(self):
        if not self.env.user.has_group("usl_b2c.group_b2c_manager"):
            raise AccessError(self.env._("Only a B2C manager can unlock a session."))
        self.with_context(b2c_unlock=True).write(
            {"state": "reviewed", "locked_by_id": False, "locked_at": False},
        )

    def _scope_differs(self, values=None):
        self.ensure_one()
        if values is None:
            return bool(self._origin) and any(self[name] != self._origin[name] for name in SESSION_SCOPE_FIELDS)
        return any(
            self._fields[name].convert_to_cache(values[name], self)
            != self._fields[name].convert_to_cache(self[name], self)
            for name in SESSION_SCOPE_FIELDS if name in values
        )

    @api.model
    def _empty_snapshot(self):
        return dict.fromkeys(SESSION_METRIC_FIELDS, 0) | {
            "refreshed_at": False, "reviewed_by_id": False, "reviewed_at": False, "state": "draft",
        }

    def _check_scope_company_read(self, company):
        if company and not company.has_access("read"):
            raise AccessError(self.env._("Choose a company you can access."))

    @api.onchange(*SESSION_SCOPE_FIELDS)
    def _onchange_snapshot_scope(self):
        for session in self:
            if not session._origin or session == session._origin:
                continue
            session._check_scope_company_read(session.company_id)
            if session._scope_differs():
                session.update(session._empty_snapshot())
            else:
                # Reverting an unsaved edit restores its original valid preview.
                session.update({name: session._origin[name] for name in session._empty_snapshot()})

    def _has_company_bound_evidence(self):
        return bool(self.env["b2c.accounting.link"].sudo().search_count(
            [("session_id", "in", self.ids)], limit=1,
        ))

    def write(self, vals):
        if self.filtered(lambda session: session.state == "locked") and not self.env.context.get(
            "b2c_unlock",
        ):
            raise UserError(self.env._("Locked B2C accounting sessions are immutable."))
        if not self or not set(vals).intersection(SESSION_SCOPE_FIELDS):
            return super().write(vals)
        self.check_access("write")
        changed = self.filtered(lambda session: session._scope_differs(vals))
        if not changed:
            return super().write(vals)
        if "company_id" in vals:
            target_id = self._fields["company_id"].convert_to_cache(vals["company_id"], changed[0])
            self._check_scope_company_read(self.env["res.company"].browse(target_id))
            moving = changed.filtered(lambda session: session.company_id.id != target_id)
            if moving and moving._has_company_bound_evidence():
                raise UserError(self.env._(
                    "This session already has accounting links or archived documents. "
                    "Create a separate session in the other company."
                ))
        # Keep mixed no-op/changed batches atomic, including native validation.
        with self.env.cr.savepoint():
            unchanged = self - changed
            if unchanged:
                super(B2cAccountingSession, unchanged).write(vals)
            return super(B2cAccountingSession, changed).write(dict(vals) | self._empty_snapshot())

    def unlink(self):
        if self.filtered(lambda session: session.state != "draft"):
            raise UserError(self.env._("Only draft B2C accounting sessions can be deleted."))
        return super().unlink()


class B2cAccountingLink(models.Model):
    _name = "b2c.accounting.link"
    _description = "B2C Accounting and Bank Evidence Link"
    _order = "company_id, link_state, id"
    _check_company_auto = True

    name = fields.Char(required=True)
    company_id = fields.Many2one(
        "res.company",
        required=True,
        default=lambda self: self.env.company,
        index=True,
        ondelete="cascade",
    )
    link_key = fields.Char(compute="_compute_link_key", store=True, index=True)
    link_type = fields.Selection(
        [
            ("revenue", "Revenue"),
            ("refund", "Refund"),
            ("fee", "Fee"),
            ("payout", "Payout"),
            ("bank", "Bank"),
            ("clearing", "Clearing"),
            ("supplier_cost", "Supplier cost"),
            ("cogs", "COGS"),
            ("supporting", "Supporting evidence"),
        ],
        required=True,
        index=True,
    )
    link_state = fields.Selection(
        REVIEW_STATES + [("verified", "Verified"), ("rejected", "Rejected")],
        required=True,
        default="pending",
        index=True,
    )
    order_id = fields.Many2one(
        "b2c.order",
        check_company=True,
        ondelete="cascade",
        index=True,
    )
    payment_event_id = fields.Many2one(
        "b2c.payment.event",
        check_company=True,
        ondelete="cascade",
        index=True,
    )
    fulfilment_event_id = fields.Many2one(
        "b2c.fulfilment.event",
        check_company=True,
        ondelete="cascade",
        index=True,
    )
    session_id = fields.Many2one(
        "b2c.accounting.session",
        check_company=True,
        ondelete="cascade",
        index=True,
    )
    account_move_id = fields.Many2one(
        "account.move",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    account_move_line_id = fields.Many2one(
        "account.move.line",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    bank_statement_line_id = fields.Many2one(
        "account.bank.statement.line",
        string="Bank Transaction",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    account_payment_id = fields.Many2one(
        "account.payment",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    payment_transaction_id = fields.Many2one(
        "payment.transaction",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    sale_order_id = fields.Many2one(
        "sale.order",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    stock_picking_id = fields.Many2one(
        "stock.picking",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    stock_move_id = fields.Many2one(
        "stock.move",
        check_company=True,
        ondelete="restrict",
        index=True,
    )
    attachment_id = fields.Many2one(
        "ir.attachment",
        check_company=True,
        ondelete="restrict",
    )
    evidence_note = fields.Text()
    reviewed_by_id = fields.Many2one("res.users", readonly=True, copy=False)
    reviewed_at = fields.Datetime(readonly=True, copy=False)

    _company_link_key_unique = models.Constraint(
        "UNIQUE(company_id, link_key)",
        "The same B2C accounting evidence link cannot be recorded twice.",
    )

    @api.depends(
        "link_type",
        "order_id",
        "payment_event_id",
        "fulfilment_event_id",
        "session_id",
        "account_move_id",
        "account_move_line_id",
        "bank_statement_line_id",
        "account_payment_id",
        "payment_transaction_id",
        "sale_order_id",
        "stock_picking_id",
        "stock_move_id",
        "attachment_id",
    )
    def _compute_link_key(self):
        fields_to_hash = (
            "link_type",
            "order_id",
            "payment_event_id",
            "fulfilment_event_id",
            "session_id",
            "account_move_id",
            "account_move_line_id",
            "bank_statement_line_id",
            "account_payment_id",
            "payment_transaction_id",
            "sale_order_id",
            "stock_picking_id",
            "stock_move_id",
            "attachment_id",
        )
        for link in self:
            values = []
            for field_name in fields_to_hash:
                value = link[field_name]
                values.append(str(value.id if hasattr(value, "id") else value or ""))
            link.link_key = hashlib.sha256(
                "\x1f".join(values).encode(),
                usedforsecurity=False,
            ).hexdigest()

    @api.constrains(
        "order_id",
        "payment_event_id",
        "fulfilment_event_id",
        "session_id",
        "account_move_id",
        "account_move_line_id",
        "bank_statement_line_id",
        "account_payment_id",
        "payment_transaction_id",
        "sale_order_id",
        "stock_picking_id",
        "stock_move_id",
        "attachment_id",
    )
    def _check_subject_and_target(self):
        for link in self:
            if not any(
                (link.order_id, link.payment_event_id, link.fulfilment_event_id, link.session_id),
            ):
                raise ValidationError(
                    self.env._("An accounting link requires a B2C business record."),
                )
            if not any(
                (
                    link.account_move_id,
                    link.account_move_line_id,
                    link.bank_statement_line_id,
                    link.account_payment_id,
                    link.payment_transaction_id,
                    link.sale_order_id,
                    link.stock_picking_id,
                    link.stock_move_id,
                    link.attachment_id,
                ),
            ):
                raise ValidationError(
                    self.env._("An accounting link requires a native or attachment target."),
                )
            if (
                link.account_move_id
                and link.account_move_line_id
                and link.account_move_line_id.move_id != link.account_move_id
            ):
                raise ValidationError(
                    self.env._("The accounting line does not belong to the selected move."),
                )

    def action_verify(self):
        self.write(
            {
                "link_state": "verified",
                "reviewed_by_id": self.env.user.id,
                "reviewed_at": fields.Datetime.now(),
            },
        )

    def action_reject(self):
        self.write(
            {
                "link_state": "rejected",
                "reviewed_by_id": self.env.user.id,
                "reviewed_at": fields.Datetime.now(),
            },
        )

    def _check_locked_session(self):
        if self.session_id.filtered(lambda session: session.state == "locked"):
            raise UserError(self.env._("Links in a locked B2C session are immutable."))

    def _record_session_evidence_change(self):
        sessions = self.session_id
        # Use the same row as the company change to keep these two writes ordered.
        # Flush the native audit stamp now so a concurrent move is retried by Odoo.
        sessions.write({})
        sessions.flush_recordset(["write_date"])

    @api.model_create_multi
    def create(self, vals_list):
        session_ids = {
            vals["session_id"]
            for vals in vals_list
            if vals.get("session_id")
        }
        if session_ids and self.env["b2c.accounting.session"].browse(
            session_ids,
        ).filtered(lambda session: session.state == "locked"):
            raise UserError(
                self.env._("Links cannot be added to a locked B2C session."),
            )
        with self.env.cr.savepoint():
            links = super().create(vals_list)
            links._record_session_evidence_change()
            return links

    def write(self, vals):
        self._check_locked_session()
        if vals.get("session_id"):
            target_session = self.env["b2c.accounting.session"].browse(
                vals["session_id"],
            )
            if target_session.state == "locked":
                raise UserError(
                    self.env._("Links cannot be moved into a locked B2C session."),
                )
            with self.env.cr.savepoint():
                result = super().write(vals)
                self._record_session_evidence_change()
                return result
        return super().write(vals)

    def unlink(self):
        self._check_locked_session()
        return super().unlink()
