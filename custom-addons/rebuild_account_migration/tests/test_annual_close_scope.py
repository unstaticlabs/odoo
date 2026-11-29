from datetime import date

from odoo import Command
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install", "usl_annual_close_scope")
class TestAnnualCloseScope(AccountTestInvoicingCommon):
    def test_annual_coverage_counts_posted_entries_even_after_archiving_journal(self):
        company = self.company_data["company"]
        Journal = self.env["account.journal"].with_company(company)
        journal = Journal.create({"name": "Historical journal", "type": "general", "code": "HIST"})
        expense = self.company_data["default_account_expense"]
        revenue = self.company_data["default_account_revenue"]
        for posting_date in [date(2022, 9, 30), date(2023, 9, 30)]:
            move = self.env["account.move"].with_company(company).create({
                "journal_id": journal.id,
                "date": posting_date,
                "line_ids": [
                    Command.create({"account_id": expense.id, "debit": 10}),
                    Command.create({"account_id": revenue.id, "credit": 10}),
                ],
            })
            move.action_post()
        journal.active = False
        period = self.env["rebuild.account.closing.period"]
        start, end = date(2022, 10, 1), date(2023, 9, 30)
        annual = period._upsert_period(company, "annual", start, end, start, end)
        period._upsert_period(company, "quarter", date(2023, 7, 1), end, start, end)
        overview = self.env["rebuild.account.overview"].browse(company.id)
        self.env.flush_all()
        self.assertEqual(overview.open_annual_closing_id, annual)
        self.assertEqual(overview.annual_posted_move_count, 1)
        self.assertEqual(overview.annual_journal_count, 1)
        self.assertEqual(overview.annual_archived_journal_count, 1)
        self.assertGreaterEqual(overview.posted_move_count, 2)
        self.assertEqual(overview.journal_count, Journal.search_count([("company_id", "=", company.id)]))

        annual.state = "closed"
        self.env.flush_all()
        overview.invalidate_recordset()
        self.assertFalse(overview.open_annual_closing_id)
        self.assertEqual(overview.annual_posted_move_count, 0)

    def test_selected_annual_closing_retains_coverage_for_a_readonly_reviewer(self):
        company = self.company_data["company"]
        other = self.setup_other_company()
        start, end = date(2024, 10, 1), date(2025, 9, 30)
        periods = self.env["rebuild.account.closing.period"]
        annual = periods._upsert_period(company, "annual", start, end, start, end)
        quarter = periods._upsert_period(company, "quarter", date(2025, 7, 1), end, start, end)
        old_journal, current_journal = self.env["account.journal"].with_company(company).create([
            {"name": "Historical journal", "type": "general", "code": "HIST"},
            {"name": "Current journal", "type": "general", "code": "CURR"},
        ])

        def move(company_data, journal, posting_date, *, post=True):
            entry = self.env["account.move"].with_company(company_data["company"]).create({
                "journal_id": journal.id,
                "date": posting_date,
                "line_ids": [
                    Command.create({"account_id": company_data["default_account_expense"].id, "debit": 10}),
                    Command.create({"account_id": company_data["default_account_revenue"].id, "credit": 10}),
                ],
            })
            if post:
                entry.action_post()

        move(self.company_data, old_journal, start)
        move(self.company_data, old_journal, end)
        move(self.company_data, current_journal, end)
        move(self.company_data, current_journal, end, post=False)
        move(self.company_data, current_journal, date(2025, 10, 1))
        foreign_journal = self.env["account.journal"].with_company(other["company"]).create({
            "name": "Other company journal", "type": "general", "code": "OTHR",
        })
        move(other, foreign_journal, end)
        old_journal.active = False
        reviewer = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Annual scope reviewer",
            "login": "annual_scope_readonly",
            "company_id": company.id,
            "company_ids": [Command.set((company | other["company"]).ids)],
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id, self.env.ref("account.group_account_readonly").id,
            ])],
        })

        def coverage(period):
            row = period.with_user(reviewer).with_context(
                allowed_company_ids=(company | other["company"]).ids,
            ).read([
                "annual_posted_move_count", "annual_journal_count", "annual_archived_journal_count",
            ])[0]
            return (
                row["annual_posted_move_count"], row["annual_journal_count"], row["annual_archived_journal_count"],
            )

        for state in ("open", "closed", "archived"):
            annual.state = state
            self.assertEqual(coverage(annual), (3, 2, 1))
        self.assertEqual(coverage(quarter), (0, 0, 0))
