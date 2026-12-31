# Gauges app feedback runbook

`usl_gauges_feedback` receives feedback from the Gauges app and adds one card to
the first column of one board. The entry point is closed after installation. A
person opens it, never an agent.

## Request

`POST /usl/gauges-feedback/v1`

| Header | Value |
|---|---|
| `Authorization` | `Bearer <Firebase ID token>` |
| `Content-Type` | `application/json` |
| `Content-Length` | Required, 2 MiB at most |

| Field | Required | Rule |
|---|---|---|
| `reference` | Yes | UUID that the app makes for one feedback and keeps for each retry |
| `kind` | Yes | `problem`, `idea` or `other` |
| `message` | Yes | 1 to 4,000 characters |
| `app_version` | Yes | 1 to 32 characters |
| `platform` | Yes | `ios`, `android` or `web` |
| `email` | No | 254 characters at most |
| `include_account_id` | No | `true` adds the account ID from the token to the card |
| `error_text` | No | 2,000 characters at most |
| `image_jpeg_base64` | No | One JPEG in Base64, 1 MiB and 2,000 pixels for each side at most |

Odoo ignores all other fields. It removes the metadata of the image, so the app
must send the pixels upright. Send no Exif orientation.

## Answers

The body is JSON: `status`, and `reference` for `created`, `duplicate` and
`reference_conflict`. An answer never holds a card number or an error detail.

| Code | `status` | What the app does |
|---|---|---|
| 201 | `created` | Show "Sent" and delete the draft |
| 200 | `duplicate` | Show "Sent" and delete the draft |
| 400, 411, 413, 415 | `rejected` | Keep the draft. A retry of the same content gives the same answer |
| 401 | `unauthenticated` | Refresh the token and try one more time. Then keep the draft |
| 409 | `reference_conflict` | Make a new reference and send again |
| 429 | `too_many` | Keep the draft and try again later |
| 503 | `unavailable` | Keep the draft and try again later |
| Other, or no answer | | Keep the draft and try again later with the same reference |

If the user changes the content, the app makes a new reference. The gateway can
answer 413, 429 or 503 without a JSON body, so the app must read the code first.

## Prepare the gateway

Do this before you open the entry point. The configuration is in the GitOps
repository, for the staging stack and for the production stack.

Add an exact `location = /usl/gauges-feedback/v1` with these rules:

1. Accept `POST` and `OPTIONS` only.
2. Set `client_max_body_size 2m` and keep request buffering on.
3. Limit requests for each client address. Use the real address of the client, not
   the address of a proxy in front of the gateway. Do not count `OPTIONS`.
4. Limit simultaneous connections for each client address, and use short read
   timeouts.
5. Add `Access-Control-Allow-Origin: *` to the 413, 429 and 503 answers that nginx
   makes. Without it, a browser hides the code from the web app.
6. Keep request headers and bodies out of the logs.
7. Send no other host and no other path to this location.

Then check that the Odoo container can open `https://www.googleapis.com`. Odoo
reads Google's public keys there and calls no other address.

## Open the entry point

1. Test on staging first, with a test account of the app.
2. Check who can read the board. A card can hold the e-mail address of a user.
3. Sign in as an administrator and open **Project > Configuration > Settings**. This
   administrator also needs **Irreversible Actions**, because Odoo protects each
   stored setting and the creation of a user.
4. In **Gauges App**, choose the board and enter the Firebase project ID.
5. Check the limits. The defaults are 3 for each account and hour, 10 for each
   account and day, and 50 for each UTC day in total.
6. Select **Gauges App Feedback** and save. The first time, Odoo also creates the
   inactive user `usl-gauges-feedback-intake`, which writes the cards. The module
   does not create it during an installation, because the release check refuses an
   upgrade that adds a user.
7. Send one feedback from the app. Check the card, its tag and its image.

## Respond to abuse

Odoo refuses requests above a limit. It also plans one activity a day, for each
kind of limit, for the manager of the board. Odoo sends no e-mail for it.

1. As an administrator with **Irreversible Actions**, clear **Gauges App Feedback**
   and save. The next request gets `503 unavailable`, and Odoo reads no body.
2. Look at the new cards. Archive or delete the ones that are abuse.
3. If the requests continue, block the path at the gateway.

## Roll back

1. Clear **Gauges App Feedback** and save. This is enough to stop all effects.
2. To remove the code, uninstall `usl_gauges_feedback`. The cards and their images
   stay. The register, the counters, the settings and the tag go.
3. Remove the gateway location.

After an uninstallation the register is gone. If you install the module again, a
late retry of an old feedback makes a second card.

## Data

- The register keeps the reference, a hash of the content and a link to the card.
- The counter for each account keeps a keyed hash. The daily vacuum deletes it
  less than 48 hours after the request.
- The card keeps the e-mail address and the support code only if the user sent
  them. Delete the card to delete them.
- A neutralized copy of the database starts with a closed entry point.
- Do not enable `debug_sql` logs in production. They contain all values.
