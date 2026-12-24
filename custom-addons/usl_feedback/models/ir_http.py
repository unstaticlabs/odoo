from odoo import models


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        return {
            **super().session_info(),
            "usl_can_send_feedback": self.env["usl.feedback.submission"].has_access("create"),
        }
