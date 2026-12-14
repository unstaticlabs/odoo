from odoo import api, models


class AccountBankStatementLine(models.Model):
    _inherit = "account.bank.statement.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        # A freshly imported transaction can be the debit an open payroll record
        # is waiting for; without this the suggestion stays empty until someone
        # presses Refresh Payments.
        self.env["usl.tese.payslip"]._refresh_open_candidates(
            lines.sudo().company_id,
        )
        return lines
