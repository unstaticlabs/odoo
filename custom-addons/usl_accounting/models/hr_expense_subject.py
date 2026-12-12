"""A forwarded subject only carries an amount when a currency marks it."""

import re

from odoo import api, models


class HrExpense(models.Model):
    _inherit = "hr.expense"

    @api.model
    def _parse_price(self, expense_description, currencies):
        # Native Odoo reads the number in "Demo invoice 42424242" as a price.
        # Without a currency symbol or ISO code, keep the number in the
        # description and leave the amount at zero.
        if not currencies:
            return 0.0, currencies, expense_description

        # A foreign marker still identifies the price. Only the currencies
        # passed to the native parser may become the expense currency.
        known = currencies | self.env["res.currency"].search([])
        markers = {
            marker
            for currency in known
            for marker in (currency.symbol, currency.name)
            if marker
        }
        # A letter used as a symbol must not match the end of a word.
        alternatives = "|".join(
            rf"(?<![A-Za-z]){re.escape(m)}(?![A-Za-z])" if m.isalpha() else re.escape(m)
            for m in sorted(markers, key=len, reverse=True)
        )
        marker = f"(?:{alternatives})"
        number = r"(?<!\d)[+-]?\d+(?:[.,]\d*)?"
        # In "42424242 €18.75" the symbol starts the price. Only treat a
        # separated marker as a suffix when no number follows it.
        match = re.search(
            rf"{marker}\s*{number}|{number}{marker}(?![+-]?\d)|{number}\s+{marker}(?!\s*[+-]?\d)",
            expense_description,
        )
        if not match:
            return 0.0, currencies[:1], expense_description

        # Give Odoo only the marked price so it cannot pick a reference.
        marked_price = re.sub(r"\s+", " ", match.group())
        price, currency, remainder = super()._parse_price(marked_price, currencies)
        label = expense_description[:match.start()] + (remainder or " ") + expense_description[match.end():]
        return price, currency, re.sub(" +", " ", label.strip())
