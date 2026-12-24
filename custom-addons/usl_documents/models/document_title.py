"""The title of a document belongs to the people who can read the document."""

from odoo import SUPERUSER_ID, _, api, models


class UslDocument(models.Model):
    _inherit = "usl.document"

    @api.depends_context("uid", "lang")
    def _compute_display_name(self):
        """Name a document only to the people who can read it.

        Odoo names the target of a relation with elevated rights. The rows that
        a person keeps, such as a star, a message, or a business record, would
        then follow the title of a document after the access to it ended.
        """
        super()._compute_display_name()
        if not self.env.su or self.env.uid == SUPERUSER_ID:
            return
        documents = self.filtered("id")
        if not documents:
            return
        hidden = documents - documents._open_to(self.env.user)
        hidden.display_name = _("Document without access")

    def _open_to(self, user):
        """Return the documents that this person can open, in any company."""
        return (
            self.with_user(user)
            .with_context(allowed_company_ids=user.sudo().company_ids.ids)
            ._filtered_access("read")
            .with_env(self.env)
        )

    def write(self, vals):
        result = super().write(vals)
        if not {
            "company_id",
            "confidentiality",
            "accounting_evidence",
            "access_scope",
            "permitted_user_ids",
        }.isdisjoint(vals):
            # A read earlier in this transaction keeps its access answer.
            self.env.transaction.invalidate_access_cache("usl.document")
            self._refresh_activity_titles()
        return result

    def _refresh_activity_titles(self):
        """An activity stores the title: follow the access of its assignee."""
        activities = self.env["mail.activity"].sudo().with_context(
            active_test=False,
        ).search([("res_model", "=", "usl.document"), ("res_id", "in", self.ids)])
        self.env.add_to_compute(activities._fields["res_name"], activities)


class MailActivity(models.Model):
    _inherit = "mail.activity"

    @api.depends("user_id")
    def _compute_res_name(self):
        super()._compute_res_name()
        for activity in self:
            user = activity.user_id
            if activity.res_model != "usl.document" or not user:
                continue
            document = self.env["usl.document"].browse(activity.res_id)
            if not document._open_to(user):
                activity.res_name = _("Document without access")


class MailMessage(models.Model):
    _inherit = "mail.message"

    @api.depends_context("uid", "lang")
    def _compute_record_name(self):
        """The title of a document depends on the reader."""
        super()._compute_record_name()
