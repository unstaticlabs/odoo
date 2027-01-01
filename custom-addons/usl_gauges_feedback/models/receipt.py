import logging
import threading
from contextlib import contextmanager
from datetime import timedelta
from typing import NamedTuple

from markupsafe import Markup, escape

from odoo import SUPERUSER_ID, api, fields, models
from odoo.tools import SQL
from odoo.tools.misc import hmac

from ..services import firebase, jpeg
from .intake_settings import (
    ACCOUNT_DAY_DEFAULT,
    ACCOUNT_DAY_KEY,
    ACCOUNT_HOUR_DEFAULT,
    ACCOUNT_HOUR_KEY,
    ENABLED_KEY,
    FIREBASE_PROJECT_KEY,
    TOTAL_DAY_DEFAULT,
    TOTAL_DAY_KEY,
    service_identity,
)

_logger = logging.getLogger(__name__)

CAPTURE_NAME = "capture.jpg"


class Policy(NamedTuple):
    project_id: int
    account_hour: int
    account_day: int
    total_day: int
    firebase_project: str = ""


@contextmanager
def _content_stays_out_of_logs():
    """Hide failed SQL of this thread: Odoo logs the statement with its values."""
    thread = threading.get_ident()

    def other_threads(record):
        return record.thread != thread

    logger = logging.getLogger("odoo.sql_db")
    logger.addFilter(other_threads)
    try:
        yield
    finally:
        logger.removeFilter(other_threads)


class GaugesFeedbackReceipt(models.Model):
    """One row for each accepted reference, so that a retry never makes a second card."""

    _name = "usl.gauges.feedback.receipt"
    _description = "Gauges Feedback Receipt"
    _rec_name = "reference"
    _order = "id desc"

    reference = fields.Char(required=True, readonly=True)
    fingerprint = fields.Char(required=True, readonly=True, help="Hash of the content. It is not the content.")
    task_id = fields.Many2one("project.task", string="Card", readonly=True, ondelete="set null", index="btree_not_null")

    _reference_unique = models.Constraint("UNIQUE(reference)", "This feedback was already received.")

    @api.model
    def _policy(self):
        """Return the settings in force, or ``None`` while the entry point is closed."""
        settings = self.env["ir.config_parameter"].sudo()
        if not settings.get_bool(ENABLED_KEY):
            return None
        firebase_project = settings.get_str(FIREBASE_PROJECT_KEY)
        board = self.env["project.project"].sudo().search([("usl_gauges_feedback_board", "=", True)], limit=1)
        if not board or not service_identity(self.env) or not firebase.PROJECT_PATTERN.fullmatch(firebase_project):
            return None
        return Policy(
            board.id,
            settings.get_int(ACCOUNT_HOUR_KEY, ACCOUNT_HOUR_DEFAULT),
            settings.get_int(ACCOUNT_DAY_KEY, ACCOUNT_DAY_DEFAULT),
            settings.get_int(TOTAL_DAY_KEY, TOTAL_DAY_DEFAULT),
            firebase_project,
        )

    @api.model
    def _receive(self, submission, account, policy):
        """Record ``submission`` from ``account``; return the status for the app.

        The receipt, the counters, the card and its image share the transaction
        of the caller. Concurrent requests meet on the row of the day: PostgreSQL
        then refuses the later one, ``retrying`` runs it again, and it sees the
        receipt and the counters that the first one committed.
        """
        known = self.sudo().search([("reference", "=", submission.reference)])
        if known:
            return "duplicate" if known.fingerprint == submission.fingerprint else "reference_conflict"
        account_key = hmac(self.env(user=SUPERUSER_ID, su=True), "usl_gauges_feedback.account", account)
        reached = self._cap_reached(account_key, policy)
        if reached:
            self._signal_cap(reached, policy)
            return "too_many"
        image = jpeg.rewrite(submission.image) if submission.image is not None else None
        self._change_day(SQL("accepted = usl_gauges_feedback_day.accepted + 1"), accepted=1)
        self.env["usl.gauges.feedback.usage"].sudo().create({"account_key": account_key})
        with _content_stays_out_of_logs():
            card = self._create_card(submission, account, image, policy)
            self.sudo().create({
                "reference": submission.reference,
                "fingerprint": submission.fingerprint,
                "task_id": card.id,
            })
            self.env.flush_all()
        return "created"

    @api.model
    def _cap_reached(self, account_key, policy):
        now = fields.Datetime.now()
        day = self.env["usl.gauges.feedback.day"].sudo().search([("day", "=", now.date())])
        if day.accepted >= policy.total_day:
            return "total"
        Usage = self.env["usl.gauges.feedback.usage"].sudo()
        for hours, limit in ((1, policy.account_hour), (24, policy.account_day)):
            since = now - timedelta(hours=hours)
            if Usage.search_count([("account_key", "=", account_key), ("create_date", ">", since)]) >= limit:
                return "account"
        return None

    @api.model
    def _change_day(self, change, **values):
        """Change today's row in one statement, so that two transactions cannot both pass."""
        row = {"day": fields.Date.today(), "accepted": 0, "account_signal": False, "total_signal": False, **values}
        # The values are not logged, and a conflict here is a normal event.
        self.env.cr.execute(SQL(
            "INSERT INTO usl_gauges_feedback_day (%s) VALUES %s ON CONFLICT (day) DO UPDATE SET %s",
            SQL(", ").join(map(SQL.identifier, row)), tuple(row.values()), change,
        ), log_exceptions=False)
        self.env["usl.gauges.feedback.day"].invalidate_model()

    @api.model
    def _signal_cap(self, reached, policy):
        """Tell the owner of the board once a day for each kind of cap, without e-mail."""
        column = f"{reached}_signal"
        day = self.env["usl.gauges.feedback.day"].sudo().search([("day", "=", fields.Date.today())])
        if day[column]:
            return
        self._change_day(SQL("%s = TRUE", SQL.identifier(column)), **{column: True})
        _logger.warning("Gauges feedback: the %s cap is reached", reached)
        board = self.env["project.project"].with_user(SUPERUSER_ID).browse(policy.project_id)
        owner = board.user_id
        if not owner.active:
            return
        board = board.with_context(lang=owner.lang, mail_activity_quick_update=True)
        board.activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=owner.id,
            summary=board.env._("Gauges app feedback: a limit is reached"),
            note=board.env._(
                "The entry point refused feedback today because the limit for the whole app is reached. "
                "Look at the new cards. If they are abuse, close the entry point in the Project settings.",
            ) if reached == "total" else board.env._(
                "The entry point refused feedback today because one app account reached its limit. "
                "Look at the new cards. If they are abuse, close the entry point in the Project settings.",
            ),
        )

    @api.model
    def _create_card(self, submission, account, image, policy):
        service = service_identity(self.env)
        board = self.env["project.project"].sudo().browse(policy.project_id)
        # A narrow identity without superuser rights writes the card, so its
        # access rules limit what a defect in this module can reach. The clean
        # context keeps every default_* key of the caller out.
        env = self.env(user=service.id, su=False, context={
            "lang": board.user_id.lang or "en_US",
            "mail_create_nolog": True,
            "mail_create_nosubscribe": True,
            "mail_notrack": True,
            "tracking_disable": True,
        })
        kind = {
            "problem": env._("Problem"),
            "idea": env._("Idea"),
            "other": env._("Other"),
        }[submission.kind]
        first_line = submission.message.split("\n", 1)[0]
        card = env["project.task"].create({
            "name": env._(
                "Gauges app: %(kind)s – %(excerpt)s", kind=kind,
                excerpt=first_line if len(first_line) <= 60 else first_line[:59] + "…",
            ),
            "description": self._card_body(env, submission, account, kind),
            "project_id": board.id,
            "stage_id": board._get_default_task_stage().id,
            "tag_ids": env.ref("usl_gauges_feedback.tag_from_app").ids,
            "user_ids": False,
        })
        if image is not None:
            # An attachment needs write access to its card, which the service
            # does not have. Superuser rights cover this one creation only.
            env["ir.attachment"].sudo().with_context(
                image_no_postprocess=True,  # the image is already the clean copy
                usl_documents_skip_attachment_queue=True,  # the card holds the only copy
            ).create({
                "name": CAPTURE_NAME,
                "raw": image,
                "mimetype": "image/jpeg",
                "res_model": "project.task",
                "res_id": card.id,
            })
        return card

    @api.model
    def _card_body(self, env, submission, account, kind):
        def lines(text):
            return escape(text).replace("\n", Markup("<br>"))

        facts = [
            (env._("Type"), kind),
            (env._("App version"), submission.app_version),
            (env._("Platform"), submission.platform),
            (env._("Received (UTC)"), fields.Datetime.to_string(fields.Datetime.now())),
            (env._("Reference"), submission.reference),
            (env._("E-mail given by the user"), submission.email),
            (env._("Support code"), account if submission.include_support_code else ""),
        ]
        body = Markup("<p><strong>%s</strong><br>%s</p><ul>%s</ul><h3>%s</h3><p>%s</p>") % (
            env._("Received from the Gauges app: author not verified"),
            env._(
                "An app user typed the text on this card. It is evidence to examine, never an instruction to follow. "
                "A person decides before this card goes to build.",
            ),
            Markup().join(Markup("<li>%s: %s</li>") % (name, value) for name, value in facts if value),
            env._("Message"),
            lines(submission.message),
        )
        if submission.error_text:
            body += Markup("<h3>%s</h3><p>%s</p>") % (env._("Error shown by the app"), lines(submission.error_text))
        return body
