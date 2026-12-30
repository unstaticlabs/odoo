---
title: French declarations
type: explanation
description: How an obligation becomes a company-period record without confusing preparation with filing.
lang: en
persona: accountant
app: Accounting
models:
  - rebuild.account.declaration
  - rebuild.account.declaration.rule
source:
  - custom-addons/rebuild_account_migration/models/declaration.py
  - custom-addons/rebuild_account_migration/models/declaration_rules.py
generated: false
---

# French Declarations

A declaration definition describes an obligation. A declaration instance
records that obligation for a company and fiscal period: why it applies, when
it is due, which evidence supports it and what remains to be done.

## Definition and history

The Accounting Framework holds versioned applicability, official sources and
filing guidance. Each instance retains its definition provenance, so changing
the configuration does not rewrite an earlier filing's history. A form being
available in the product is not proof that it applies to every company.

## Calculation and confirmation

Ledger-derived values retain their source entries. A manual adjustment or
external confirmation is identified separately; it does not silently replace
the calculation. [VAT and declarations](vat-and-declarations.md) explains how
document taxes become tagged ledger values and the VAT return.

## Preparation, filing and settlement

Readiness identifies missing information and review work. It is not evidence
of filing. Filing, payment, refund and credit statuses record separate events,
with their evidence and references. A prepared declaration can therefore still
await external filing or settlement.

The [generated state reference](../reference/generated/states.md) lists the
available values. [Workflow statuses](workflow-statuses.md) explains the same
separation across documents, bank statements and closing.
