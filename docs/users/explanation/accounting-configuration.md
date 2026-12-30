---
title: Accounting configuration
type: explanation
description: Why configuration changes affect future accounting work without rewriting its history.
lang: en
persona: administrator
app: Accounting
models:
  - res.config.settings
actions:
  - base_setup.action_general_configuration
  - account.action_account_config
generated: false
source:
  - custom-addons/rebuild_account_migration/models/configurable_definition.py
  - custom-addons/rebuild_account_migration/models/einvoice_readiness.py
  - custom-addons/usl_accounting/models/multi_company_expenses.py
  - custom-addons/usl_accounting/models/account_direction_guard.py
  - custom-addons/usl_accounting/models/bank_statement_ingestion.py
  - custom-addons/rebuild_account_migration/models/currency_rate_provider.py
---

# Configuration

Accounting configuration governs how future work is interpreted. It is not a
substitute for reviewing a document, posting an entry or approving an external
operation. The [generated settings](../reference/generated/settings.md) and
[field reference](../reference/generated/fields-rebuild-account-migration.md)
list the available options; this page explains their consequences.

## Accounting Framework

Controls, Reports and Declarations separate business definitions from their
results. A Control defines what to evaluate; a Report defines how to present a
scope of accounting; a Declaration defines which company and period owe an
obligation. Each carries its origin, version and company scope.

Shared definitions are upgrade-managed. A company override changes the policy
for that company rather than rewriting the shared definition. Effective dates
and retained definition snapshots keep a later configuration change from
silently changing the meaning of historical results.

## Accounting Controls

Disabling a Control changes what future refreshes evaluate. Dismissing a
Hygiene occurrence acknowledges only the records and evidence already reviewed:
new or materially changed evidence can make it actionable again. These are
different decisions.

A refresh applies the current policy to Hygiene and open Closing work. It does
not post, reconcile, file a declaration or set a lock date. Technical evaluator
keys identify installed module logic, not arbitrary code entered by a manager.

## Reports

A report resolves its definition for the selected company and period. The
session and exports retain that version and origin. Presentation settings,
such as display units and rounding, do not change journal entries or underlying
calculations. [Reports and filters](reports-and-filters.md) explains how to
compare results and exports on the same basis.

## Declarations

A definition describes an obligation; its company/period instance records the
work on that obligation. Company-specific applicability or filing guidance can
change without rewriting localization records or earlier filing history.
See [French declarations](french-declarations.md).

## Fiscal years

The recurring year-end and any exceptional first exercise determine report
period boundaries. Fiscal Year and Fiscal Year to Date use those boundaries,
including in exports, rather than assuming every exercise is a calendar year.

## E-Invoicing

Configuration, a successful reception self-check and live reception are three
different things. The self-check exercises the native decoder inside a
transaction that is rolled back; it neither contacts a provider nor leaves
synthetic accounting data. Production registration and reception remain
separate external actions. Registration in progress means the platform is
still completing registration, not that registration should be started again.

The task guides cover [preparation](../how-to/prepare-electronic-invoice-reception.md),
[incoming invoices](../how-to/review-incoming-electronic-invoice.md) and
[approved production activation](../how-to/activate-electronic-invoice-reception.md).

## Bank Matching Rules

A rule describes a recurring accounting treatment. A suggestion is inert until
a manager approves it; its presence does not authorize an operator or agent to
apply a new policy. Recorded usage distinguishes a working rule from an unused
or incomplete one. The procedure is in
[Manage Bank Matching Rules](../how-to/manage-bank-matching-rules.md).

## Bank statement files

A sheet mapping describes how to interpret columns; it does not post or
reconcile transactions. Scheduled statement intake belongs to a specific
company, journal and bank account. Retained files support completeness checks:
importing movements and certifying a statement do not match those movements to
invoices or payments.

## Currency Rate Automation

Reference-rate automation fills provider coverage without overwriting restored,
manual or transaction-specific rates. Sharing provider rates across
same-currency companies still leaves a native rate row for each company.
The company currency has an implicit rate of one. Reference rates do not
replace an evidenced bank or card conversion for a particular transaction.

## Exchange gain and loss direction

An account's direction policy helps distinguish a mistaken draft entry from a
justified exceptional correction. Confirmation concerns the current affected
lines; changing them requires another review. Native exchange adjustments,
refunds and formal reversals follow their own workflows.

## Expenses in several companies

Multi-company expense access uses a separate employee profile for each allowed
company. The highlighted company selects the profile; it does not merge
contracts, approvers, payroll or accounting. Missing or ambiguous profiles
remain an administrative exception rather than an implicit cross-company write.

## Employee expense payable account

An employee-paid expense uses the payable account on the employee's work
contact. The employee, user contact and partner on the corresponding journal
items must refer to the intended person. This is not the expense journal's
account or the company-wide supplier default.

A changed setting affects newly posted expenses. It does not repair an existing
posted entry; that correction belongs to an accountant's normal workflow.

## Safe configuration practice

A new meaning needs a new definition version and effective dates. Reusing an
old version for a different meaning would make its historical evidence
misleading.
