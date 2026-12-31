# Read near task deadlines in days

On a project task card, a deadline up to 45 days ahead reads as a number of
days, such as "In 40 days", even when it falls next month or next year.

- **Where.** Every Kanban card of project tasks: a project's tasks, **My
  Tasks**, **All Tasks** and the swimlane view, which share the same card.
- **The rule.** A deadline 31 to 45 days ahead reads "In X days" ("Dans X
  jours" in French). Day 45 is included.
- **Unchanged.** Up to 30 days ahead, Odoo already counts in days. From 46 days
  ahead, the card says "Next month", "Next year" or "In 2 months" as before, and
  shows the date beyond 99 days. Today, past deadlines, the colours and the
  exact date in the tooltip are unchanged. Done and cancelled tasks still show
  no deadline.
- **Not here.** Task lists, the To-do app, the customer portal and every other
  screen that shows a remaining-days date (invoices, transfers, purchases,
  activities) keep Odoo's display.

The card uses `usl_task_remaining_days`, a variant of Odoo's `remaining_days`
field in `usl_project`. Odoo's own field is not changed, so the other screens
and future Odoo upgrades are not affected. Nothing is stored: the text is
computed in the browser, in the user's language.
