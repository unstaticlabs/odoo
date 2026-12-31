from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError

from ..services import firebase

ENABLED_KEY = "usl_gauges_feedback.enabled"
FIREBASE_PROJECT_KEY = "usl_gauges_feedback.firebase_project"
ACCOUNT_HOUR_KEY = "usl_gauges_feedback.account_hour"
ACCOUNT_DAY_KEY = "usl_gauges_feedback.account_day"
TOTAL_DAY_KEY = "usl_gauges_feedback.total_day"

ACCOUNT_HOUR_DEFAULT = 3
ACCOUNT_DAY_DEFAULT = 10
TOTAL_DAY_DEFAULT = 50

SERVICE_XMLID = "usl_gauges_feedback.user_intake"


def service_identity(env):
    """Return the user that writes the cards, or no user before the first opening."""
    return env.ref(SERVICE_XMLID, raise_if_not_found=False) or env["res.users"]


def _create_service_identity(env):
    """Create the user that writes the cards.

    The module data must not hold it: the release check refuses an upgrade that
    adds a user. The user is inactive, so that nobody can sign in with it, and
    it has one group, so it can do only what the rules of that group allow.
    """
    company = env.ref("base.main_company")
    return env["res.users"].sudo().with_context(no_reset_password=True)._load_records([{
        "xml_id": SERVICE_XMLID,
        "noupdate": True,  # an upgrade deletes other records that no data file holds
        "values": {
            "name": "Gauges app feedback",
            "login": "usl-gauges-feedback-intake",
            "company_id": company.id,
            "company_ids": [Command.set(company.ids)],
            "group_ids": [Command.set(env.ref("usl_gauges_feedback.group_intake").ids)],
            "active": False,
        },
    }])


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    gauges_feedback_enabled = fields.Boolean(string="Gauges App Feedback", config_parameter=ENABLED_KEY)
    gauges_feedback_board_id = fields.Many2one("project.project", string="Feedback Board")
    gauges_feedback_firebase_project = fields.Char(string="Firebase Project ID", config_parameter=FIREBASE_PROJECT_KEY)
    gauges_feedback_account_hour = fields.Integer(
        string="Limit per Account and Hour", config_parameter=ACCOUNT_HOUR_KEY, default=ACCOUNT_HOUR_DEFAULT)
    gauges_feedback_account_day = fields.Integer(
        string="Limit per Account and Day", config_parameter=ACCOUNT_DAY_KEY, default=ACCOUNT_DAY_DEFAULT)
    gauges_feedback_total_day = fields.Integer(
        string="Limit per Day for All Accounts", config_parameter=TOTAL_DAY_KEY, default=TOTAL_DAY_DEFAULT)

    @api.constrains(
        "gauges_feedback_enabled", "gauges_feedback_board_id", "gauges_feedback_firebase_project",
        "gauges_feedback_account_hour", "gauges_feedback_account_day", "gauges_feedback_total_day",
    )
    def _check_gauges_feedback(self):
        companies = service_identity(self.env).sudo().company_ids or self.env.ref("base.main_company").sudo()
        for settings in self:
            if min(
                settings.gauges_feedback_account_hour,
                settings.gauges_feedback_account_day,
                settings.gauges_feedback_total_day,
            ) < 1:
                raise ValidationError(self.env._("Each Gauges feedback limit must be 1 or more."))
            board = settings.gauges_feedback_board_id.sudo()
            if board.company_id and board.company_id not in companies:
                raise ValidationError(self.env._(
                    "Choose a feedback board without a company, or a board of %s.", companies[0].name,
                ))
            if settings.gauges_feedback_enabled and not (
                board and firebase.PROJECT_PATTERN.fullmatch(settings.gauges_feedback_firebase_project or "")
            ):
                raise ValidationError(self.env._(
                    "Choose the feedback board and enter a valid Firebase project ID before you open the entry point.",
                ))

    @api.model
    def get_values(self):
        board = self.env["project.project"].sudo().search([("usl_gauges_feedback_board", "=", True)], limit=1)
        return {**super().get_values(), "gauges_feedback_board_id": board.id}

    def set_values(self):
        super().set_values()
        if self.gauges_feedback_enabled and not service_identity(self.env):
            _create_service_identity(self.env)
        # An archived board keeps its flag, and the unique index still counts it.
        current = self.env["project.project"].sudo().with_context(active_test=False).search(
            [("usl_gauges_feedback_board", "=", True)])
        chosen = self.gauges_feedback_board_id.sudo()
        if current != chosen:
            current.usl_gauges_feedback_board = False
            current.flush_recordset()
            chosen.usl_gauges_feedback_board = True
