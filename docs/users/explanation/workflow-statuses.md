---
title: Workflow statuses
type: explanation
description: Why posting, payment, readiness and external completion are independent facts.
lang: en
persona: everyone
app: Accounting
models:
  - account.move
  - account.bank.statement.line
  - hr.expense
generated: false
source:
  - custom-addons/usl_expense_batch/models/expense_batch.py
  - custom-addons/usl_accounting/models/bank_statement_review.py
  - custom-addons/rebuild_account_migration/models/declaration.py
  - custom-addons/rebuild_account_migration/models/hygiene.py
  - custom-addons/rebuild_account_migration/models/einvoice_readiness.py
---

# Statuses

A status answers one question about a record. It is not a promise that every
related task is finished. The [generated state reference](../reference/generated/states.md)
lists field values; this page explains the boundaries between them.

## Documents

Posting puts the document's accounting into the ledger. Draft readiness or a
review conclusion does not do that. Conversely, a posted document may still
need payment, matching or correction through its normal workflow.

## Payment

Payment and posting are independent. A payment can exist while bank or clearing
work remains; partial matching leaves a residual. A settled receivable or
payable says nothing about whether all unrelated review work is complete.

## Expense batches

The batch follows its least advanced active expense. Advancing eligible lines
does not move later lines backwards. Employee-paid reimbursement and
company-paid bank matching remain separate: one payer side cannot settle the
other by implication.

Readiness concerns supporting information. An incomplete draft can block
submission while an exception on an approved or posted line remains visible
for review without resubmitting that line.

Context is a third dimension. Inherited values, deliberate line exceptions,
outdated inheritance and fixed accounting have different consequences. A
shared-context change needs explicit application where allowed; it does not
rewrite accounting already fixed by later expense states.

## Reconciliation

Matching links qualifying debit and credit evidence. A partial match can leave
an open amount. Review of the record and completeness of its source statement
are separate conclusions.

## Monthly bank statements

Certification records a reviewed population of movements, balances and an
exact archived evidence version. It establishes completeness against that
statement, not that every movement has been matched to an invoice or payment.
Reopening records the reason for correction and requires a new certification.

## B2C review

Verifying a mapping or evidence link confirms the relationship; it does not
modify the linked stock, product or accounting record. Rejecting a relationship
preserves the evidence. A reviewed monthly session can still have explained
gaps, so review is not a claim of complete coverage.

## Hygiene

Resolution means the underlying condition has gone away. Dismissal acknowledges
a particular occurrence without changing accounting or disabling its Control.
New or materially changed evidence can make it actionable again.

Severity describes the effect on work. A technical failure is different from an
accounting conclusion: an evaluator that did not complete cannot establish
that the accounting passed.

## Declarations and closing

Preparation and review are not filing, payment, refund or credit.
[French declarations](french-declarations.md) explains their distinct evidence.
A passing Closing result does not itself lock a period.

## Electronic-invoice reception

Complete configuration, a passed safe test and an active production connection
are separate milestones. A self-check can succeed while reception remains
inactive. Registration can still be in progress, and a registered connection
can have retrieval suspended.

The [production-activation guide](../how-to/activate-electronic-invoice-reception.md)
covers the external change; a readiness label is not authorization to perform it.
