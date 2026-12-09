from odoo import api, models


class AccountPartialReconcile(models.Model):
    _inherit = "account.partial.reconcile"

    def _tese_payslips(self):
        """Payslips whose payroll or settlement entry these partials touch.

        Always called on a sudo recordset. The payslip is hidden from users
        without the HR role, but reconciling a line is an accounting right and
        must not depend on it: only this internal state sync is elevated, the
        record rule and the ACLs stay as they are.
        """
        return (
            self.debit_move_id | self.credit_move_id
        ).move_id.tese_payslip_id

    def _tese_payslips_offering_lines(self):
        """Open payroll records whose stored suggestion is one of these lines.

        A line that is now settled must stop being offered to the other months.
        Always called on a sudo recordset, like ``_tese_payslips``.
        """
        line_ids = (self.debit_move_id | self.credit_move_id).ids
        return self.env["usl.tese.payslip"].search([
            ("state", "=", "to_reconcile"),
            "|",
            ("salary_payment_best_line_id", "in", line_ids),
            ("tese_payment_best_line_id", "in", line_ids),
        ])

    @api.model_create_multi
    def create(self, vals_list):
        partials = super().create(vals_list)
        sudo_partials = partials.sudo()
        own = sudo_partials._tese_payslips()
        own._sync_payment_state()
        offering = sudo_partials._tese_payslips_offering_lines() - own
        offering._refresh_candidates_quietly()
        return partials

    def unlink(self):
        sudo_partials = self.sudo()
        payslips = sudo_partials._tese_payslips()
        companies = (
            sudo_partials.debit_move_id | sudo_partials.credit_move_id
        ).company_id
        result = super().unlink()
        payslips._sync_payment_state()
        # The released line can be offered to the open months again.
        self.env["usl.tese.payslip"]._refresh_open_candidates(companies)
        return result
