# Documents backed by Paperless-ngx

## Product outcome

**Documents** is the native Odoo workspace for ordinary archive work. Users can
drop in a file without choosing a folder, find text inside it, understand its
business context, preview or download the received file, and link one archived
document to several Odoo records. Advanced bulk work remains in Paperless.

In **Linked records**, select a record name to read its native form inside Documents.
The arrow opens the full record. The visible preview rechecks the document, its
link and the target through the existing Open action every four seconds. The
form clears if a request remains unanswered for eight seconds. Returning to a
hidden tab requires a fresh check before the form appears again.

The workspace is deliberately about documents, not integration health:

- cards show title, date, correspondent, type, useful Odoo context, and
  readable Paperless tag chips;
- **Download original** is the primary file action;
- tags can be searched, added, removed, and created beside the document;
- current file information is always visible; only earlier versions collapse;
- healthy API, checksum, permission, and synchronization details stay hidden;
- an exception is shown only when the user can act on it;
- the former **Recent uploads** operation log is not part of the workspace.

An active upload remains visible while it is pending or processing. Success
opens the archived document and gives a short confirmation. Duplicate, failed,
or ambiguous work stays actionable in **Needs attention** or diagnostics rather
than being described as archived. Failed uploads survive a reload and offer
**Choose file to retry** or **Dismiss**; retrying the same content and business
classification remains composite-hash idempotent.

A user normally attaches the file on the bill, task, expense, payroll record
or other business record where it belongs. That native attachment is usable at
once. Odoo archives it in the background, adds safe business tags and defaults,
and updates the record's one **Documents** button. Paperless downtime therefore
never blocks the business transaction.

## Authority boundary

Odoo owns legal company, confidentiality, review state, accounting meaning,
business relationships, and user authorization. Paperless owns received files,
derivatives, OCR, previews, file versions, checksums, archive tags,
correspondents, document types, matching behavior, Saved Views, and archive
search.

Odoo keeps relational caches keyed by stable Paperless IDs. A user change to
archive metadata is written through Paperless REST API v10 and then read back;
there is no second editable source of truth. Odoo never stores the Paperless
binary by default, exposes a service credential, or gives the browser a
protected Paperless file URL.

The detailed integration contract is in
[`documents-paperless-architecture.md`](documents-paperless-architecture.md).

## Find and navigate

The workspace uses Odoo's native search model and SearchBar rather than a
Documents-only filter form. Its first two suggestions state their behavior:
**Everywhere** is progressive hybrid search, while **Meaning
(Semantic)** goes directly to the local BGE-M3 vector
index. The hybrid path sends one authorization-scoped POST to Paperless's
native Tantivy index across OCR, title, correspondent, type, tags, and all
accessible custom fields together, adds authorized Odoo link labels, and shows
those exact results immediately. A clear banner remains visible while BGE-M3
adds semantic-only matches; the exact ordering is never displaced. Repeated
identical lexical searches are cached for five seconds; identical semantic
requests with the same complete authorization scope are cached for 30 seconds
so paging and quick reloads do not recompute embeddings. Already-loaded
workspace catalogs are not rebuilt or resent on each keystroke. If local
embeddings are unavailable, the exact results remain with a short warning.
Neither search path calls a generative provider. Frequent field-specific
suggestions remain available for Title, Document content, Tags,
Correspondent, Type, Company, and Date. Specialist fields such as archive
identity, source, privacy, review state, availability, mapped Contact, and
employee remain available through the native custom-filter menu without
crowding the first suggestions. Chosen suggestions become normal removable
facets. The dropdown provides the familiar **Filters**, **Group By**, and
**Favorites** columns, including date ranges, custom domains, personal saved
searches, and practical defaults such as My uploads, Ready for review,
Needs attention, Linked/Not
linked, Accounting, HR, Company, Correspondent, Type, Employee, Privacy, and
month.

Immediately below it, each Smart View may expose a small manager-configured set
of one-click filters or groupings. The most-used accessible Paperless tags are
shown next as direct chips. These shortcuts compose with every native search
facet; they never replace or hide the active query. Selecting several tag
chips creates one native facet matching any selected tag, rather than requiring
every tag simultaneously. Managers maintain reusable shortcuts under
**Configuration > One-click shortcuts** and choose the Smart Views where each
one appears. Each shortcut is a shared native Odoo saved search (`ir.filters`)
containing the same domain, grouping, and ordering that the search bar uses.
Managers can capture the current query from **Favorites > Save as one-click
shortcut**. The complete definition is also visible and editable on one
**Configuration > One-click shortcuts** form: Odoo's visual filter builder,
up to three grouping levels, up to three sort levels, placement, icon, and
sequence. The underlying `ir.filters` record remains authoritative but is no
longer exposed as a separate item that users must open. Personal Favorites
remain private.

### Optional personal Gemini

An active Pocket-mapped internal user may opt into Gemini from Paperless
**My profile** without administrator approval. Metadata suggestions and
Paperless document chat are separate switches and both start off. The user
supplies and owns their Google API key; USL encrypts it per user, never shows it
again, and never sends it to Odoo or MCP. Disable stops both features while
retaining the encrypted key; delete removes the credential and disables both.

Before opt-in, Paperless explains that the relevant document text, filename,
metadata, and prompt will leave USL for Google Gemini when the user invokes an
enabled feature. The connection test sends no document. Suggestions remain
proposals for human review, and chat has no tools or write access. Portal,
anonymous, inactive, unmapped, and service identities cannot opt in.

Gemini is not used for upload, OCR, indexing, search, synchronization, or MCP.
Those local/core paths keep working when Gemini is disabled or unavailable.
There is deliberately no Odoo chat UI.

Managers create shared navigation views under **Configuration > Smart views**.
A new view receives a stable identity, appears immediately in every authorized
user's Documents sidebar, and provides **Open Documents** for direct review.
Optional **Available in Paperless** publication writes compatible tag,
correspondent, document-type, and text criteria to a shared Paperless Saved
View. Personal searches remain ordinary Odoo Favorites rather than being
silently created from the shared configuration screen.

Selected document, selected version, filters, sort, card/list layout, page, and
scroll position are represented in navigation state. Back closes the detail
and returns to the same list position; Forward reopens it. A reload or deep
link restores the selection. Session state is isolated by Odoo user so one
person's search is not inherited when another person signs in on the same
browser.
The detail panel is an anchored overlay at every desktop and mobile width, so
opening a result never recomputes or narrows the document grid beneath it. A
modal was rejected because document detail supports deep links, Back/Forward,
preview work, and long-form metadata rather than a short interrupting task;
resizing the list was rejected because it caused disruptive layout shifts.

The primary navigation starts with **Home** and **My library**, then the useful
business scopes **Accounting**, **Projects**, **Contracts & legal**,
**Banking**, and **Tax & reporting**. **HR** remains role-restricted.
Documents managers also receive **Inbox / To classify** and **All archived**;
ordinary users do not receive these broad operational views. **Archive
search** is available to Documents users but deliberately opens empty: the
archive is queried only after the user supplies text or a facet. **Trash**
remains separate. Only a Documents administrator can restore a document, so only
that person gets **Restore document**; the others read who can do it. The former top-level **Needs attention** and **Recently added**
views are retained only as inactive compatibility identities so saved URLs and
API clients do not break.

**Home** starts with the uploads that need attention: the ones of the person, or
all of them for a Documents administrator, in the selected companies. The title
**Needs attention** gives their number. Home shows the two newest: **Show more**
opens the list, 20 uploads at a time, and **Show less** closes it. The list
scrolls with the documents. **Dismiss** hides one upload.

**Home** is a working set, not an archive dump. It contains only prominent
library/evidence relationships that are starred, recently opened, need review,
or were added recently. **My library** contains every accessible relationship
whose presentation role is library or evidence. Search controls let a user
include all authorized background archive material, exclude it, or show only
background material; this choice never changes authorization. A star and
recent-open state are private to the current Odoo user and are not written to
shared Paperless tags or Saved Views.

Archive-native shared views use Paperless Saved View identities and stable
tag/type/correspondent IDs. Odoo-only company, confidentiality, linked-record,
accounting, project, and HR restrictions compose with those views and remain
visibly Odoo policy; they are never claimed to exist identically in Paperless.

Shared archive-native views are globally visible Saved View objects in
Paperless. Paperless's sidebar is a per-user preference, so a direct user may
favorite one without changing the shared definition. Personal Paperless Saved
Views and personal Odoo favorites remain separate and private to their owner.

## Classify and automate

**Tags**, **Correspondents**, and **Document types** are top menus in the
Documents app. Users can inspect and edit Paperless matching behavior in plain
language: how a value matches, words or patterns to look for, and whether case
matters. Odoo uses the supported Paperless behavior; it does not implement a
parallel classifier or confidence score.

Paperless exposes one matching expression and one algorithm per tag,
correspondent, or document type. Odoo does not invent a second rule engine.
For **Any word** and **All words**, the form presents that expression as one
word or phrase per line so several alternatives or requirements are practical
to edit. Exact, regular-expression, and fuzzy modes retain their full
expression. **Learn automatically** selects Paperless's local neural
classifier: users teach it by correcting reviewed, non-inbox examples, and
Paperless retrains periodically. It is probabilistic and local, but it does not
create an inspectable list of heuristic rules that either application could
truthfully display.

When Paperless proposes metadata for an archived document, its Odoo detail
panel shows those proposals separately from applied metadata. An authorized
editor can review and apply one suggested type, correspondent, tag, or date at
a time. Suggestions never change Odoo or Paperless data merely by being shown,
and a classifier outage does not make the archived document unavailable.

The catalog synchronizer enables **Learn automatically** for active shared
tags, correspondents, and document types that still have no explicit rule and
already occur on at least two documents. Inbox tags are excluded. This setup is
idempotent, preserves every manually configured expression, and is rerun after
archive reconstruction as well as during normal synchronization.

Odoo separately reconciles the review state of an archive root. It promotes
**Needs attention** to **Reviewed** when a mandatory evidence relationship or a
direct-record/final-output relationship proves that the owning Odoo workflow
already reviewed the business context. A complete but manually created
Documents relationship moves only to **Ready for review**. Checksum-locked
migration classifications also finish as **Reviewed** so historical evidence
does not create a duplicate approval backlog. Unlinked external intake, policy
conflicts, missing records, and permission errors remain visible for review.
Classification is reconciled immediately
after archive context or a manual business relationship is applied, after a
completed Paperless synchronization, and at the end of the Documents
migration. A twice-daily unbounded recovery sweep catches interrupted or
historical work; it is a safety net rather than the normal processing path.

Two broader alternatives were rejected. Trusting all metadata assigned by
Paperless would clear the Inbox fastest, but it cannot establish Odoo company
or record authorization and would hide genuinely unassigned files. A one-time
migration update would clean today's backlog but would regress after future
intake or a final reconstruction. The combined Paperless-learning and
authoritative-link reconciliation keeps the archive classifier reusable while
leaving Odoo's access boundary deterministic.

Each catalog row and form shows the number of non-Trash documents the current
user may access and opens those documents with a removable native facet.

The tag picker is searchable and keyboard-friendly, keeps assigned values in
context, supports hierarchy and large catalogs, and permits inline tag
creation. A failed Paperless write rolls the visible state back and reports the
problem.

The document title is the detail panel's primary heading and is editable in
place. Correspondent, document type, date, and tags follow directly without a
redundant “Classification” heading or separate edit mode. Relational values
use Odoo's autocomplete, Search More, quick-create, outside-click, and Escape
behavior. The date uses Odoo's calendar picker and the product-wide
`DD/MM/YYYY` presentation. A Contact may be selected as the source for a
correspondent, but that explicit action creates or reuses only the Paperless
correspondent and mapping.

The detail header keeps two lightweight document links in a consistent place:
**Open Preview** uses Odoo's authorized preview route, while **Open in
Paperless** uses the current user's verified individual archive identity. Both
open in a new tab and are absent when the corresponding access is unsafe or
unavailable; the Paperless action is not duplicated in the footer menu.

Company is editable inline by Documents administrators because it is Odoo-owned
business policy, not immutable archive metadata. Choices are limited to
companies currently selected in Odoo. Ordinary users see the value read-only,
and an active Odoo-record link prevents moving the document to a conflicting
company. Every accepted change immediately recalculates Paperless object
permissions; a synchronization failure becomes a blocking document state
instead of silently claiming that access is safe.

Human review is completed in the ordinary document side panel. A concise
banner explains what should be checked and gives Documents managers a direct
**Mark reviewed** action. Completion requires an available archive document,
synchronized object permissions, and an assigned legal company; unresolved
conditions remain visible and cannot be dismissed as reviewed. Technical
records retain diagnostics but are not part of the normal review journey.

Compact mode follows Odoo list conventions. Every labelled column—Document,
Date, Correspondent, Type, Company, Tags, and Status—can be sorted from its
header. Ordering, paging, layout, filters, and grouping share the same URL and
favorite state used by the card view.

An archive correspondent may optionally map to an Odoo Contact:

- Paperless remains authoritative for archive matching;
- Odoo Contacts remain authoritative for operational business identity;
- exact-name suggestions require explicit acceptance and can be rejected;
- archive-only correspondents remain valid and do not pollute Contacts;
- inaccessible Contact mappings are hidden from users outside that company;
- mapping never links a document or grants access.

## Business records

Supported bills, invoices, journal entries, payments, assets, expenses and
batches, partners, companies, projects, tasks, employees, TESE payroll,
Platform Billing, declarations and closing workspaces expose one **Documents**
smart button. It shows the archived count plus a lightweight processing or
attention state when useful.

The button opens the full Documents workspace in record context. Existing links
start with a removable **Linked record** facet. Removing it lets the user search
and **Link to this record**. Native chatter and attachment controls remain the
normal upload surface; there is no competing **Archive in Paperless** action.
Removing a relationship never trashes or deletes the archived root.

Documents keeps one archived copy of a file for each company. When a file is
already in Documents under another classification, the upload is held in **Needs
attention** and nothing is sent to Paperless. This applies to every upload:
from Documents, from an attachment, by an administrator, and by a service. The
message names the existing document only to a person who can read it. That
person can select **Open existing document**, and **Attach to this record** when
the upload came from a record. Otherwise the message asks for a Documents
administrator, who sees the document and can attach it. The attached document
keeps the stricter level of the two, and the link keeps the evidence policy of
the upload. A file that the record already has, or that has the same
classification, is linked without a question if the person can read that
document. The readers of an **HR restricted** or **Creator private** document
stay the same, and it cannot be attached to a record that has another level.
Only a person who can edit a document can make its level stricter. A copy in
another company never holds an upload.

A link that a person makes by hand closes the held uploads of that record, and
adds the related records as **Attach to this record** does. If the uploader
cannot read the linked document, their upload closes without its name or its
level. The accounting entry of a posted expense gets the receipt that Documents
already links to that expense, without another decision.

A document can become restricted after its upload. The person who sent the file
then reads the state of the upload and the name of the file, but not the title
or the level of the document. The history of an upload gives the document, its
level, and the archive context only to a Documents administrator.

When two people send the same file at the same time, one upload goes to
Paperless and the other waits in **Needs attention**. If the first upload fails,
the second one is marked **Failed** and asks for the file again. An upload that
stays in **Sending to Documents** for more than 6 hours no longer holds the
others. If several documents contain the file, Documents offers one
that can be attached to the record.

Somebody can still delete the existing document in Paperless itself. While it
is in Trash, the held upload says so to a person who can read the document. A
Documents administrator restores the document, then the person attaches it. If nobody can restore it for the uploader,
or if the document is gone, a held attachment goes to the archive again by
itself, and its menu offers **Keep in Documents**. An upload that has no
attachment is marked **Failed** and asks for the file again.

A person who can edit the record can remove a held attachment from it. This
does not change the existing document, and closes the held upload.

An archived or held attachment leaves its record only when an available document
contains its current content. At that moment, Odoo keeps the document out of
Trash and asks Paperless for the document and its checksums. In all other cases,
the attachment counts as the last copy, and only a person with the
**Irreversible Actions** permission can remove it. This applies when the document
is in Trash, missing, or deleted, when the file was replaced and the new content
is not archived, and when Paperless does not answer. The refusal says what to do:
restore the document, wait for the archive, or try again.

`action_remove_from_record_keep_in_documents` on an attachment is the
recoverable form of this removal, for people and Agents with the same rights. It
works only when Paperless confirms the copy, and when the caller can attach that
document again. The answer gives the document in `document_id`, for
`link_to_record`. It never removes a last copy, also for a person with the
**Irreversible Actions** permission. Agents cannot use the general removal,
because it can delete a last copy.

The recoverable form also refuses, before any change, when the record is the
only way the caller has to the document: after the removal, the caller could not
attach it again.

A record can have two files that are versions of one document. When one of them
leaves the record, the document stays linked for the other one. A document does
not go to Trash with a removal while the record has another of its files.
A file counts in the document that contains its present content. If its new
content is not archived yet, the file still counts in its former document, so the
link stays until the archive has the new content.
When a file leaves the record, the link of its former document no longer names
it. A link that has no file left goes, as in a normal removal, if the person can
change that document. Otherwise the link stays and names no version.

Each way to delete an attachment applies these rules, for each type of record.
A file of a message that is not sent yet is not evidence, so its author can
remove it.

**Upload new
version** does not look for a copy in other documents: it always adds the file
to the open document.

An upload can ask for a confidentiality level. Without one, the record decides,
or the file is **Internal**. Odoo keeps the requested level, or refuses the
upload and explains why. It refuses a level below the one of the record. It
also refuses **HR restricted** and **Creator private** on a record that has
another level, because every reader of the record can open its files. The
receipt of `upload_from_odoo` and the result of `poll` give the level in
`confidentiality`. After the archive, that value comes from the document.

Automatic archiving normally keeps supporting attachments in the background
so routine record evidence does not flood Home. An authorized attachment menu
offers **Keep in Documents** for a native attachment whose policy is archive on
request. That action starts asynchronous archiving; the original remains on
the Odoo record and continues to open normally. Documents reuses an existing
archive root when content and classification match. If only the content matches,
the attachment is held as described above. Otherwise Documents creates one root
and links it back to the record. Replacing the content of that same attachment
later creates a new version rather than a second root.

Paperless reads the type of a file from its content, not from its name. When it
cannot read the type, for example a web page that is saved as `.txt`, the file
stays attached to its record and is not archived. The information icon of the
attachment gives the reason. This is not a failure: it does not show in
**Needs attention**, it does not stop a release, and Odoo does not send the
same content again. Every other refusal stays a failure until a person reads it.

A file that has never been sent to Documents can be removed through Odoo’s
existing **Delete Attachment** confirmation, without archiving it first.
**Discard** closes the confirmation and keeps the file. Deletion permanently
removes the local file; it does not put it in Documents Trash. Existing attachment
ownership and record access still apply. Deleting a file on a saved business
record also requires the existing **Irreversible Actions** permission. Once archiving has started, removal continues through the
existing Documents workflow; shared archived originals remain protected.

The attachment card shows whether the request is queued, being sent, indexed,
or needs review. After completion, **Open in Documents** opens that exact
archive identity in the Documents app. The record smart button shows one native
state at a time—Documents, Archiving, or Needs attention—rather than stacking
several counters in a broken stat-button layout. If archive schedulers are
paused, **Keep in Documents** fails before queuing and explicitly confirms that
the original is safe on the record.

The separate document-detail action can add a background relationship to **My
library** or remove a library relationship from it. That action changes only
the Odoo presentation role; it does not archive another file. Required
evidence cannot be demoted.

Context is additive. Projects receive **Projects** and one stable
**Project · Name** tag, Platform Billing receives one stable platform tag,
expenses use the canonical **Expenses** taxonomy, and accounting, HR, payroll,
tax and closing evidence receive their relevant business type. Existing manual
tags are never silently erased. A conflicting non-empty classification enters
**Needs attention**, except when a trusted, more-specific business policy
explicitly replaces a generic type. Access can be narrowed without creating a
false conflict; a request to relax existing confidentiality still requires
review.

For a mapped Contact, the same workspace composes archive correspondent mapping
and explicit Odoo relationships without duplicating results.

## Versions, Trash, and review

The current file is permanently visible under **File versions**, with label,
date, submitting user, preview, and download. **Earlier versions (N)** contains
the history. **Current** and **Received original** are distinct badges.
Restoring an earlier file creates a new current Paperless version and preserves
every prior version; it never overwrites the received original. A relationship
to a business record stores the exact supporting file-version identity, so a
later replacement does not silently change the evidence for an older business
decision. When a record needs several versions of one document, the relationship
keeps the first one and adds the others under **Evidence files**.

A document can go to Trash only after its last Odoo link is removed. When one
person links a document while another person moves it to Trash, only the first
action succeeds, and the other person reads why. The refusal
names the linked records that the person can see. It says when there are other
records that they cannot see, without a number. A link to a record that no
longer exists does not count; a permanent deletion still names it as a record
that no longer exists.

Trash and permanent deletion are also refused while an upload of the same file
waits in **Needs attention**. The refusal names the record of that upload only
to a person who can read it. The person who uploaded the file, or a Documents
administrator, selects **Attach to this record** or **Dismiss** first. If
somebody uploads the file at the same moment, Odoo asks you to try again.

A person can still use
Paperless to move a linked document to Trash. Such documents disappear from
ordinary search but retain their stable Odoo relationships. **Trash** shows
them as **In Trash**, suppresses normal edit/download actions, and offers
authorized Restore. Restore returns the same root and relationships. Permanent deletion is a separate
administrator and retention decision: it requires a reason and approval,
cannot bypass a hold, active Odoo relationship, or unexpired retention window,
and leaves an auditable Odoo tombstone rather than converting the item into an
unexplained missing reference.

When Trash is initiated from Odoo, the detail shows the initiating Odoo user
and time. Paperless 3.6.3's supported Trash response provides `deleted_at` but
does not identify the deleting user; a direct Paperless action is therefore
labelled honestly as moved in Paperless with the actor unavailable, rather
than guessing an audit identity.

The deployment effectively disables Paperless's automatic Trash expiry with a
100-year delay, leaving Odoo's audited retention decision in control. A direct
archive-administrator deletion is treated as an exceptional tombstone and
diagnostic finding; it never causes Odoo to invent a replacement document.

External Paperless ingestion is found by resumable synchronization. Items
without an Odoo company, confidentiality, or business decision enter **Needs
review**. Missing roots, processing failure, permission failure, duplicate
ambiguity, and unavailable previews use concise actionable states. The Odoo
business record remains usable during every Paperless outage. An already-open
detail retains cached classification, Odoo links, and version labels while
preview/download actions are unavailable, and offers one concise retry action.

## Permissions

Company access is explicit. Accountants see approved accounting evidence, not
unrelated internal, HR, or private material. HR files require the HR archive
role (**HR Document Reader**), also when they are linked to a record that the
person can read. That role does not replace access to the record: without the
right to read the linked employee or payslip, the person does not see its
documents either. This applies to every confidentiality level: an internal,
accounting, or private document that only an employee links is open only to people
who can read that employee. Search results and direct routes apply Odoo
authorization before
returning a title, tag, thumbnail, preview, version, or byte.

Direct Paperless work uses an individually mapped Paperless identity backed by
the same immutable Pocket `(issuer, subject)` as the Odoo user. Odoo and
Paperless use separate confidential OIDC clients; Pocket proves the person but
never supplies companies or document roles. Deep links are withheld until the
Pocket link, Paperless user, and document's Paperless object permissions are
synchronized. A tag, correspondent, Pocket group, saved view, or matching rule
never grants business access. Changes to an Odoo user's active companies,
Documents roles, active/Pocket state, Pocket link, or Paperless mapping
immediately resynchronize affected permissions. An access reduction fails
closed and rolls the Odoo change back when Paperless cannot revoke the old
permission safely.

Automatically archived documents are record-scoped: an internal user must be
able to read at least one active linked Odoo record. Project privacy,
assignees, collaborators, followers, company selection and product roles are
re-evaluated when they change. Portal uploaders keep their authorized Odoo
attachment workflow but do not receive Documents or direct Paperless access.

Canonical target finalization creates the individual Paperless social account,
links it to the existing Odoo user through that immutable subject, and applies
the exact authorized document set. The first login therefore authenticates an
already governed identity; it does not create or infer business access.

Tags, correspondents, document types, and shared Saved Views use Paperless's
supported unowned/shared form. Direct identities receive only the global model
permission needed to list those shared concepts; actual document visibility
still requires the per-document grant calculated by Odoo. Removing a document
grant therefore removes the title, metadata, preview, and bytes even though the
shared tag catalog remains usable.

## Deliberate boundaries

This capability does not replace Odoo attachments, Paperless administration,
collaborative editors, OCR, classifiers, or retention judgment. It does not
iframe or copy the Paperless frontend. Existing Odoo attachments remain when
deliberately archived. Final Odoo-generated legal or accounting outputs may
have an operational Odoo copy plus a Paperless archival copy; checksum, source,
and relationship make that deliberate duplication explicit. A trusted
`generated_final` origin queues that archival copy as `odoo_generated`
evidence; it follows the same retry, duplicate, and permission workflow as
other authoritative archive operations.

## Edit metadata on several documents

In Documents, filter the archive and use the separate selection checkboxes or
**Select this page**. Selection includes only the displayed page, never unseen
search results. Changing the search or page clears selection. Opening a document
still opens its detail without selecting it for an edit.

Choose **Edit metadata**, then **Add tags**, **Set correspondent** or **Set document
type**. Adding tags keeps existing archive tags, including tags not yet cached in
Odoo. Setting a correspondent or type replaces that field only. Review the fixed
list and change, then apply. Back and Cancel before applying make no changes.

Each document is checked using the current user's write access and selected
companies before an archive request. Completed changes remain completed if
another document is refused or unavailable. **Retry unresolved documents** checks
only the remaining documents and reads the archive before trying again. A lost
response after a remote write is shown as **Needs confirmation**, rather than a
claim that the document stayed unchanged. Closing the result does not undo edits.
During processing, **Stop after this document** lets the current request finish
and leaves remaining documents marked **Not attempted**. Completed changes are
kept; retry can continue the fixed selection.
After a browser reload, select the relevant documents again; reapplying the same
change reads current archive metadata and avoids repeating an already satisfied
write. Changes made separately in Paperless remain subject to Paperless's normal
concurrency behavior; this workflow does not lock the remote archive.

Batch editing does not change legal company, confidentiality, links, document
lifecycle or classifier settings. It uses the same per-document metadata path as
the detail editor, not Paperless's privileged bulk endpoint. Documents1.10.0 adds
this workspace workflow without a stored batch model or record backfill. The
independent evidence-upload1.9.1 change requires normal version reconciliation
when both branches are combined.

The workspace extension uses Odoo's native dialog, controls and permission facts.
Native server-action field updates and the pinned OCA `server_action_mass_edit`
wizard both use generic ORM `write`. They cannot update these intentionally
read-only cache fields or establish Paperless readback and per-document remote
outcomes. The existing archive metadata method supplies that supported boundary.
Its action policy is operational: writing the Odoo cache cannot reverse an
already completed Paperless edit. Ordinary sanctioned metadata editing remains
the supported way to make a deliberate correction.


## Attach original evidence to an existing business record

To list the archive files attached to a task, pass `linked_model: "project.task"`
and its `linked_id` to `documents_search` without a text query. The list uses
Odoo's links and each reader's document access. It does not search file content.
Use `documents_get_context` to inspect the versions and linked records of a result.

For an import audit, set `include_integrity: true` in `documents_get_context`.
A reader with access to the file receives each version’s stored original and
archive digests, labeled SHA-256 or legacy MD5. Compare the digest of the
corresponding file locally. A null variant means its digest is unavailable.
For the current version, Odoo requests headers for each known variant and
reports the byte count only when the archive identifies the same file by its
strong ETag. Historical sizes, unconfirmed lengths and counts beyond JSON clients’ safe
integer range are null. The default
read omits integrity details. This operation creates no download URL.

An Agent can attach a client-provided file, copy a readable `ir.attachment`, or
copy the current original of an accessible archived document onto an expense or
accounting entry. Use `documents_attach_source_evidence` in the companion MCP,
or the target's native `attach_source_evidence` method. This shortcut appends
owned native evidence in one transaction; it never moves or deletes the source.
An archive link alone does not satisfy the native expense receipt mechanism.

File transfers preserve the original filename, MIME type and exact bytes, up to
20 MiB. The result includes attachment/source IDs, byte size, SHA-256, native
checksum, uploader, creation time, native archive status and the target record
URL. The optional main-attachment flag selects the viewer's receipt explicitly;
leaving it false retains the current choice. Repeating the same target, filename,
MIME and bytes reuses the attachment and avoids another identical audit note.
Separate targets own separate rows while Odoo deduplicates their stored binary.

Archived copies use the same authorized original/version descriptor as the
native document download. A changed original checksum or incomplete transfer
aborts the operation. Pending archive permissions retain their native recovery
message. The selected original remains unchanged; no new bearer grant is issued.

The caller keeps native Odoo access and company rules. An approved expense may
reject new attachments under the same native rule that applies to a human.
Retain its original receipt and attach supplementary evidence to its accounting
entry when available. This action never submits, approves, posts, pays or
reconciles, and never changes a financial field. It adds an attributed internal
note without notifying followers. External archival is asynchronous: pending
means queued, not already archived.

For connector `fileParams`, supported local stdio roots, expired references and
unknown-outcome recovery, see the companion MCP's `docs/source-evidence-handoff.md`.
Local test data must be synthetic; never use an accounting source document from
production to demonstrate the upload.


### Direct file reads for Agents

When extracted text is incomplete, `documents_get_content` can request a
`binary` selection. Native `usl.document.mcp_read_binary` rechecks document,
version, linked-record and company access, then streams at most 4 MiB into the
authenticated response. It creates no download grant and changes no original,
accounting record or history. Explicit historical versions remain identifiable
after a replacement; the default selects the current version.

The response includes the actual size and SHA-256. Recognized archive checksums
are verified against the complete received bytes, including historical MD5;
unrecognized checksums are reported as unverified. Oversize, truncated and
mismatched responses return no partial file. Larger files retain the existing
download-URL workflow. Common images use MCP image content; PDF resource viewing
depends on the client and must be qualified separately from receipt of bytes.

Removing a native share or company access blocks subsequent file and integrity
reads under the same rules as the archive. Already downloaded bytes cannot be
recalled from a client. Bearer-grant expiry and revocation continue to apply to
the separate public download route.
