# 5. Receive Gauges app feedback through a separate entry point

Date: 2026-12-24
Status: accepted

## Context

Users of the Gauges app send feedback by e-mail. The team wants one card for
each feedback, with its screenshot, on the Gauges board. The callers are app
users on the internet. They have no Odoo account, and this Odoo also holds the
accounts of several companies.

`usl_feedback` serves signed-in employees. It keeps drafts, starts an assistant
and works on its own board. An anonymous caller must reach none of that.

## Decision

A separate module, `usl_gauges_feedback`, owns one HTTP route. The route is
closed by default. It accepts JSON with a Firebase ID token, a short closed list
of fields and at most one JPEG.

- Odoo checks the token with Google's public keys. It stores no secret.
- An inactive user in a new group writes the card. That user can read one board
  and add cards to it. It cannot change or delete a card. Odoo creates the user
  when a person first opens the route, not during the installation.
- A Python parser accepts one plain JPEG and removes its metadata before Pillow
  reads it. Odoo keeps only the image that it wrote again.
- A register holds one row for each reference. The register row, the counters,
  the card and the image are one transaction. A row for each day makes two
  concurrent requests conflict, and Odoo's native retry runs the second again.
- The card states that the author is not verified. A person decides what
  happens next.

## Consequences

- One module can be closed or uninstalled without an effect on other work. The
  cards stay.
- Each accepted request changes the row of the day. Two accepted requests at the
  same time therefore run one after the other. The daily limit makes this cost
  small.
- Pillow still decodes untrusted pixels in an Odoo worker. The checks reduce this
  risk but do not remove it. Security updates of Pillow matter more now.
- An agent that reads a card reads text that a stranger wrote.
- Odoo does not copy the image to Paperless. A person can still send
  one from the card.
- The limit for each IP address belongs to the gateway, not to Odoo.

## Alternatives considered

- **Extend `usl_feedback`.** One defect would join anonymous callers to a module
  that reads employee drafts and starts an assistant.
- **Create cards from e-mail with the alias of the board.** This gives no proof
  of an app account, no limit for each account and no protection against a second
  card.
- **Let the app call the Odoo API with a shared key.** A key in a mobile app is
  public, and an Odoo key gives the rights of a user.
- **Run a separate service in front of Odoo.** It isolates the image reader
  better. It also adds a deployment and an Odoo credential to protect. Consider
  it again if the image reader becomes a real problem.
