from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.project.models.project_task import CLOSED_STATES


class ProjectTask(models.Model):
    """A card on one board can be the milestone of another project.

    The card stores the link. Portal users read a fixed list of task fields, which
    leaves these out, but every milestone field: the reverse side would have shown them.
    """

    _inherit = "project.task"

    usl_milestone_id = fields.Many2one(
        "project.milestone", string="Linked Milestone", ondelete="set null", copy=False,
        help="The milestone of another project that delivers this card.",
    )
    usl_show_milestone_tab = fields.Boolean(
        string="Show Milestone Tab", compute="_compute_usl_milestone", compute_sudo=False,
    )
    usl_milestone_project_id = fields.Many2one(
        "project.project", string="Milestone Project", compute="_compute_usl_milestone", compute_sudo=False,
    )
    usl_milestone_deadline = fields.Date(
        string="Milestone Deadline", compute="_compute_usl_milestone", compute_sudo=False,
    )
    # Not a related field: it must list only the tasks the person can read, and
    # removing one from the list must never reach the tasks they cannot.
    usl_milestone_task_ids = fields.Many2many(
        "project.task", string="Milestone Tasks", compute="_compute_usl_milestone",
        compute_sudo=False, readonly=False,
    )
    usl_milestone_closed_count = fields.Integer(
        string="Closed Milestone Tasks", compute="_compute_usl_milestone", compute_sudo=False,
    )

    _usl_milestone_unique = models.Constraint(
        "UNIQUE (usl_milestone_id)",
        "This milestone is already the milestone of another card. Unlink it there first.",
    )

    @api.depends("project_id", "usl_milestone_id")
    @api.depends_context("uid", "allowed_company_ids")
    def _compute_usl_milestone(self):
        linked = {task: task.sudo().usl_milestone_id.sudo(False) for task in self}
        readable = self.env["project.milestone"].union(*linked.values())._filtered_access("read")
        by_milestone = self.env["project.task"].search(
            [("milestone_id", "in", readable.ids)],
        ).grouped("milestone_id") if readable else {}
        for task in self:
            milestone = linked[task] & readable
            tasks = by_milestone.get(milestone, self.browse()) if milestone else self.browse()
            project = task.sudo().project_id
            task.usl_show_milestone_tab = bool(project) and (
                bool(milestone) if linked[task] else not project.allow_milestones
            )
            task.usl_milestone_project_id = milestone.project_id
            task.usl_milestone_deadline = milestone.deadline
            task.usl_milestone_task_ids = tasks
            task.usl_milestone_closed_count = len(tasks.filtered(lambda one: one.state in CLOSED_STATES))

    @api.constrains("usl_milestone_id", "project_id")
    def _check_usl_milestone_is_elsewhere(self):
        for task in self.sudo():
            if task.usl_milestone_id and task.usl_milestone_id.project_id == task.project_id:
                raise ValidationError(_("Choose a milestone of another project than the card's own."))

    def _usl_check_milestone_link(self, milestone_ids):
        # Native code names the target of any link to whoever reads the card.
        if milestone_ids and not self.env.su:
            self.env["project.milestone"].browse(milestone_ids).check_access("write")

    def _usl_pop_milestone_tasks(self, vals):
        if "usl_milestone_task_ids" not in vals:
            return vals, []
        vals = dict(vals)
        return vals, vals.pop("usl_milestone_task_ids") or []

    @api.model_create_multi
    def create(self, vals_list):
        popped = []
        for index, vals in enumerate(vals_list):
            vals, commands = self._usl_pop_milestone_tasks(vals)
            popped.append(commands)
            vals_list = [*vals_list[:index], vals, *vals_list[index + 1:]]
        tasks = super().create(vals_list)
        # Checked once created: a default_ context key or a user default links too.
        linked = tasks.sudo().usl_milestone_id
        self._usl_check_milestone_link(linked.ids)
        if linked:
            self.env["project.milestone"].invalidate_model(["usl_card_id"])
        for task, commands in zip(tasks, popped):
            task._usl_apply_milestone_tasks(commands)
        return tasks

    def write(self, vals):
        self._usl_check_milestone_link(vals.get("usl_milestone_id"))
        vals, commands = self._usl_pop_milestone_tasks(vals)
        if commands:
            # The list alone leaves nothing for the native write to check.
            self.check_access("write")
        result = super().write(vals) if vals else True
        if "usl_milestone_id" in vals:
            self.env["project.milestone"].invalidate_model(["usl_card_id"])
        for task in self:
            task._usl_apply_milestone_tasks(commands)
        return result

    def _usl_apply_milestone_tasks(self, commands):
        """Turn the list on the card into each task's own milestone, as the person."""
        self.ensure_one()
        if not commands:
            return
        milestone = self.usl_milestone_id
        Task = self.env["project.task"].with_context({
            key: value for key, value in self.env.context.items() if not key.startswith("default_")
        })
        current = Task.search([("milestone_id", "=", milestone.id)]) if milestone else Task
        attach, detach = Task, Task
        # Commands apply in order: a later one overrides what an earlier one asked.
        for command in commands:
            code = command[0]
            if code == Command.CREATE:
                if not milestone:
                    raise UserError(_("Link a milestone before adding its tasks."))
                attach |= Task.create({
                    **command[2], "project_id": milestone.project_id.id, "milestone_id": milestone.id,
                })
            elif code == Command.UPDATE:
                Task.browse(command[1]).write(command[2])
            elif code == Command.LINK:
                attach |= Task.browse(command[1])
                detach -= Task.browse(command[1])
            elif code in (Command.UNLINK, Command.DELETE):
                detach |= Task.browse(command[1])
                attach -= Task.browse(command[1])
            elif code == Command.CLEAR:
                detach |= current | attach
                attach = Task
            elif code == Command.SET:
                wanted = Task.browse(command[2])
                detach = (detach | current | attach) - wanted
                attach = wanted
        # A form that changes the link also reports the tasks of the former
        # milestone as removed: they keep it.
        detach.filtered(lambda task: milestone and task.milestone_id == milestone).write({"milestone_id": False})
        attach = attach.filtered(lambda task: not milestone or task.milestone_id != milestone)
        if attach:
            if not milestone or attach.project_id != milestone.project_id:
                raise UserError(_("Only tasks of the milestone's project can be attached."))
            attach.write({"milestone_id": milestone.id})
        self.invalidate_model(["usl_milestone_task_ids", "usl_milestone_closed_count"])

    def action_usl_create_milestone(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Create milestone"),
            "res_model": "usl.project.milestone.create",
            "views": [[False, "form"]],
            "target": "new",
            "context": {
                "default_task_id": self.id,
                "default_name": self.name,
                "default_deadline": self.date_deadline
                and fields.Date.to_string(fields.Date.context_today(self, self.date_deadline)),
                "dialog_size": "medium",
            },
        }

    def action_usl_unlink_milestone(self):
        self.ensure_one()
        self.usl_milestone_id = False
