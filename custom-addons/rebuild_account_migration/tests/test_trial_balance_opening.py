"""Trial balance openings follow the FEC: invented ledgers, no real figures."""

import csv
import hashlib
import io
import json
import zipfile
from decimal import Decimal

from odoo import Command
from odoo.tests import TransactionCase, tagged

UNAFFECTED = '999999'


@tagged('post_install', '-at_install', 'trial_balance_opening')
class TestTrialBalanceOpening(TransactionCase):
    """A fiscal year opens classes 6/7 at zero; the prior result sits on 999999."""

    def _fixture(self, name='Synthetic opening company'):
        company = self.env['res.company'].create({
            'name': name, 'currency_id': self.env.ref('base.EUR').id,
            'fiscalyear_last_day': 30, 'fiscalyear_last_month': '9',
        })
        own = self.env(context={**self.env.context, 'allowed_company_ids': company.ids})
        accounts = {}
        for key, code, kind in [
            ('cash', '512900', 'asset_cash'),
            ('income', '706900', 'income'),
            ('expense', '606900', 'expense'),
            ('reserve', '106900', 'equity'),
            ('unaffected', UNAFFECTED, 'equity_unaffected'),
        ]:
            accounts[key] = own['account.account'].with_company(company).create({
                'name': 'Synthetic ' + key, 'code': code, 'account_type': kind,
                'company_ids': [Command.set(company.ids)],
            })
        journal = own['account.journal'].with_company(company).create({
            'name': 'Synthetic opening ledger', 'code': 'TBQA', 'type': 'general',
            'company_id': company.id,
        })
        return company, own, accounts, journal

    def _post(self, fixture, when, balances):
        company, own, accounts, journal = fixture
        move = own['account.move'].with_company(company).create({
            'date': when, 'journal_id': journal.id,
            'line_ids': [Command.create({
                'name': 'Synthetic opening evidence', 'account_id': accounts[key].id,
                'debit': max(amount, 0), 'credit': max(-amount, 0),
            }) for key, amount in balances.items() if amount],
        })
        move.action_post()
        return move

    def _two_years(self, fixture, allocated):
        # Prior fiscal year: income 100, expense 40, so a profit of 60.
        self._post(fixture, '2030-02-10', {'cash': 100, 'income': -100})
        self._post(fixture, '2030-03-10', {'expense': 40, 'cash': -40})
        # Current fiscal year: income 30, expense 10.
        self._post(fixture, '2030-11-15', {'cash': 30, 'income': -30})
        self._post(fixture, '2030-12-10', {'expense': 10, 'cash': -10})
        if allocated:
            self._post(fixture, '2031-03-20', {'unaffected': 60, 'reserve': -60})

    def _wizard(self, fixture, report='trial_balance', companies=None, **values):
        company, own, _accounts, _journal = fixture
        companies = companies or company
        return own['rebuild.account.report.export.wizard'].with_company(company).with_context(
            allowed_company_ids=companies.ids,
        ).create({
            'company_id': company.id, 'company_ids': [Command.set(companies.ids)],
            'report_type': report, 'date_from': '2030-10-01', 'date_to': '2031-09-30',
            'target_move': 'posted', 'group_by': 'none', **values,
        })

    def _by_code(self, rows):
        return {row['account_code']: row for row in rows if row.get('account_code')}

    def _amounts(self, row, *keys):
        return tuple(Decimal(row[key]) for key in keys)

    def _ledger_fingerprint(self, fixture):
        company, own, _accounts, _journal = fixture
        values = own['account.move.line'].search([
            ('company_id', '=', company.id),
        ], order='id').read(['account_id', 'move_id', 'date', 'debit', 'credit', 'balance'])
        return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()

    def test_prior_result_opens_on_the_unaffected_account_before_allocation(self):
        fixture = self._fixture()
        self._two_years(fixture, allocated=False)
        rows = self._by_code(self._wizard(fixture)._report_rows())
        self.assertEqual(self._amounts(rows['706900'], 'opening_balance', 'closing_balance'),
                         (Decimal('0'), Decimal('-30')))
        self.assertEqual(self._amounts(rows['606900'], 'opening_balance', 'closing_balance'),
                         (Decimal('0'), Decimal('10')))
        self.assertEqual(self._amounts(rows[UNAFFECTED], 'opening_balance', 'debit', 'credit', 'closing_balance'),
                         (Decimal('-60'), Decimal('0'), Decimal('0'), Decimal('-60')))
        self.assertEqual(self._amounts(rows['512900'], 'opening_balance', 'closing_balance'),
                         (Decimal('60'), Decimal('80')))
        for key in ('opening_balance', 'closing_balance'):
            self.assertEqual(sum(Decimal(row[key]) for row in rows.values()), Decimal('0'), key)

    def test_unaffected_account_closes_at_zero_once_the_allocation_is_booked(self):
        fixture = self._fixture()
        self._two_years(fixture, allocated=True)
        rows = self._by_code(self._wizard(fixture)._report_rows())
        self.assertEqual(self._amounts(rows[UNAFFECTED], 'opening_balance', 'debit', 'credit', 'closing_balance'),
                         (Decimal('-60'), Decimal('60'), Decimal('0'), Decimal('0')))
        self.assertEqual(Decimal(rows['706900']['closing_balance']), Decimal('-30'))
        self.assertEqual(Decimal(rows['606900']['closing_balance']), Decimal('10'))

    def test_history_stays_readable_in_the_reconciliation_fields(self):
        fixture = self._fixture()
        self._two_years(fixture, allocated=False)
        rows = self._by_code(self._wizard(fixture)._report_rows())
        self.assertEqual(Decimal(rows['706900']['ledger_opening_balance']), Decimal('-100'))
        self.assertEqual(Decimal(rows['706900']['opening_reclassification']), Decimal('100'))
        self.assertEqual(Decimal(rows['606900']['ledger_opening_balance']), Decimal('40'))
        self.assertEqual(Decimal(rows['606900']['opening_reclassification']), Decimal('-40'))
        self.assertEqual(Decimal(rows[UNAFFECTED]['opening_reclassification']), Decimal('-60'))
        self.assertEqual(sum(Decimal(row['opening_reclassification']) for row in rows.values()), Decimal('0'))
        self.assertEqual(Decimal(rows['512900']['opening_reclassification']), Decimal('0'))

    def test_trial_balance_and_fec_agree_account_by_account(self):
        fixture = self._fixture()
        self._two_years(fixture, allocated=True)
        tb = self._by_code(self._wizard(fixture)._report_rows())
        payload = self._wizard(fixture, 'fec', export_format='txt', fec_test_mode=True)._fec_export_payload()
        reader = csv.reader(io.StringIO(payload[0].decode('utf-8-sig')), delimiter='|')
        next(reader)
        fec = {}
        for line in reader:
            account = fec.setdefault(line[4], {'opening': Decimal(0), 'debit': Decimal(0), 'credit': Decimal(0)})
            debit, credit = (Decimal(line[11].replace(',', '.')), Decimal(line[12].replace(',', '.')))
            if line[0] == 'OUV':
                account['opening'] += debit - credit
            else:
                account['debit'] += debit
                account['credit'] += credit
        for code, row in tb.items():
            expected = fec.get(code, {'opening': Decimal(0), 'debit': Decimal(0), 'credit': Decimal(0)})
            with self.subTest(account=code):
                self.assertEqual(Decimal(row['opening_balance']), expected['opening'])
                self.assertEqual(Decimal(row['debit']), expected['debit'])
                self.assertEqual(Decimal(row['credit']), expected['credit'])
                self.assertEqual(Decimal(row['closing_balance']),
                                 expected['opening'] + expected['debit'] - expected['credit'])

    def test_company_without_a_prior_year_is_unchanged(self):
        fixture = self._fixture('Synthetic first year company')
        self._post(fixture, '2030-11-15', {'cash': 30, 'income': -30})
        self._post(fixture, '2030-12-10', {'expense': 10, 'cash': -10})
        wizard = self._wizard(fixture)
        rows = self._by_code(wizard._report_rows())
        raw = self._by_code(wizard._trial_balance_rows())
        self.assertNotIn(UNAFFECTED, rows)
        for code, row in raw.items():
            for key in ('opening_balance', 'debit', 'credit', 'closing_balance'):
                self.assertEqual(Decimal(rows[code][key]), Decimal(row[key]), (code, key))
            self.assertEqual(Decimal(rows[code]['opening_reclassification']), Decimal('0'))

    def test_period_inside_the_year_keeps_the_year_to_date_opening(self):
        fixture = self._fixture()
        self._two_years(fixture, allocated=False)
        rows = self._by_code(self._wizard(fixture, date_from='2030-12-01')._report_rows())
        self.assertEqual(self._amounts(rows['706900'], 'opening_balance', 'closing_balance'),
                         (Decimal('-30'), Decimal('-30')))
        self.assertEqual(self._amounts(rows['606900'], 'opening_balance', 'debit', 'closing_balance'),
                         (Decimal('0'), Decimal('10'), Decimal('10')))
        self.assertEqual(Decimal(rows[UNAFFECTED]['opening_balance']), Decimal('-60'))

    def test_companies_stay_separate_and_add_up_when_combined(self):
        first = self._fixture('Synthetic opening company one')
        second = self._fixture('Synthetic opening company two')
        self._two_years(first, allocated=False)
        self._post(second, '2030-02-10', {'cash': 25, 'income': -25})
        self._post(second, '2030-11-15', {'cash': 5, 'income': -5})
        alone = self._by_code(self._wizard(first)._report_rows())
        self.assertEqual(Decimal(alone[UNAFFECTED]['opening_balance']), Decimal('-60'))
        other = self._by_code(self._wizard(second)._report_rows())
        self.assertEqual(Decimal(other[UNAFFECTED]['opening_balance']), Decimal('-25'))
        both = first[0] | second[0]
        combined = self._by_code(self._wizard(first, companies=both)._report_rows())
        self.assertEqual(Decimal(combined[UNAFFECTED]['opening_balance']), Decimal('-85'))
        self.assertEqual(Decimal(combined['706900']['opening_balance']), Decimal('0'))
        self.assertEqual(Decimal(combined['706900']['closing_balance']), Decimal('-35'))

    def test_posted_ledger_and_raw_rows_are_untouched(self):
        fixture = self._fixture()
        self._two_years(fixture, allocated=False)
        before = self._ledger_fingerprint(fixture)
        wizard = self._wizard(fixture)
        wizard._report_rows()
        raw = self._by_code(wizard._trial_balance_rows())
        # The balance sheet and the French statements still read the historical opening.
        self.assertEqual(Decimal(raw['706900']['opening_balance']), Decimal('-100'))
        self.assertEqual(self._ledger_fingerprint(fixture), before)

    def test_xlsx_carries_a_reconciliation_sheet_only_when_openings_moved(self):
        def sheets(payload):
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                return archive.read('xl/workbook.xml').decode(), archive.read('xl/sharedStrings.xml').decode()

        fixture = self._fixture()
        self._two_years(fixture, allocated=False)
        wizard = self._wizard(fixture)
        workbook, strings = sheets(wizard._xlsx_payload(wizard._report_rows()))
        self.assertIn('Rapprochement ouvertures', workbook)
        self.assertIn('Synthetic income', strings)
        first_year = self._fixture('Synthetic first year company')
        self._post(first_year, '2030-11-15', {'cash': 30, 'income': -30})
        wizard = self._wizard(first_year)
        workbook, _strings = sheets(wizard._xlsx_payload(wizard._report_rows()))
        self.assertNotIn('Rapprochement ouvertures', workbook)
