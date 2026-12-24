# Accounting evidence in the document archive

Odoo remains authoritative for invoices, bills, journal entries, expenses,
tax/reporting context, payment state, posting decisions, legal company, and
retention policy. Paperless preserves the received evidence, extracted text,
searchable derivative, and file history. Accountant access is limited to
documents explicitly marked as accounting evidence for an allowed company.

## Originals and versions

Received supplier invoices, bank/tax evidence, signed material, payroll, and
legally significant files are immutable originals. Rotation, merge, page
removal, OCR regeneration, redaction, or correction must create a derivative or
later Paperless version; it must not overwrite the received file.

Odoo mirrors stable Paperless version identities and version-specific
checksums. The current file is always shown in **File versions**. **Received
original** identifies the initially retained evidence even after replacements.
Restoring an older file downloads that authorized version server-side and
creates a new current Paperless version; the complete sequence remains intact.

**Download original** is the primary evidence action. Paperless's processed
searchable PDF is secondary under **More** and is described as a derivative.
Checksums and permission-check timestamps stay in technical details unless an
integrity or access problem requires action.

When one version legally supports a posting, tax declaration, bank
reconciliation, or signed decision, the Odoo relationship should retain that
version identity rather than relying only on whichever file is current later.
New relationships do this automatically; the document detail labels the
supporting version for each linked record.

## Classification is not authorization

Tags, correspondents, document types, matching rules, and Paperless Saved Views
help users find evidence. They never grant accounting, company, HR, or private
access. Accounting views compose archive metadata with Odoo's
`accounting_evidence`, company, confidentiality, relationships, and record
rules.

The accountant role sees approved accounting evidence only. It does not infer
titles, thumbnails, tags, Contacts, or file IDs for unrelated internal, HR,
private, or other-company documents. Every preview, download, and version route
authorizes again in Odoo.

## Odoo-generated outputs

Posted invoice PDFs, finalized reports, FEC exports, tax packages, signed
outputs, and similar final records may require:

- an Odoo copy for normal operational behavior; and
- an immutable Paperless archival copy.

This is the accepted deliberate-duplication case. Source `odoo_generated`,
filename, checksum, submitting user, company, time, and Odoo relationship make
the two roles explicit. A later regeneration must create a new version or
separate finalized output; it must not silently replace a legally significant
archived file.

Archiving an existing Odoo attachment does not delete it. Any future
deduplication requires both checksum and stable classification-metadata hash
verification, retention approval, successful restore rehearsal, and an explicit
migration audit. Deleting an Odoo record or removing one relationship never
deletes the Paperless original.

## Trash and retention

An accounting document moved to Paperless Trash remains represented on its
linked Odoo records as **In Trash**. Authorized Restore returns the same stable
archive identity and relationships. Permanent deletion is a separate audited
administrator action and must satisfy the applicable retention policy.
Accounting evidence receives a retention hold by default. Permanent deletion
requires a reason and approval, refuses an active relationship, hold, or
unexpired retention date, and preserves a tombstone with attribution after
Paperless removes the bytes.

Odoo-origin Trash actions record the initiating Odoo user and time. For a
direct Paperless action, Paperless 3.6.3 supplies the deletion time but not the
actor through its supported API; the archive record must state that limitation
and must not infer a person. Permanent deletion remains blocked until every
Odoo evidence relationship has been removed explicitly.

## Restore acceptance

Acceptance is not “both containers start.” A representative exercise must:

1. restore Odoo database and complete filestore;
2. restore Paperless database, media/originals, and data/search state
   independently;
3. compare current and received-original checksums;
4. resolve Odoo relationships to the same Paperless roots and versions;
5. verify accountant, general, HR, private, and multi-company isolation;
6. open vendor-bill, customer-invoice, journal-entry, expense, tax, legal, HR,
   project, and generated-output evidence;
7. report missing and orphaned identities.

The synthetic QA recovery rehearsal on 30 July 2026 restored 39 Odoo document
roots, 22 active Odoo relationships, and 54 mirrored file versions. The 39
roots include 19 retained permanent-deletion tombstones from earlier synthetic
acceptance runs; the live/Trash archive set contains 20 stable identities.
Representative preview, checksum, permissions, and orphan checks returned
`integrity_ok=True`, with tombstones reported separately rather than as missing
evidence.

The `usl_documents_accounting` bridge extends the generic relationship contract
to installed tax declaration, accounting closing-period and managed
bank-statement models. For a managed bank checkpoint, Paperless is the durable
document source of truth: an accepted bank PDF is queued asynchronously, and a
later accepted PDF becomes a version of the same archive root while the exact
Odoo mail attachment remains as provenance and recovery material.

Each upload of a statement keeps its statement file and the person who asked for
it. A retry goes on with that upload before it sends another one. The statement
can always use the document that its own upload created, while that document is
accounting evidence. When the synchronization sees that document first, the
upload gives it the level of accounting evidence only if nobody chose who can
read it. For another document, the rights of that person decide: they must read
it already, and must be able to change it when it gets a new version or the
level of accounting evidence. Otherwise a Documents administrator decides.

One rule comes before all the others. When a person chose who can read a
document, and the document is not accounting evidence, the archive of a statement
never changes the level, the tags, or the readers of that document. The rights
of the person who sends the statement make no difference. The rule applies to a
first send, a retry, the queue, a corrected file, and a link that exists already.
The statement then shows a failure, and an accountant who is also a Documents
administrator selects **Use this document** on the statement. The statement then
uses that document only. Its links to other documents are deactivated, and those
documents stay in Documents. If the statement cannot use the selected document,
nothing changes. A document of another company never changes. You can link or
select one of those documents again later.

Bank-statement certification requires the accepted PDF to be available in
Paperless, classified as accounting evidence for the same company, linked to
the native statement, reviewed in Documents and pinned to a Paperless version
whose SHA-256 equals the retained PDF. The certification snapshot stores the
Odoo source checksum plus the Paperless root and version identities. The
accounting-evidence retention hold is applied before the archive becomes
certifiable. The bridge also applies the Paperless metadata backing the
Documents **Banking** workspace; it resolves that stable configuration rather
than hard-coding an environment-specific Paperless tag ID. An archive or
permission outage is
visible and blocks new certification; if an already-certified supporting
original later becomes unavailable, the checkpoint retains its certification
history but moves to **Needs attention** until the archive is restored.

Native Accountants and Accounting Managers receive the scoped Documents
accounting-evidence reader capability through this bridge. It grants read-only
access only to reviewed accounting evidence for their selected companies;
ordinary internal users receive no new document access.

The bridge otherwise uses the same contextual Documents entry point and does
not alter posting, reconciliation, tax computation, report semantics or
accounting lock dates.
