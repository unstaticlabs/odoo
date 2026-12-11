from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Re-rank the bank suggestions of payroll records still to reconcile.

    A suggestion now follows the month named by the bank label and is held back
    when a debit fits several months, so the stored ones are recomputed once.
    Only the suggestion fields are written: no entry is posted and nothing is
    reconciled.
    """
    del version
    env = api.Environment(cr, SUPERUSER_ID, {})
    payslips = (
        env["usl.tese.payslip"]
        .with_context(mail_notrack=True, tracking_disable=True)
        .search([("state", "=", "to_reconcile"), ("move_id.state", "=", "posted")])
    )
    payslips._refresh_candidates_quietly()
