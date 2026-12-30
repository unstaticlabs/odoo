---
title: Roles and permissions
type: explanation
description: Why application roles, sensitive evidence, company scope and irreversible actions are separate permissions.
lang: en
persona: administrator
app: Access & identity
models:
  - res.users
  - res.groups
  - usl.agent
source:
  - custom-addons/usl_access_control
  - custom-addons/usl_expense_batch
  - custom-addons/usl_b2c
generated: false
---

# Roles and Permissions

A role grants a kind of work, not unrestricted authority over every record.
Application access, company scope, restricted evidence and irreversible
actions are separate boundaries. The [generated role reference](../reference/generated/roles.md)
lists the product's groups and their current scope.

## Distribution roles and irreversible actions

Application administration does not automatically grant the separate
Irreversible Actions capability. Protected operations include security and
accounting-lock changes. Server-side checks remain authoritative even when a
control is hidden in the interface.

An AI Agent combines its identity with explicitly granted application groups
but cannot hold the Irreversible Actions capability. Agent changes and
successful protected human operations remain attributable in Distribution Audit.

## Accounting manager

Accounting management covers operational accounting and business
configuration. It is not interchangeable with unrestricted technical
administration. Company overrides adapt shared definitions without changing
the upgrade-managed originals.

Safe reception testing and production activation are also different
operations: provider authentication and external activation have their own
authority requirements.

## Read-only accountant

Inspection includes evidence, reports, exports and review material. The ability
to follow a linked entry or download a test FEC does not grant posting,
reconciliation, configuration or locking rights.

## Expense submitter

Shared batch purpose and analytic context do not grant the submitter a
manager's ledger-account override. Deliberate line exceptions and the
accounting already fixed by later workflow states remain separate from batch
context.

## Technical administrator

Technical inspection explains which installed evaluator or engine implements a
business definition. It does not make business configuration an arbitrary-code
execution facility or confer accounting-write permission.

## B2C roles

Review, operational decisions and configuration are different levels of work.
Restricted provider payloads require a separate evidence permission because
they can contain personal data. A B2C evidence link does not grant permission
to modify its native Accounting, stock or contact record.

## Company access

Allowed Companies on the user record defines access. The company switcher
selects a context within that access; it does not grant more. The highlighted
company is the context for new records, while selecting several companies
supports combined reading rather than a cross-company write.

Summary reports can combine same-currency companies while preserving their
contributions. Company-specific ledgers, FEC and fiscal work retain their legal
entity boundaries. Different currencies require separate reporting.

Multi-company expense access keeps one employee profile per legal company.
Contracts, approvals, payroll and accounting are not merged. Company colors
help identify context but do not change access or external documents.
