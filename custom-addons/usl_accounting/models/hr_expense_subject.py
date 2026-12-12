"""A forwarded subject only carries an amount when a currency marks it."""

import re

from odoo import api, models


# Match a complete number on either side of the marker. Never take one
# component of a date or a hyphenated reference as the price.
_NUMBER = r"(?P<number>[+-]?\d+(?:[.,]\d+)?)"
_BEFORE = re.compile(rf"(?<![\w.,/+-]){_NUMBER}(?P<gap>\s*)\Z")
_AFTER = re.compile(rf"(?P<gap>\s*){_NUMBER}(?![\w/+-]|[.,]\d)")


def _price_priority(match):
    """Prefer a number touching the currency, then one with a decimal part."""
    number = match["number"]
    return not match["gap"], "." in number or "," in number


def _marked_price_span(subject, markers):
    previous_end = 0
    for marker in re.finditer(markers, subject):
        before = _BEFORE.search(subject, previous_end, marker.start())
        previous_end = marker.end()
        after = _AFTER.match(subject, marker.end())
        if before and after:
            left = _price_priority(before)
            right = _price_priority(after)
            if left == right:
                # Two equally plausible numbers need an employee's decision.
                return None
            if right > left:
                before = None
        if before:
            return before.start(), marker.end()
        if after:
            return marker.start(), after.end()
    return None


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
        span = _marked_price_span(expense_description, alternatives)
        if span is None:
            return 0.0, currencies[:1], expense_description

        # Give Odoo only the marked price so it cannot pick a reference.
        start, end = span
        marked_price = re.sub(r"\s+", " ", expense_description[start:end])
        price, currency, remainder = super()._parse_price(marked_price, currencies)
        label = expense_description[:start] + (remainder or " ") + expense_description[end:]
        return price, currency, re.sub(" +", " ", label.strip())
