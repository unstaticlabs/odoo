import csv
import io
import re
from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_fr_account.wizard.account_fr_fec_export_wizard import (
    L10n_FrFecExportWizard as FrFecExportWizard,
)
from odoo.exceptions import UserError
from odoo.tests import HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install", "rebuild_account_migration_fec")
class TestFecExport(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = "fec-download"
        cls.user = new_test_user(
            cls.env,
            login="fec-download-user",
            password=cls.password,
            company_id=cls.env.company.id,
            company_ids=[Command.set(cls.env.company.ids)],
            groups="account.group_account_manager",
        )
        cls.wizard = cls.env["l10n_fr.fec.export.wizard"].with_user(
            cls.user,
        ).create({
            "date_from": "2026-01-01",
            "date_to": "2026-01-31",
            "test_file": True,
            "export_type": "official",
        })

    def test_generate_action_downloads_streamed_fec(self):
        action = self.wizard.with_user(self.user).create_fec_report_action()
        self.assertEqual(action["type"], "ir.actions.act_url")
        self.assertEqual(action["target"], "self")

        self.authenticate(self.user.login, self.password)
        response = self.url_open(action["url"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        self.assertIn("FEC20260131", response.headers["Content-Disposition"])
        self.assertNotIn(".txt", response.headers["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"JournalCode|JournalLib|"))

    def test_fec_uses_company_retained_earnings_despite_foreign_account(self):
        # Renamed from ``test_fec_repairs_...``: the fork no longer repairs the
        # row. Odoo (de4a22710c5f) now picks the exporting company's own
        # account, and this test keeps proving that outcome.
        company = self.env.company
        Account = self.env["account.account"]
        retained_earnings_accounts = Account.with_company(company).search([
            *Account._check_company_domain(company),
            ("account_type", "=", "equity_unaffected"),
        ], order="code desc")
        retained_earnings = next(
            (
                account
                for account in retained_earnings_accounts
                if re.match(r"^\d{3}", account.code or "")
            ),
            False,
        )
        if not retained_earnings:
            retained_earnings = Account.with_company(company).create({
                "name": "Affectation du résultat",
                "code": "129999",
                "account_type": "equity_unaffected",
                "company_ids": [Command.set(company.ids)],
            })
        foreign_company = self.env["res.company"].create({
            "name": "FEC foreign-company regression fixture",
        })
        Account.with_company(foreign_company).create({
            "name": "Foreign retained earnings",
            "code": "999999",
            "account_type": "equity_unaffected",
            "company_ids": [Command.set(foreign_company.ids)],
        })
        wizard = self.env["l10n_fr.fec.export.wizard"].sudo().with_company(
            company,
        ).with_context(
            allowed_company_ids=company.ids,
            fec_test_mode=True,
        ).create({
            "date_from": "2026-01-01",
            "date_to": "2026-01-31",
            "test_file": True,
            "export_type": "official",
        })
        opening_result = [
            "OUV", "Balance initiale", "OUVERTURE/2026", "20260101",
            "120/129", "Bénéfice (perte) reporté(e)", "", "", "-",
            "20260101", "Balance initiale", "0,00", "100,00", "", "",
            "20260101", "", "",
        ]

        with patch.object(
            type(wizard),
            "_do_query_unaffected_earnings",
            return_value=opening_result,
        ):
            result = wizard.generate_fec()
            content = b"".join(result["file_content"])

        rows = list(csv.reader(
            io.StringIO(content.decode("utf-8-sig")),
            delimiter="|",
        ))
        opening_rows = [
            row
            for row in rows[1:]
            if row[0] == "OUV"
            and row[2] == "OUVERTURE/2026"
            and row[10] == "Balance initiale"
            and row[12].strip() == "100,00"
        ]
        self.assertEqual(len(opening_rows), 1)
        self.assertEqual(opening_rows[0][4], retained_earnings.code)
        self.assertEqual(opening_rows[0][5], retained_earnings.name)
        self.assertTrue(all(re.match(r"^\d{3}", row[4]) for row in rows[1:]))
        self.assertFalse(result["file_name"].endswith(".txt"))

    def _shared_account_without_code(self, company):
        """An unaffected-earnings account of ``company`` that has no code for it."""
        foreign_company = self.env["res.company"].create({
            "name": "FEC shared-account regression fixture",
        })
        shared = self.env["account.account"].with_company(foreign_company).create({
            "name": "Shared retained earnings",
            "code": "998877",
            "account_type": "equity_unaffected",
            "company_ids": [Command.set(foreign_company.ids)],
        })
        shared.write({"company_ids": [Command.link(company.id)]})
        self.assertFalse(shared.with_company(company).code)
        return shared

    def test_fec_refuses_shared_retained_earnings_account_without_code(self):
        """Odoo would write ``False`` as the account number: refuse up front.

        The check runs in ``generate_fec`` itself, before Odoo can write a lock
        date and before any byte of the file exists.
        """
        company = self.env.company
        shared = self._shared_account_without_code(company)
        wizard = self.env["l10n_fr.fec.export.wizard"].sudo().with_company(
            company,
        ).with_context(
            allowed_company_ids=company.ids,
            fec_test_mode=True,
        ).create({
            "date_from": "2026-01-01",
            "date_to": "2026-01-31",
            "test_file": True,
            "export_type": "official",
        })
        with self.assertRaises(UserError) as caught:
            wizard.generate_fec()
        message = str(caught.exception)
        self.assertIn(shared.name, message)
        self.assertIn(company.display_name, message)
        self.assertIn("code", message)

    def test_fec_download_refuses_before_lock_or_bytes(self):
        """The Generate journey fails cleanly: no file bytes, no lock date moved."""
        company = self.env.company
        self._shared_account_without_code(company)
        accounts = self.env["account.account"].with_company(company)
        asset, revenue = accounts.create([
            {"code": code, "name": label, "account_type": account_type, "company_ids": [Command.set(company.ids)]}
            for code, label, account_type in (
                ("598842", "Synthetic asset", "asset_current"), ("798842", "Synthetic revenue", "income"),
            )
        ])
        journal = self.env["account.journal"].with_company(company).create({
            "name": "Synthetic prior year", "code": "FXP", "type": "general",
        })
        # A real 2025 result (40 of revenue against a balance-sheet account),
        # so Odoo would write an opening retained-earnings row with the
        # shared account's empty code as its number.
        self.env["account.move"].with_company(company).create({
            "journal_id": journal.id, "date": date(2025, 6, 1),
            "line_ids": [
                Command.create({"name": "prior", "account_id": asset.id, "debit": 40}),
                Command.create({"name": "prior", "account_id": revenue.id, "credit": 40}),
            ],
        }).action_post()
        # An official file moves the fiscal-year lock date, which takes an
        # administrator: that is the write this check must precede.
        administrator = new_test_user(
            self.env,
            login="fec-lock-administrator",
            password=self.password,
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
            groups="account.group_account_manager,base.group_system",
        )
        wizard = self.env["l10n_fr.fec.export.wizard"].with_user(administrator).create({
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
            "test_file": False,
        })
        self.assertFalse(wizard.test_file)
        locks_before = (company.fiscalyear_lock_date, company.tax_lock_date)
        # The button itself refuses (see the dialog test). Record the company as
        # the button does, to prove that the link repeats the check.
        wizard.rebuild_export_company_ids = company.ids
        url = f"/usl/accounting/fec/{wizard.id}"
        self.authenticate(administrator.login, self.password)
        response = self.url_open(url)
        self.assertNotIn(b"JournalCode|", response.content)
        self.assertNotIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertIn(company.name.encode(), response.content)
        self.assertIn(b"Shared retained earnings", response.content)
        company.invalidate_recordset(["fiscalyear_lock_date", "tax_lock_date"])
        self.assertEqual((company.fiscalyear_lock_date, company.tax_lock_date), locks_before)

    def test_generate_button_refuses_with_a_dialog_error(self):
        """Generate raises on the wizard itself, so the dialog shows and it stays open.

        There is no prior-year result here: the refusal does not depend on one.
        """
        company = self.env.company
        shared = self._shared_account_without_code(company)
        wizard = self.env["l10n_fr.fec.export.wizard"].with_user(self.user).create({
            "date_from": "2026-01-01", "date_to": "2026-12-31", "test_file": True,
        })
        with self.assertRaises(UserError) as caught:
            wizard.create_fec_report_action()
        self.assertIn(shared.name, str(caught.exception))
        self.assertIn(company.display_name, str(caught.exception))

    def test_closing_company_without_account_code_is_refused(self):
        """The check judges the closing company, not the browser's company."""
        company_a = self.env.company
        company_b = self.env["res.company"].create({"name": "Close B uncoded account"})
        self.user.company_ids = [Command.set((company_a | company_b).ids)]
        shared = self._shared_account_without_code(company_b)
        self.assertFalse(self.env["account.account"].with_company(company_a).search([
            ("id", "=", shared.id), *self.env["account.account"]._check_company_domain(company_a),
        ]))
        start, end = date(2026, 1, 1), date(2026, 1, 31)
        period = self.env["rebuild.account.closing.period"]._upsert_period(
            company_b, "month", start, end, start, date(2026, 12, 31),
        )
        control = self.env["rebuild.account.closing.control"]._upsert(period, "fec", period._control_fec())
        action = control.with_user(self.user).with_context(
            allowed_company_ids=(company_a | company_b).ids,
        ).action_open_records()
        wizard = self.env[action["res_model"]].with_user(self.user).with_context(action["context"]).create({})
        self.assertEqual(wizard.rebuild_closing_company_id, company_b)
        with self.assertRaises(UserError) as caught:
            wizard.create_fec_report_action()
        self.assertIn(company_b.display_name, str(caught.exception))
        # The button refused before it recorded a company. Record the active one
        # to prove that the link also judges the closing company.
        wizard.rebuild_export_company_ids = company_a.ids
        self.authenticate(self.user.login, self.password)
        download = self.url_open(f"/usl/accounting/fec/{wizard.id}")
        self.assertNotIn(b"JournalCode|", download.content)
        self.assertIn(company_b.name.encode(), download.content)

    def _closing_fec_control(self, company):
        start, end = date(2026, 1, 1), date(2026, 1, 31)
        period = self.env["rebuild.account.closing.period"]._upsert_period(
            company, "month", start, end, start, date(2026, 12, 31),
        )
        return self.env["rebuild.account.closing.control"]._upsert(
            period, "fec", period._control_fec(),
        )

    def test_closing_control_fails_for_the_company_the_export_refuses(self):
        """The control runs the export's own check and shows its message."""
        self.env["res.lang"]._activate_lang("fr_FR")
        company = self.env["res.company"].create({"name": "Close uncoded control"})
        shared = self._shared_account_without_code(company)
        with self.assertRaises(UserError) as refused:
            self.env["l10n_fr.fec.export.wizard"].with_company(company).with_context(
                allowed_company_ids=company.ids, lang="fr_FR",
            )._rebuild_check_unaffected_earnings_account_code()
        control = self._closing_fec_control(company)
        self.assertEqual(control.status, "block")
        self.assertEqual(control.record_count, 1)
        french = control.with_context(lang="fr_FR")
        self.assertIn(refused.exception.args[0], french.review_finding)
        self.assertIn(shared.name, french.review_finding)
        self.assertIn("n’a pas de code", french.review_finding)
        self.assertIn("has no code", control.with_context(lang="en_US").review_finding)

    def test_closing_control_stays_green_for_a_configured_company(self):
        company = self.env.company
        account = self.env["account.account"].search([
            *self.env["account.account"]._check_company_domain(company),
            ("account_type", "=", "equity_unaffected"),
        ], order="code desc", limit=1)
        self.assertTrue(account.code, "the fixture company must be configured")
        control = self._closing_fec_control(company)
        self.assertEqual(control.status, "pass")
        self.assertEqual(control.record_count, 0)

    def test_fec_stream_error_names_the_entry_and_account(self):
        wizard = self.env["l10n_fr.fec.export.wizard"].sudo().create({
            "date_from": "2026-01-01", "date_to": "2026-01-31", "test_file": True,
        })
        header = b"|".join(b"c%d" % index for index in range(18)) + b"\r\n"
        row = [
            "ACH", "Achats", "ACH/2026/0007", "20260105", "ABC", "Compte sans numero",
            "", "", "-", "20260105", "libelle", "1,00", "0,00", "", "", "20260105", "", "",
        ]
        source = iter([header, "|".join(row).encode() + b"\r\n"])
        with patch.object(
            FrFecExportWizard, "_get_fec_stream", return_value=source,
        ), self.assertRaises(UserError) as caught:
            list(wizard._get_fec_stream())
        message = str(caught.exception)
        self.assertIn("ACH/2026/0007", message)
        self.assertIn("Compte sans numero", message)

    def test_closing_company_survives_the_http_download(self):
        """An accountant's default company A differs from the open B closing."""
        company_a = self.env.company
        company_b = self.env["res.company"].create({"name": "Close B test company"})
        self.user.company_ids = [Command.set((company_a | company_b).ids)]
        for company, marker in ((company_a, "FEC-MARKER-A"), (company_b, "FEC-MARKER-B")):
            accounts = self.env["account.account"].with_company(company)
            expense, revenue = accounts.create([
                {"code": code, "name": label, "account_type": account_type, "company_ids": [Command.set(company.ids)]}
                for code, label, account_type in (
                    ("698841", "Synthetic expense", "expense"), ("798841", "Synthetic revenue", "income"),
                )
            ])
            journal = self.env["account.journal"].with_company(company).create({
                "name": "Synthetic " + marker, "code": "FXQ", "type": "general",
            })
            move = self.env["account.move"].with_company(company).create({
                "journal_id": journal.id, "date": date(2026, 1, 12),
                "line_ids": [
                    Command.create({"name": marker, "account_id": expense.id, "debit": 12}),
                    Command.create({"name": marker, "account_id": revenue.id, "credit": 12}),
                ],
            })
            move.action_post()
        start, end = date(2026, 1, 1), date(2026, 1, 31)
        period = self.env["rebuild.account.closing.period"]._upsert_period(
            company_b, "month", start, end, start, date(2026, 12, 31),
        )
        control = self.env["rebuild.account.closing.control"]._upsert(period, "fec", period._control_fec())
        action = control.with_user(self.user).with_context(allowed_company_ids=(company_a | company_b).ids).action_open_records()
        wizard = self.env[action["res_model"]].with_user(self.user).with_context(action["context"]).create({})
        self.assertTrue(wizard.test_file)
        locks_before = [company_a.fiscalyear_lock_date, company_b.fiscalyear_lock_date]
        url = wizard.create_fec_report_action()["url"]
        self.authenticate(self.user.login, self.password)
        download = self.url_open(url)
        self.assertEqual(download.status_code, 200)
        self.assertIn("attachment;", download.headers["Content-Disposition"])
        self.assertIn(b"FEC-MARKER-B", download.content)
        self.assertNotIn(b"FEC-MARKER-A", download.content)
        (company_a | company_b).invalidate_recordset(["fiscalyear_lock_date"])
        self.assertEqual([company_a.fiscalyear_lock_date, company_b.fiscalyear_lock_date], locks_before)

        # Company membership can change between opening the wizard and downloading.
        self.user.company_ids = [Command.set(company_a.ids)]
        after_access_change = self.url_open(url)
        self.assertEqual(after_access_change.status_code, 403)
        self.assertNotIn(b"JournalCode|", after_access_change.content)
