import time

from odoo import fields, models

from . import live_service

# What a card shows. Any other field leaves canvases alone.
CARD_FIELDS = {"name", "stage_id", "state", "user_ids", "date_deadline", "priority", "description"}


class ProjectTask(models.Model):
    _inherit = "project.task"

    usl_canvas_count = fields.Integer(compute="_compute_usl_canvas_count")

    def _compute_usl_canvas_count(self):
        canvases = self.env["usl.knowledge.record"]._canvases("project.task", self.ids)
        for task in self:
            task.usl_canvas_count = len(canvases.get(task._origin.id, ()))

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
        canvases = self.env["usl.knowledge.record"]._canvases("project.task", self.ids)
        if not canvases:
            return
        postcommit = self.env.cr.postcommit
        events = postcommit.data.setdefault("usl_knowledge.events", {})
        if not events:
            env = self.env
            postcommit.add(lambda: live_service.announce(env, list(postcommit.data.pop("usl_knowledge.events", {}).values())))
        origin = self.env.context.get("usl_knowledge_canvas_path")
        for task in self.sudo():
            if task.id in canvases:
                event = events.setdefault(task.id, {"model": "project.task", "id": task.id, "field": None, "value": None, "at": 0})
                # Where the card stays in place: it was just dropped there, or the
                # canvas has readers who may not know the stage of this task.
                still = canvases[task.id].filtered(lambda canvas, task=task: canvas.path == origin or not canvas._known_to_readers(task, canvas.project_id))
                event.update(paths=canvases[task.id].mapped("path"), still=still.mapped("path"))
                if stage:
                    # Each change goes on its own: the service keeps the latest one.
                    event.update(field="stage_id", value=task.stage_id.id, at=time.time())


class ProjectProject(models.Model):
    _inherit = "project.project"

    usl_canvas_ids = fields.One2many("usl.knowledge.canvas", "project_id")

    def action_usl_open_canvases(self):
        self.ensure_one()
        return self.usl_canvas_ids._open_or_list(self)
