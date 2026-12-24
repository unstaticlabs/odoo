from datetime import date

from odoo import Command
from odoo.tests import HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install", "rebuild_account_migration_fec")
class TestFecDownloadCompany(HttpCase):
    """The file, and the lock it may set, belong to the company of the click.

    The browser opens the download as a plain link. That request carries no
    active company, so Odoo would fall back on the user's default company.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = "fec-download-company"
        cls.company_a, cls.company_b = cls.env["res.company"].create([
            {"name": "FEC default company"},
            {"name": "FEC active company"},
        ])
        for company, marker in (
            (cls.company_a, "FEC-MARKER-A"),
            (cls.company_b, "FEC-MARKER-B"),
        ):
            cls._post_marked_entry(company, marker)
        both = cls.company_a | cls.company_b
        groups = "account.group_account_manager,base.group_system"
        cls.user_both = new_test_user(
            cls.env, login="fec-two-companies", password=cls.password,
            company_id=cls.company_a.id, company_ids=[Command.set(both.ids)],
            groups=groups,
        )
        cls.user_b = new_test_user(
            cls.env, login="fec-one-company", password=cls.password,
            company_id=cls.company_b.id,
            company_ids=[Command.set(cls.company_b.ids)], groups=groups,
        )
        # A final file sets a lock date. The product guards that write with its
        # own permission, which is absent when this add-on is installed alone.
        irreversible = cls.env.ref(
            "usl_access_control.group_irreversible_actions",
            raise_if_not_found=False,
        )
        if irreversible:
            (cls.user_both | cls.user_b).group_ids = [Command.link(irreversible.id)]

    @classmethod
    def _post_marked_entry(cls, company, marker):
        expense, revenue = cls.env["account.account"].with_company(company).create([
            {
                "code": code, "name": name, "account_type": account_type,
                "company_ids": [Command.set(company.ids)],
            }
            for code, name, account_type in (
                ("698843", "Synthetic expense", "expense"),
                ("798843", "Synthetic revenue", "income"),
            )
        ])
        journal = cls.env["account.journal"].with_company(company).create({
            "name": marker, "code": "FXC", "type": "general",
            "company_id": company.id,
        })
        cls.env["account.move"].with_company(company).create({
            "journal_id": journal.id,
            "date": date(2026, 1, 12),
            "line_ids": [
                Command.create({"name": marker, "account_id": expense.id, "debit": 12}),
                Command.create({"name": marker, "account_id": revenue.id, "credit": 12}),
            ],
        }).action_post()

    def _wizard(self, user, active_companies, **values):
        """The dialog as the browser opens it, with its active companies."""
        return self.env["l10n_fr.fec.export.wizard"].with_user(user).with_context(
            allowed_company_ids=active_companies.ids,
        ).create({
            "date_from": "2026-01-01", "date_to": "2026-01-31",
            "test_file": True, **values,
        })

    def _download(self, user, url):
        self.authenticate(user.login, self.password)
        return self.url_open(url)

    def _locks(self):
        companies = self.company_a | self.company_b
        companies.invalidate_recordset(["fiscalyear_lock_date"])
        return companies.mapped("fiscalyear_lock_date")

    def test_active_company_wins_over_the_default_company(self):
        # Both are selected; the browser sends the active company first.
        wizard = self._wizard(self.user_both, self.company_b + self.company_a)
        self.assertEqual(self.user_both.company_id, self.company_a)
        self.assertEqual(wizard.rebuild_included_entry_count, 1)
        response = self._download(
            self.user_both, wizard.create_fec_report_action()["url"],
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"FEC-MARKER-B", response.content)
        self.assertNotIn(b"FEC-MARKER-A", response.content)
        self.assertEqual(self._locks(), [False, False])

    def test_company_is_the_one_active_when_generate_is_clicked(self):
        wizard = self._wizard(self.user_both, self.company_b)
        url = wizard.with_context(
            allowed_company_ids=self.company_a.ids,
        ).create_fec_report_action()["url"]
        response = self._download(self.user_both, url)
        self.assertIn(b"FEC-MARKER-A", response.content)
        self.assertNotIn(b"FEC-MARKER-B", response.content)

    def test_final_file_locks_only_the_exported_company(self):
        wizard = self._wizard(self.user_both, self.company_b, test_file=False)
        response = self._download(
            self.user_both, wizard.create_fec_report_action()["url"],
        )
        self.assertIn(b"FEC-MARKER-B", response.content)
        self.assertNotIn(b"FEC-MARKER-A", response.content)
        self.assertEqual(self._locks(), [False, date(2026, 1, 31)])

    def test_final_file_of_a_closing_locks_the_closing_company(self):
        """The closing company is chosen on the dialog while A is active."""
        wizard = self._wizard(
            self.user_both, self.company_a, test_file=False,
            rebuild_closing_company_id=self.company_b.id,
        )
        response = self._download(
            self.user_both, wizard.create_fec_report_action()["url"],
        )
        self.assertIn(b"FEC-MARKER-B", response.content)
        self.assertNotIn(b"FEC-MARKER-A", response.content)
        self.assertEqual(self._locks(), [False, date(2026, 1, 31)])

    def test_user_of_one_company_exports_that_company(self):
        wizard = self._wizard(self.user_b, self.company_b)
        response = self._download(
            self.user_b, wizard.create_fec_report_action()["url"],
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"FEC-MARKER-B", response.content)
        self.assertNotIn(b"FEC-MARKER-A", response.content)

    def test_lost_access_to_the_company_refuses_file_and_lock(self):
        wizard = self._wizard(self.user_both, self.company_b, test_file=False)
        url = wizard.create_fec_report_action()["url"]
        self.user_both.company_ids = [Command.set(self.company_a.ids)]
        response = self._download(self.user_both, url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(b"JournalCode|", response.content)
        self.assertEqual(self._locks(), [False, False])

    def _assert_link_is_refused(self, wizard):
        response = self._download(
            self.user_both, f"/usl/accounting/fec/{wizard.id}",
        )
        self.assertIn(b"The company to export is unknown", response.content)
        self.assertNotIn(b"JournalCode|", response.content)
        self.assertNotIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertEqual(self._locks(), [False, False])

    def test_dialog_without_a_recorded_company_is_refused(self):
        """The link of a dialog on which nobody selected Generate."""
        wizard = self._wizard(self.user_both, self.company_b, test_file=False)
        self.assertFalse(wizard.rebuild_export_company_ids)
        self._assert_link_is_refused(wizard)

    def test_dialog_opened_before_the_upgrade_is_refused(self):
        """The upgrade adds the column on existing rows and must not fill it."""
        wizard = self._wizard(self.user_both, self.company_b, test_file=False)
        self.env.flush_all()
        self.env.cr.execute(
            "ALTER TABLE l10n_fr_fec_export_wizard DROP COLUMN rebuild_export_company_ids",
        )
        self.env.invalidate_all()
        self.registry.init_models(
            self.env.cr, [wizard._name], {"module": "rebuild_account_migration"},
            install=False,
        )
        self.env.cr.execute(
            "SELECT rebuild_export_company_ids FROM l10n_fr_fec_export_wizard WHERE id = %s",
            [wizard.id],
        )
        self.assertEqual(self.env.cr.fetchone(), (None,))
        self._assert_link_is_refused(wizard)
