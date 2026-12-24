---
title: VAT and declarations
type: explanation
description: How taxes on documents become tax bases, tags and the French VAT return.
lang: en
persona: accountant
app: Accounting
models:
  - rebuild.account.declaration
  - account.tax
source:
  - custom-addons/rebuild_account_migration/models/declaration.py
  - addons/account/models/account_tax.py
generated: false
---

# VAT and Declarations

Taxes on business-document lines generate tax bases, tax amounts and tax tags in the ledger. The French VAT report groups those tagged entries into statutory lines for the chosen period.

Depending on tax configuration, exigibility can occur on invoice or payment. Reverse charge, intra-EU services, deductible VAT, asset VAT and zero-rated or exempt revenue therefore depend on both the tax used and the document workflow.

[French declarations](french-declarations.md) explains how the declaration
workspace keeps these calculated values separate from external confirmations,
review, filing and settlement. That separation preserves the calculation's
traceability while recording what was actually declared.
