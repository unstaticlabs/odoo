from odoo import fields, models

from . import live_service

# What a card shows. Any other field leaves canvases alone.
CARD_FIELDS = {"name", "stage_id", "state", "user_ids", "date_deadline", "priority", "description"}


class ProjectTask(models.Model):
    _inherit = "project.task"

    usl_canvas_count = fields.Integer(compute="_compute_usl_canvas_count")

    def _compute_usl_canvas_count(self):
        paths = self.env["usl.knowledge.record"]._paths("project.task", self.ids)
        for task in self:
            task.usl_canvas_count = len(paths.get(task._origin.id, ()))

    def action_usl_open_canvases(self):
        self.ensure_one()
        links = self.env["usl.knowledge.record"].search([("res_model", "=", "project.task"), ("res_id", "=", self.id)])
        return links.canvas_id._open_or_list()

    def write(self, vals):
        result = super().write(vals)
        if not CARD_FIELDS.isdisjoint(vals):
            self._usl_announce_to_canvases(stage="stage_id" in vals)
        return result

    def _usl_announce_to_canvases(self, *, stage):
        paths = self.env["usl.knowledge.record"]._paths("project.task", self.ids)
        if not paths:
            return
        postcommit = self.env.cr.postcommit
        events = postcommit.data.setdefault("usl_knowledge.events", {})
        if not events:
            env = self.env
            postcommit.add(lambda: live_service.announce(env, list(postcommit.data.pop("usl_knowledge.events", {}).values())))
        origin = self.env.context.get("usl_knowledge_canvas_path")
        for task in self.sudo():
            if task.id in paths:
                event = events.setdefault(task.id, {"model": "project.task", "id": task.id, "field": None, "value": None})
                # The canvas where the card was dropped already shows it in place.
                event.update(paths=paths[task.id], origin=origin)
                if stage:
                    event.update(field="stage_id", value=task.stage_id.id)


class ProjectProject(models.Model):
    _inherit = "project.project"

    usl_canvas_ids = fields.One2many("usl.knowledge.canvas", "project_id")

    def action_usl_open_canvases(self):
        self.ensure_one()
        return self.usl_canvas_ids._open_or_list(self)
