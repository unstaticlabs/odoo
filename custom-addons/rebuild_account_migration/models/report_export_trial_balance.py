"""Trial balance openings presented like the FEC, from the unchanged ledger.

The posted ledger keeps classes 6 and 7 open across fiscal years: their raw
opening balance is the whole history. A fiscal-year trial balance reads better
and matches the FEC when those accounts open at zero for the year and the prior
years' result sits on one opening line of the unaffected-earnings account.
Nothing is posted and no stored accounting data changes; the raw
``_trial_balance_rows`` stay available to the statements that rely on them.
"""

from decimal import Decimal

from odoo import fields, models

from .report_export_wizard import _amount, _amount_text

ZERO = Decimal("0.00")


class RebuildAccountReportExportWizard(models.TransientModel):
    _inherit = "rebuild.account.report.export.wizard"

    def _report_rows_single(self):
        if self.report_type == "trial_balance":
            return self._trial_balance_presented_rows()
        return super()._report_rows_single()

    def _trial_balance_unaffected_account(self):
        """The account the FEC uses for its synthetic opening line."""
        Account = self.env["account.account"].with_company(self.company_id)
        return Account.search([
            *Account._check_company_domain(self.company_id),
            ("account_type", "=", "equity_unaffected"),
        ], order="code desc", limit=1)

    def _trial_balance_prior_years_result(self, rows):
        """Balance of each result account before the fiscal year opened."""
        fiscal_from, _fiscal_to = self.company_id.rebuild_compute_fiscalyear_dates(self.date_from)
        if fiscal_from >= self.date_from:
            return {row["account_id"]: _amount(row["opening_balance"]) for row in rows}
        fiscal = self.new(self._report_clone_values(self.company_id, fiscal_from, self.date_to))
        return {
            row["account_id"]: _amount(row["opening_balance"])
            for row in fiscal._trial_balance_rows()
        }

    def _trial_balance_presented_rows(self):
        """Raw rows with classes 6/7 opened at zero and the result moved to 999999."""
        self.ensure_one()
        rows = self._trial_balance_rows()
        for row in rows:
            row["ledger_opening_balance"] = row["opening_balance"]
            row["opening_reclassification"] = _amount_text(ZERO)
        target = self._trial_balance_unaffected_account()
        if not target:
            return rows
        prior = self._trial_balance_prior_years_result(rows)
        moved = ZERO
        for row in rows:
            if not str(row["account_type"] or "").startswith(("income", "expense")):
                continue
            amount = prior.get(row["account_id"], ZERO)
            if not amount:
                continue
            row["opening_balance"] = _amount_text(_amount(row["opening_balance"]) - amount)
            row["closing_balance"] = _amount_text(_amount(row["closing_balance"]) - amount)
            row["opening_reclassification"] = _amount_text(-amount)
            moved += amount
        if not moved:
            return rows
        if self.account_ids and target not in self.account_ids:
            # The filtered report does not show the technical account; the
            # reclassification stays readable on the result rows.
            return rows
        row = next((item for item in rows if item["account_id"] == str(target.id)), None)
        if row is None:
            row = self._trial_balance_synthetic_row(target)
            rows.append(row)
            rows.sort(key=lambda item: item["account_code"])
        row["opening_balance"] = _amount_text(_amount(row["opening_balance"]) + moved)
        row["closing_balance"] = _amount_text(_amount(row["closing_balance"]) + moved)
        row["opening_reclassification"] = _amount_text(moved)
        return rows

    def _trial_balance_synthetic_row(self, account):
        account = account.with_context(lang="fr_FR")
        zero = _amount_text(ZERO)
        return {
            "account_code": account.code or "",
            "account_name": account.name or "",
            "account_id": str(account.id),
            "account_type": account.account_type,
            "source_account_id": str(account.id),
            "move_line_count": "0",
            "opening_balance": zero,
            "debit": zero,
            "credit": zero,
            "movement": zero,
            "balance": zero,
            "closing_balance": zero,
            "ledger_opening_balance": zero,
            "opening_reclassification": zero,
            "section": self._account_class_label(account.code),
        }

    def _xlsx_opening_reconciliation_sheet(self, workbook, formats, rows, metadata):
        """List how each opening moved, so the ledger history stays readable."""
        detail = [
            row for row in rows
            if row.get("account_code")
            and row.get("is_group") not in (True, "true")
            and row.get("hierarchy_kind") != "pcg_group"
            and row.get("opening_reclassification") not in (None, "")
            and (_amount(row["opening_reclassification"]) or _amount(row.get("ledger_opening_balance")))
        ]
        if not any(_amount(row["opening_reclassification"]) for row in detail):
            return
        target = next((
            row["account_code"] for row in detail
            if row.get("account_type") == "equity_unaffected"
            and _amount(row["opening_reclassification"])
        ), "")
        sheet = workbook.add_worksheet("Rapprochement ouvertures")
        sheet.hide_gridlines(2)
        last_column = 5
        sheet.merge_range(0, 0, 0, last_column, "Rapprochement des ouvertures", formats["title"])
        sheet.merge_range(
            1, 0, 1, last_column,
            "Le grand livre garde les comptes de charges et de produits ouverts avec les exercices "
            "antérieurs. Cette balance ouvre ces comptes à zéro pour l'exercice et porte le résultat "
            f"antérieur sur une seule ligne d'ouverture du compte {target}, comme le FEC. "
            "Aucune écriture n'est modifiée ni passée.",
            formats["subtitle"],
        )
        sheet.set_row(1, 48)
        headers = [
            ("account_code", "Compte"),
            ("account_name", "Libellé"),
            ("ledger_opening_balance", "Ouverture du grand livre"),
            ("opening_reclassification", "Reclassement vers l'ouverture du résultat antérieur"),
            ("opening_balance", "Ouverture présentée"),
            ("closing_balance", "Clôture présentée"),
        ]
        for column, (_field, label) in enumerate(headers):
            sheet.write(3, column, label, formats["header"])
        scale = metadata["display_unit_factor"]
        places = metadata["amount_decimal_places"]
        for index, row in enumerate(detail, start=4):
            for column, (field, _label) in enumerate(headers):
                self._xlsx_write_value(
                    sheet, index, column, row.get(field), formats, field, "detail", scale, places,
                )
        total_row = 4 + len(detail)
        sheet.write(total_row, 0, "Total", formats["total_body"])
        sheet.write_blank(total_row, 1, None, formats["total_body"])
        for column, (field, _label) in enumerate(headers[2:5], start=2):
            total = sum((_amount(row.get(field)) for row in detail), ZERO)
            self._xlsx_write_value(
                sheet, total_row, column, _amount_text(total), formats, field, "total", scale, places,
            )
        sheet.write_blank(total_row, last_column, None, formats["total_body"])
        sheet.set_column(0, 0, 12)
        sheet.set_column(1, 1, 40)
        sheet.set_column(2, last_column, 24)
        sheet.set_row(3, 48)
        sheet.freeze_panes(4, 0)
        sheet.set_landscape()
        sheet.fit_to_pages(1, 0)
