"""A number in a forwarded subject is an amount only when a currency marks it."""

from odoo.addons.hr_expense.tests.common import TestExpenseCommon
from odoo.tests import tagged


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
        for subject, name in (
            ("Invoice 1176117", "Invoice 1176117"),
            ("Order 42", "Order 42"),
            ("Fwd: Receipt 2026-1234", "Fwd: Receipt 2026-1234"),
        ):
            with self.subTest(subject=subject):
                expense = self._create(subject, f"bare-{abs(hash(subject))}")
                self.assertEqual(expense.total_amount_currency, 0.0)
                self.assertEqual(expense.name, name)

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
        expense = self._create(f"Invoice 1176117 total 369 {currency.name}", "mixed-reference")
        self.assertEqual(expense.total_amount_currency, 369.0)
        self.assertIn("Invoice 1176117", expense.name)

    def test_unaccepted_currency_still_marks_an_amount(self):
        # Native behaviour: a currency the company does not accept is ignored,
        # the number is kept as an amount in the company currency.
        other = self.other_currency
        other.active = True
        expense = self._create(f"Taxi {other.symbol}14.91", "other-currency")
        self.assertEqual(expense.total_amount_currency, 14.91)
