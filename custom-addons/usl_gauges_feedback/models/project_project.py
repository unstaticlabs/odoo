from odoo import fields, models


class ProjectProject(models.Model):
    _inherit = "project.project"

    # The record rules of the service identity read this flag, so the board is
    # fixed by an administrator and by the database, never by a request.
    usl_gauges_feedback_board = fields.Boolean(
        string="Receives Gauges App Feedback",
        groups="base.group_system",
        copy=False,
        readonly=True,
    )

    _usl_gauges_feedback_board_unique = models.UniqueIndex(
        "(usl_gauges_feedback_board) WHERE usl_gauges_feedback_board IS TRUE",
        "Only one board can receive the feedback of the Gauges app.",
    )
