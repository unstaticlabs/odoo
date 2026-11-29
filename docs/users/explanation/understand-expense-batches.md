---
title: Understanding expense batches
type: explanation
description: What an expense batch groups, which value wins, what blocks and what only warns, and how to follow an entry back to its receipt.
lang: en
persona: employee
app: Expenses
models:
  - usl.expense.batch
  - hr.expense
source:
  - custom-addons/usl_expense_batch/models/expense_batch.py
  - custom-addons/usl_expense_batch/models/hr_expense.py
  - docs/product/expense-batches.md
generated: false
---

# Understanding Expense Batches

An **expense batch** groups related expenses and gives them a shared context: a
trip, a production, an event, a project or a period. A single expense still
follows the normal Odoo flow, with no batch.

The **category** says what was bought: meals, transport, gifts, mileage. The
**batch** says why the expenses belong together. For an SBFH trip, the batch
carries the `SBFH prod` activity and the trip's Epic; there is no trip-specific
category any more. Old trip categories stay visible in history but are archived
for new expenses.

For the steps, see [Group related expenses](../how-to/group-expenses-into-a-batch.md)
and [Review a batch](../how-to/review-a-batch-before-submitting.md).

## Which value wins

When several sources suggest an account or an analytic, the order of priority is:

1. the explicit choice on the expense;
2. the context configured on the batch;
3. the category's default value;
4. an unconfirmed suggestion.

A value equal to the batch's is not an exception. A real difference shows as a
small triangle; hover it, or focus it with the keyboard, to see which account,
analytic or detail differs.

A **lock icon** means an approved or posted expense is deliberately left
unchanged: applying a context never rewrites an expense past that stage.

Changing the context does not rewrite lines immediately. They are flagged as
needing a refresh until you preview and apply the change. Applying the same
context again does nothing more. Removing a draft from the batch deletes
neither the expense nor an explicit correction.

## What blocks, what warns

A missing required field **blocks submission before any partial change**: no
expense in the batch is submitted until the whole selection is complete.

A date outside the batch's planned period, a missing receipt or a possible
duplicate shows in the line's help. The out-of-period date is a **non-blocking
warning**: it does not prevent adding, submitting, approving or posting.

## Mixed payers

A batch belongs to one employee and one company, but can mix employee-paid and
company-paid expenses. The two sides follow different paths:

- personal expenses follow **reimbursement**;
- company expenses follow posting, then **bank reconciliation**.

Finishing one side does not hide the work left on the other. The **Expense
progress** indicator summarises both without closing the batch, which stays
open until you archive it.

## From the entry to the receipt

In the expense journal (**Notes de frais** in French), an entry's reference carries the batch name.
The links let you follow:

**journal entry → expense batch → expense → receipt**.

Entries and analytic lines remain analysable by batch, Epic, category, account,
employee, payer and period.
