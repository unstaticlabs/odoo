---
title: Reports and filters
type: explanation
description: Why report scope, display choices and source evidence must agree before figures are compared.
lang: en
persona: accountant
app: Accounting
models:
  - account.report
generated: false
source:
  - custom-addons/rebuild_account_migration/models/report_definition.py
  - custom-addons/rebuild_account_migration/models/report_export_wizard.py
  - custom-addons/rebuild_account_migration/models/report_export_xlsx.py
  - custom-addons/rebuild_account_migration/models/report_views.py
  - custom-addons/rebuild_account_migration/models/report_export_french.py
---

# Reports and Filters

A report is a view of accounting on a particular scope, not a second ledger.
Comparisons are meaningful only when the companies, dates, financial filters
and posting basis agree. The task guides cover
[exports and FEC](../how-to/export-reports-and-fec.md) and
[investigating a reported value](../how-to/investigate-report-value.md).

## Canonical reports

Ledgers explain movements, financial statements explain position or
performance, and partner reports explain outstanding balances and due dates.
The [generated menu reference](../reference/generated/menus.md) lists their
entry points; the [field reference](../reference/generated/fields-rebuild-account-migration.md)
lists their available configuration.

A cash-flow statement relates opening cash, movements during the selected
period and closing cash. An asset register compares asset-card evidence with
ledger balances. Differences between those sources need explanation, not a
change of display unit to make totals look alike.

## Common filters

Company, period, accounts, journals, partners and analytic scope determine
which accounting is included. Draft-inclusive reports can change before
posting. Display units and rounding affect presentation, not journal entries
or the underlying calculations.

Units, thousands and millions apply to company-currency amounts; original
foreign-currency amounts are not rescaled. Rounding is independent of the
unit. A zero-line filter hides a detail only when every displayed monetary
column is zero: a settled account with debit or credit activity is not an
empty account.

## Fiscal years in list reports

Fiscal-year presets follow each company's boundaries, including an
exceptional first exercise. Lists group evidence by those fiscal years;
calendar-month obligations still use calendar months. An arbitrary date range
and a complete fiscal year are not interchangeable scopes.

## Reading results

Header figures cover the complete authorized financial scope. Folding groups
or loading a shorter preview does not change those figures. Text search
narrows displayed and exported rows without redefining the financial header;
a searched detail table therefore need not reproduce that header on its own.

Section rows, groups, details, subtotals and final totals serve different
purposes. A detail and its subtotal are counted once, not added twice.
Drill-down preserves the scope of the selected line and leads back to the
source journal items and documents.

The French income statement distinguishes production sold from merchandise
sales and commercial margin: account `701` belongs to the former and `707` to
the latter. In the balance sheet, a credit balance on an associate current account `455`
appears as financial debt, not as a supplier payable. Those classifications explain why a
balance can be correct while appearing in a different section than expected.

Management indicators state their unit and formula. A ratio without a valid
denominator is blank rather than a false zero.

### Provisional status

A report remains provisional until every selected company's global fiscal-year
lock or hard lock covers its closing date, including its comparison period.
Tax, sales and purchase locks do not substitute for that condition; draft
entries keep a report provisional. The label follows accounting state and is
not a manual assertion that the report is final.

The screen, PDF, XLSX and CSV metadata carry this status. The statutory FEC
text is not decorated with a provisional label.

## Screen and exports

The screen, PDF and readable XLSX Report sheet share the resolved period,
financial filters, visible hierarchy, units, calculations and totals.
Downloads resynchronize from the current report scope. The XLSX Audit Data
sheet instead retains raw values for analysis; it is not the presentation
reference. Human-readable exports use the accounting date convention while
machine metadata retains interchange dates.

Every session and export retains the resolved report definition's version and
origin. A company-prepared financial package is not a professional attestation;
its closing evidence and required notes remain subject to accountable review.

## Analytic pivot

The analytic pivot supports exploration across dimensions and measures.
The designed analytic income statement provides a governed period and
hierarchy. These are complementary views, not two competing financial truths.
Revenue, Spending and Net Contribution have distinct meanings; Net
Contribution is Revenue minus Spending. The same search domain drives the
pivot, list and graph views.
