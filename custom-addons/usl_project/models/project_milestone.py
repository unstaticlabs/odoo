from odoo import api, fields, models
from odoo.fields import Domain


class ProjectMilestone(models.Model):
    _inherit = "project.milestone"

    usl_card_id = fields.Many2one(
        "project.task", string="Delivers", compute="_compute_usl_card_id",
        compute_sudo=False, search="_search_usl_card_id", groups="base.group_user",
        help="The card of another project that this milestone delivers.",
    )

    @api.depends_context("uid", "allowed_company_ids")
    def _compute_usl_card_id(self):
        cards = self.env["project.task"].with_context(active_test=False).search(
            [("usl_milestone_id", "in", self.ids)],
        ).grouped("usl_milestone_id")
        for milestone in self:
            milestone.usl_card_id = cards.get(milestone, False)

    @api.constrains("project_id")
    def _check_usl_card_is_elsewhere(self):
        # The card's own constraint, reached from the milestone's side.
        self.env["project.task"].sudo().with_context(active_test=False).search(
            [("usl_milestone_id", "in", self.ids)],
        )._check_usl_milestone_is_elsewhere()

    def _search_usl_card_id(self, operator, value):
        if operator == "any":
            # A text search or a condition on the card: only cards the person can read.
            cards = self.env["project.task"].with_context(active_test=False).search(
                Domain("usl_milestone_id", "!=", False) & Domain(value),
            )
            return Domain("id", "in", cards.usl_milestone_id.ids)
        if operator not in ("in", "not in"):
            return NotImplemented
        linked = self.env["project.task"].sudo().with_context(active_test=False).search(
            [("usl_milestone_id", "!=", False)],
        )
        domain = Domain("id", "in", linked.filtered(lambda task: task.id in value).usl_milestone_id.ids)
        if False in value:
            domain |= Domain("id", "not in", linked.usl_milestone_id.ids)
        return domain if operator == "in" else ~domain

    @api.depends_context("uid", "usl_milestone_with_project")
    def _compute_display_name(self):
        super()._compute_display_name()
        if not self.env.context.get("usl_milestone_with_project"):
            return
        # A link's name is computed as the system: name the project only to
        # someone who can read the milestone.
        for milestone in self.sudo(False)._filtered_access("read"):
            milestone_name = self.browse(milestone.id)
            milestone_name.display_name = f"{milestone_name.display_name} ({milestone.project_id.display_name})"

    def action_view_tasks(self):
        action = super().action_view_tasks()
        action["name"] = self.display_name
        # Native action URLs persist active_id, so reload can rebuild the milestone
        # domain and defaults rather than relying on a transient button context.
        action["context"].update({
            "active_model": self._name,
            "active_id": self.id,
            "active_ids": self.ids,
        })
        return action
