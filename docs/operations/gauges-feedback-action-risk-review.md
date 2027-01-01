# Gauges feedback action-risk review

`usl_gauges_feedback` adds one route that the internet can reach. This review
covers version `saas~19.3.1.0.0`. The [runbook](gauges-feedback-runbook.md) holds
the contract, the gateway settings and the rollback.

## Assets and callers

The database holds the accounts, contacts and documents of several companies. The
caller is anonymous until the token check. After it, the caller is an app account
that anybody can create. The token limits abuse. It does not make the text true.

## Protections

| ID | Protection | Where |
|---|---|---|
| P1 | Closed by default. Closed also if the board or the Firebase project is missing. Refused before the body is read | `controllers/main.py::_admit` |
| P2 | RS256 token, exact project, exact issuer, dates, Google's public keys only | `services/firebase.py` |
| P3 | Closed field list. The board and column come from settings, in a clean context | `services/submission.py`, `models/receipt.py` |
| P4 | No Odoo session. An inactive identity with one group adds cards to one board. Odoo creates it when a person first opens the entry point | `security/`, `models/intake_settings.py` |
| P5 | One plain JPEG, checked before the reader opens it, written again | `services/jpeg.py` |
| P6 | Bounded text without control, direction or hidden characters, escaped | `services/submission.py`, `models/receipt.py` |
| P7 | The tag and the first line of the card say that the author is not verified | `models/receipt.py` |
| P8 | Limits for each account and in total, exact under concurrency, with a signal | `models/receipt.py` |
| P9 | 2 MiB at most, decided on `Content-Length` | `controllers/main.py::_admit` |
| P10 | No e-mail, contact, assistant or document archive. No address from the text is opened | `models/receipt.py` |
| P11 | Status and reference only. Logs name the type of an error, not its text | `controllers/main.py` |
| P12 | One register row for each reference, in the transaction of the card | `models/receipt.py` |

Each protection has a test with its number in
`custom-addons/usl_gauges_feedback/tests/`. The concurrency tests use separate
PostgreSQL transactions that commit.

## Elevated access

- The controller runs the register as superuser. The register and the counters
  are read-only for administrators, and no other group can read them.
- The card is written without superuser rights, as the service identity.
- The first opening creates the service identity. The guards of the stored
  settings and of `res.users.create` stay in force, so a person needs
  **Irreversible Actions** to open or close the entry point.
- The attachment uses superuser rights for one creation, because native Odoo
  requires write access to the card. Its name, type and card are fixed.
- The signal uses superuser rights to add one activity for the board manager.

## Choices to know

- Direct attachments of a task normally go to Paperless. This module skips that
  queue, so that Odoo makes no other copy of an image from a stranger. A person
  can still send it from the card.
- A refused image does not count toward the limits of the account. The gateway
  limit for each address covers this case.
- A copied token works until it expires, one hour at most. Odoo does not ask
  Google if the account is disabled, because that needs a secret.
- A person who makes many app accounts can use up the daily total. Real users then
  get `too_many` until the next UTC day. The damage stops at 50 cards.
- Every person who can read the board can read the cards, with the e-mail address
  if the user gave one. This includes portal users if the board admits them.
  Check the followers of the board before you open the entry point.

## Accepted risks

1. A malicious image can attack Pillow or libjpeg. The parser removes metadata,
   rare JPEG types and large sizes first. Pixel data still reaches the library.
2. Feedback text can try to give orders to an agent. The card says that the text
   is evidence. A person moves the card to build.

## Rollback

Close the entry point in the Project settings. That stops all effects. Uninstall
the module to remove the code. The cards stay.
