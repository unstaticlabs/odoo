---
title: Accounting navigation
type: explanation
description: How Accounting separates evidence, matching, review, reporting and configuration.
lang: en
persona: everyone
app: Accounting
models:
  - rebuild.account.overview
generated: false
source:
  - custom-addons/rebuild_account_migration/models/accounting_overview.py
  - custom-addons/rebuild_account_migration/views
  - custom-addons/usl_expense_batch
  - custom-addons/usl_b2c
---

# Menus and Screens

Accounting is organized around different questions, not duplicate copies of a
transaction. The [generated menu reference](../reference/generated/menus.md)
lists the actual menu hierarchy. This page explains which kind of work belongs
in each area.

## Overview

The Overview summarizes current work and links its amounts and alerts to the
underlying records. Cash on banks is different from projected cash after
settlement or taxes. A projection includes assumptions and open balances; it
does not post an entry, reimburse an expense or constitute a final declaration.

The shareholder current-account projection likewise combines a configured
posted balance with relevant unpaid expenses. Missing or ambiguous
configuration cannot be treated as a verified shareholder position.

## Journals

Journals group the accounting evidence and provide entry points to documents,
transactions and matching. They are not a second accounting system beside the
ledger.

## Transactions

Transactions show bank movements and their matching evidence. The linked
invoice or bill is distinct from the bank transaction's own journal entry.
Matching state and review state answer different questions; reviewing a
transaction does not settle its remaining balance.

## Bank Statements

Monthly statements establish completeness against retained bank evidence,
balances and continuity. Certification does not mean every imported movement
has been reconciled. [Workflow statuses](workflow-statuses.md) explains that
boundary.

## Customers and Vendors

Invoices, credit notes, bills, receipts and payments are business documents.
Bills and Expenses under Vendors apply different removable filters to vendor
documents. They do not duplicate the records, and receipt-backed purchases
are not employee expense claims.

## Expenses application

Employee expenses have their own submission and reimbursement workflow.
Optional Expense Batches add shared purpose and context without replacing the
individual evidence or native expense states. A batch can contain different
payers and different stages of progress.

## B2C application

Orders, payment events, fulfilment costs and accounting links are different
evidence grains. Analytics keeps them separate so a join does not multiply
revenue or costs. [Review B2C commerce history](../how-to/review-b2c-commerce.md)
covers the review work; an evidenced link does not itself change native
accounting or stock.

## Action explanations

Consequential buttons describe their effects, including external calls or
workflow changes. A review-status chip records a review conclusion, not a
posting or matching operation. Access to an action still depends on the
user's role and company scope.

## Accounting

Journal entries and items are the ledger. Assets, general reconciliation and
closing workspaces organize distinct work on that evidence.

## Review

Hygiene identifies conditions requiring attention. Resolving or dismissing an
occurrence is not the same as disabling its governing Control.

## Vendors

Incoming E-Invoices reports delivery outcomes and links successful reception
to the native vendor bill. Technical delivery diagnostics are separate from
the accountant's normal review of that bill.

## Reporting

Designed statements answer financial questions on an explicit scope. The
analytic pivot supports free-form exploration rather than replacing those
statements. [Reports and filters](reports-and-filters.md) explains why dates,
units and filters matter when comparing their outputs.

## Declarations

[French declarations](french-declarations.md) records obligations, evidence,
review, filing and settlement separately. A computed amount is not proof that
an obligation has been filed.

## Configuration

The Accounting Framework governs Controls, Reports and Declarations.
[Accounting configuration](accounting-configuration.md) explains the boundary
between a definition and its operational results. Technical migration and
reconstruction tools are not part of daily accounting work.
