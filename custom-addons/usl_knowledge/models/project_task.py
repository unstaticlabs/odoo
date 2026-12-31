import time

from odoo import api, fields, models

from . import live_service
from .knowledge_canvas import ZONE_FIELDS

# What a card shows. Any other field leaves canvases alone.
CARD_FIELDS = {*ZONE_FIELDS, "name", "state", "user_ids", "date_deadline", "priority", "description"}
# The plan of a project also lists its tasks: a task comes, goes and changes column with these.
PLAN_FIELDS = {*CARD_FIELDS, "project_id", "parent_id", "active", "display_in_project", "tag_ids", "partner_id", "company_id", "task_properties"}
# What a task counts as its notes and canvases. All the tasks of a project are on its plan.
SHOWN_ON = [("res_model", "=", "project.task"), ("canvas_id.is_plan", "=", False)]


class ProjectTask(models.Model):
    _inherit = "project.task"

    usl_canvas_count = fields.Integer(compute="_compute_usl_canvas_count")

    def _compute_usl_canvas_count(self):
        # Those this person can open: the others would tell that they exist.
        Record = self.env["usl.knowledge.record"]
        shown = Record.has_access("read") and Record._read_group([*SHOWN_ON, ("res_id", "in", self.ids)], ["res_id"], ["__count"])
        counts = dict(shown or ())
        for task in self:
            task.usl_canvas_count = counts.get(task._origin.id, 0)

    def action_usl_open_canvases(self):
        self.ensure_one()
        links = self.env["usl.knowledge.record"].search([*SHOWN_ON, ("res_id", "=", self.id)])
        return links.canvas_id._open_or_list()

    @api.model_create_multi
    def create(self, vals_list):
        tasks = super().create(vals_list)
        tasks._usl_tell_plans()
        return tasks

    def write(self, vals):
        # Before: Odoo takes a milestone of another project out of the values.
        changed = PLAN_FIELDS.intersection(vals)
        if "project_id" in vals:
            # The plan that these tasks leave.
            self._usl_tell_plans()
        result = super().write(vals)
        if CARD_FIELDS & changed:
            self._usl_announce_to_canvases([name for name in ZONE_FIELDS if name in changed])
        if changed:
            self._usl_tell_plans()
        return result

    def unlink(self):
        if self.env["usl.knowledge.canvas"]._plans():
            # Their sub-tasks go too, also those of another project.
            (self | self._get_all_subtasks())._usl_tell_plans()
        return super().unlink()

    def _usl_tell_plans(self):
        """Tell the plan of the project of each of these tasks."""
        Canvas = self.env["usl.knowledge.canvas"]
        if Canvas._plans():
            for project, tasks in self.sudo().grouped("project_id").items():
                Canvas._tell_plan(project, tasks)

    def _usl_announce_to_canvases(self, moves):
        """Tell the canvases that show these tasks; `moves` are the changes that move a card to another zone."""
        canvases = self.env["usl.knowledge.record"]._canvases("project.task", self.ids)
        if not canvases:
            return
        events = live_service.waiting(self.env).events
        origin, dropped = self.env.context.get("usl_knowledge_dropped", (None, None))
        for task in self.sudo():
            if task.id not in canvases:
                continue
            # Where the card stays in place: a note has no zones, it was just dropped
            # there, or the canvas has readers who may not know where this task stands.
            still = canvases[task.id].filtered(
                lambda canvas, task=task: canvas.kind == "note" or (canvas.path, task.id) == (origin, dropped) or not canvas._known_to_readers(task, canvas.project_id)
            )
            event = {"model": "project.task", "id": task.id, "paths": canvases[task.id].mapped("path"), "still": still.mapped("path")}
            known = {name for number, name in events if number == task.id}
            if not moves and not known:
                events[task.id, None] = {**event, "field": None, "value": None, "at": 0}
            if moves:
                events.pop((task.id, None), None)
            for name in moves:
                # Each change goes on its own: the service keeps the latest one.
                events[task.id, name] = {**event, "field": name, "value": task[name].id, "at": time.time()}


class ProjectTaskStagePersonal(models.Model):
    _inherit = "project.task.stage.personal"

    def write(self, vals):
        result = super().write(vals)
        if "stage_id" in vals:
            # The plan can show the tasks in the stages of whoever looks at it.
            self.task_id._usl_tell_plans()
        return result


class ProjectProject(models.Model):
    _inherit = "project.project"

    usl_canvas_ids = fields.One2many("usl.knowledge.canvas", "project_id", domain=[("is_plan", "=", False)])

    def action_usl_open_canvases(self):
        self.ensure_one()
        return self.usl_canvas_ids._open_or_list(self)
