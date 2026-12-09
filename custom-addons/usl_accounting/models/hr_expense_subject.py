"""A forwarded subject only carries an amount when a currency marks it."""

import re

from odoo import api, models


class HrExpense(models.Model):
    _inherit = "hr.expense"

    @api.model
    def _parse_price(self, expense_description, currencies):
        # Native Odoo also reads a bare number as the amount, so a forwarded
        # "Invoice 1176117" became 1 176 117 of the company currency. A number
        # is an amount only with a currency symbol or ISO code attached to it;
        # otherwise the amount stays 0 and the number stays in the description
        # for the employee or the attached document to settle.
        if not currencies:
            return super()._parse_price(expense_description, currencies)
        # A currency the company does not accept still marks its number as an
        # amount; native parsing then keeps the number and the company currency.
        known = currencies | self.env["res.currency"].search([])
        markers = "|".join(
            re.escape(marker)
            for currency in known
            for marker in (currency.symbol, currency.name)
            if marker
        )
        number = r"[+-]?\d+[.,]?\d*"
        if not re.search(
            rf"(?:{markers})\s?{number}|{number}\s?(?:{markers})", expense_description,
        ):
            return 0.0, currencies[:1], expense_description
        return super()._parse_price(expense_description, currencies)
