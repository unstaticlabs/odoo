"""A number in a forwarded subject is an amount only when a currency marks it."""

from odoo.addons.hr_expense.tests.common import TestExpenseCommon
from odoo.tests import tagged


SYNTHETIC_SUBJECT = "Demo invoice 42424242"


@tagged("post_install", "-at_install", "usl_expense_subject_amount")
class TestExpenseSubjectAmount(TestExpenseCommon):
    def _create(self, subject, reference):
        return self.env["hr.expense"].message_new({
            "message_id": f"{reference}@example.invalid",
            "subject": subject,
            "email_from": self.expense_user_employee.email,
            "to": "catchall@example.invalid",
            "body": "Synthetic forwarded receipt.",
            "attachments": [],
        })

    def test_bare_reference_number_is_not_an_amount(self):
        for subject in (SYNTHETIC_SUBJECT, "Order 42", "Fwd: Receipt 2026-1234"):
            with self.subTest(subject=subject):
                expense = self._create(subject, f"bare-{abs(hash(subject))}")
                self.assertEqual(expense.total_amount_currency, 0.0)
                self.assertEqual(expense.name, subject)

    def test_reference_after_word_ending_in_currency_symbol(self):
        self.env.ref("base.ZAR").active = True  # Symbol R
        subject = "ORDER 42424242"
        expense = self._create(subject, "word-ending")
        self.assertEqual(expense.total_amount_currency, 0.0)
        self.assertEqual(expense.name, subject)

    def test_currency_marked_amount_is_kept(self):
        currency = self.company_data["currency"]
        for subject in (
            f"Taxi 25.50 {currency.name}",
            f"Taxi {currency.symbol}25,50",
            f"Taxi 25.50{currency.symbol}",
        ):
            with self.subTest(subject=subject):
                expense = self._create(subject, f"marked-{abs(hash(subject))}")
                self.assertEqual(expense.total_amount_currency, 25.5)
                self.assertEqual(expense.currency_id, currency)

    def test_reference_number_next_to_a_marked_amount(self):
        currency = self.company_data["currency"]
        expense = self._create(f"{SYNTHETIC_SUBJECT} total 18.75 {currency.name}", "mixed-reference")
        self.assertEqual(expense.total_amount_currency, 18.75)
        self.assertEqual(expense.currency_id, currency)
        self.assertIn(SYNTHETIC_SUBJECT, expense.name)

    def test_reference_before_company_and_foreign_amounts(self):
        eur = self.env.ref("base.EUR")
        usd = self.env.ref("base.USD")
        (eur | usd).active = True
        for suffix, allowed, expected in (
            ("€18.75", eur, eur),
            ("EUR 18.75", eur, eur),
            ("USD  18.75", eur | usd, usd),
            ("$18.75", eur, eur),
            ("total 18.75 USD", eur, eur),
            ("$18.75", eur | usd, usd),
            ("total 18.75 USD", eur | usd, usd),
        ):
            with self.subTest(suffix=suffix, allowed=allowed.ids):
                _, amount, currency, label = self.env["hr.expense"]._parse_expense_subject(
                    f"{SYNTHETIC_SUBJECT} {suffix}", allowed,
                )
                self.assertEqual(amount, 18.75)
                self.assertEqual(currency, expected)
                self.assertIn(SYNTHETIC_SUBJECT, label)

    def test_unaccepted_currency_still_marks_an_amount(self):
        # Native behaviour: a currency the company does not accept is ignored,
        # the number is kept as an amount in the company currency.
        other = self.other_currency
        other.active = True
        expense = self._create(f"Taxi {other.symbol}14.91", "other-currency")
        self.assertEqual(expense.total_amount_currency, 14.91)
