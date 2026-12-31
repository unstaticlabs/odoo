from odoo import _, fields, models
from odoo.exceptions import UserError


class UslProjectMilestoneCreate(models.TransientModel):
    _name = "usl.project.milestone.create"
    _description = "Create the milestone of a card"
    _explanation = "The project, name and deadline of the milestone that will deliver a card."

    task_id = fields.Many2one("project.task", required=True, readonly=True)
    card_project_id = fields.Many2one(related="task_id.project_id", string="Card Project")
    project_id = fields.Many2one(
        "project.project", string="Project", required=True,
        domain="[('allow_milestones', '=', True), ('is_template', '=', False), ('id', '!=', card_project_id)]",
    )
    name = fields.Char(required=True)
    deadline = fields.Date()

    def action_create(self):
        self.ensure_one()
        task = self.task_id
        if task.usl_milestone_id:
            raise UserError(_("This card already has a milestone."))
        if not self.project_id.allow_milestones:
            raise UserError(_("This project does not use milestones."))
        # The card's own defaults must not reach the new milestone.
        milestone = self.env["project.milestone"].with_context(default_project_id=self.project_id.id).create({
            "name": self.name, "project_id": self.project_id.id, "deadline": self.deadline,
        })
        task.usl_milestone_id = milestone
        return {"type": "ir.actions.act_window_close"}
