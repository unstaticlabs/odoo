from datetime import timedelta

from odoo import api, fields, models


class GaugesFeedbackUsage(models.Model):
    _name = "usl.gauges.feedback.usage"
    _description = "Gauges Feedback Account Counter"

    account_key = fields.Char(required=True, index=True, readonly=True, help="Keyed hash of the app account.")

    @api.autovacuum
    def _gc_usage(self):
        # The daily vacuum runs at most 24 hours after a row expires: 48 hours in all.
        self.search([("create_date", "<", fields.Datetime.now() - timedelta(hours=24))]).unlink()


class GaugesFeedbackDay(models.Model):
    _name = "usl.gauges.feedback.day"
    _description = "Gauges Feedback Daily Counter"
    _rec_name = "day"

    day = fields.Date(required=True, readonly=True, help="Day in UTC.")
    accepted = fields.Integer(required=True, default=0, readonly=True)
    account_signal = fields.Boolean(readonly=True)
    total_signal = fields.Boolean(readonly=True)

    _day_unique = models.Constraint("UNIQUE(day)", "A day has one counter.")

    @api.autovacuum
    def _gc_days(self):
        self.search([("day", "<", fields.Date.today() - timedelta(days=30))]).unlink()
