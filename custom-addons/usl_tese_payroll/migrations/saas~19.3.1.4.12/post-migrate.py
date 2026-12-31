import re

from odoo import SUPERUSER_ID, api

from odoo.addons.usl_tese_payroll.models.tese_payslip_settlement import (
    _label_periods,
)
from odoo.addons.usl_tese_payroll.models.tese_payslip import _normalized

# A letter, a year and more digits: the labels the previous parser ignored.
_GLUED_YEAR = re.compile(r"[a-z](?:20\d{2}|\d{2})\d")


def migrate(cr, version):
    """Re-rank the payroll records whose bank label names a month glued to digits.

    The previous parser read no month in such a label, so the debit was offered
    to every payroll of the same amount. Only open records that face one of
    these debits are ranked again. Their suggestion and payment status are
    written; no entry is posted or changed and nothing is reconciled.
    """
    del version
    env = api.Environment(cr, SUPERUSER_ID, {
        "mail_notrack": True,
        "tracking_disable": True,
    })
    payslips = env["usl.tese.payslip"].search([
        ("state", "=", "to_reconcile"),
        ("move_id.state", "=", "posted"),
    ])
    payslips.filtered(_faces_a_glued_label)._refresh_candidates_quietly()


def _faces_a_glued_label(payslip):
    for kind, settled, stored in (
        ("salary", payslip.salary_payment_reconciled, payslip.salary_payment_best_line_id),
        ("tese", payslip.tese_payment_reconciled, payslip.tese_payment_best_line_id),
    ):
        expected, _total, expected_date = payslip._candidate_figures(kind)[:3]
        if settled or not expected_date:
            continue
        lines = stored | payslip.env["account.move.line"].search([
            ("company_id", "=", payslip.company_id.id),
            ("move_id.state", "=", "posted"),
            ("journal_id.type", "in", ("bank", "cash")),
            ("balance", ">", 0),
            ("reconciled", "=", False),
            ("amount_residual", ">=", expected - 5),
            ("amount_residual", "<=", expected + 5),
        ])
        for line in lines:
            text = payslip._candidate_period_text(line)
            if (
                abs((line.date - expected_date).days) <= 90
                and _GLUED_YEAR.search(_normalized(text))
                and _label_periods(text, line.date)
            ):
                return True
    return False
