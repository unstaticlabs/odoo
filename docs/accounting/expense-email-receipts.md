# Receipt emails on expenses

An incoming Google Play receipt can contain both the purchase confirmation and
an attachment containing generic terms of use. Identical terms do not establish
that two expenses concern the same purchase.

The expense identifies a receipt only when the readable email body names Google
Play and contains an English or French order-number label with one complete
transaction reference. Renewal suffixes remain part of that reference. Conflicting
references or references split across markup are left for manual review. Filenames,
links and hidden scripts do not establish receipt identity.

Content-confirmed generic terms remain attached in their original form. Odoo reads
a text or HTML file once, when it reaches the expense, and stores that it is only
terms; images and PDFs are never read for this. Such a file is excluded from
automatic main-receipt selection and same-receipt warnings. Unknown files retain
the native behavior. An explicitly selected genuine replacement
receipt remains authoritative; existing email evidence is retained.

For an incoming draft or submitted expense without an existing receipt, Odoo can
render the confirmation into a PDF and select it as the main receipt. It retains
the email and every original attachment. A failed rendering leaves the original
conversation available. An existing receipt or split family is not replaced.
The PDF is attached to the expense itself and also linked to the source message, so
the native preview, access rules and posting treat it like any receipt of the
expense. Pending linked-receipt retrievals are superseded through
their native generation fence when the rendered receipt is selected.

**Receipt email** (**Courriel justificatif** in French) opens the native HTML rendering
from the expense without running the PDF engine again. Opening a foreground tab retains the native form behavior: Odoo may save pending edits when the expense tab becomes hidden. On a phone the link appears in the
native smart-button menu. Existing approved expenses gain this reading path
without creating an attachment, changing their main receipt or resetting their
approval. The correction paths documented in Documents still apply when an
operator needs to replace an approved expense's own receipt.

Opening **Receipt email** from an expense requires current access to both the
expense and its source conversation in the selected companies. Split parts use their readable original expense's
conversation in the same company. The rendered PDF follows the access of the expense;
the HTML link, which shows the original email, still follows the source conversation.
Native posting copies the rendered PDF with the other expense files to the accounting
entry. Native attachment downloads keep Odoo’s existing temporary-token semantics;
this feature does not invalidate tokens already issued. The authenticated HTML link
rechecks current rights.

Same-receipt warnings compare complete readable email identities and genuine
file checksums within native access rules, in a fixed number of queries however
many expenses are listed. They remain advisory and do not change
amounts, taxes, approval, accounting entries or reconciliation. Three distinct
renewal references remain distinct; a second readable email with the same complete
reference can still identify a true duplicate.
