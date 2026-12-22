import re
from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import plaintext2html

from . import live_service

PEOPLE_COLORS = ("#c2410c", "#0f766e", "#6d28d9", "#be185d", "#1d4ed8", "#4d7c0f", "#a16207", "#0e7490")


class KnowledgeCanvas(models.Model):
    _name = "usl.knowledge.canvas"
    _description = "Shared Canvas"
    _order = "sequence, name, id"

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    project_id = fields.Many2one(
        "project.project", required=True, index=True, ondelete="restrict",
        help="Whoever can open the project can open its canvases.",
    )
    path = fields.Char(
        string="File", required=True, copy=False, readonly=True,
        help="Path of the Obsidian file in the shared Git repository.",
    )
    record_ids = fields.One2many("usl.knowledge.record", "canvas_id")

    _path_unique = models.Constraint("UNIQUE(path)", "Another canvas already uses this file.")

    @api.model
    def _file_name(self, name):
        # Characters Obsidian or Android refuse in a file name, or that break links.
        return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', " ", name or "")).strip(" .") or "Canvas"

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get("path"):
                project = self.env["project.project"].browse(vals.get("project_id"))
                vals["path"] = f"{self._file_name(project.name)}/{self._file_name(vals.get('name'))}.canvas"
        return super().create(vals_list)

    @api.constrains("path")
    def _check_path(self):
        for canvas in self:
            parts = canvas.path.split("/")
            if not canvas.path.endswith(".canvas") or any(not part or part.startswith(".") for part in parts):
                raise ValidationError(_("“%s” is not a usable canvas file path.", canvas.path))

    def action_open(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id("usl_knowledge.action_canvas")
        return {**action, "name": self.name, "display_name": self.name, "context": {"active_id": self.id}}

    def _open_or_list(self, project=None):
        if len(self) == 1:
            return self.action_open()
        action = self.env["ir.actions.actions"]._for_xml_id("usl_knowledge.action_canvases")
        action["domain"] = [("project_id", "=", project.id)] if project else [("id", "in", self.ids)]
        action["context"] = {"default_project_id": project.id} if project else {}
        return action

    # -- called by the editor -------------------------------------------------

    def open_session(self):
        """Check access and return what the editor needs to join the canvas."""
        self.ensure_one()
        self.check_access("read")
        self.project_id.check_access("read")
        write = self.env.user.has_group("project.group_project_user")
        return live_service.session(self.path, self.env.user, write=write)

    def open_info(self):
        self.ensure_one()
        self.check_access("read")
        user = self.env.user
        return {
            "name": self.name,
            "project": self.project_id.display_name,
            "user": {"name": user.name, "color": PEOPLE_COLORS[user.id % len(PEOPLE_COLORS)]},
            "stages": self.project_id.type_ids.sorted("sequence").read(["name", "fold"], load=False),
        }

    @api.model
    def _task_cards(self, tasks):
        today = fields.Date.context_today(self)
        return [
            {
                "model": "project.task",
                "id": task.id,
                "name": task.name,
                "url": f"{self.env['ir.config_parameter'].sudo().get_str('web.base.url')}/odoo/project.task/{task.id}",
                "stage": {"id": task.stage_id.id, "name": task.stage_id.name} if task.stage_id else False,
                "closed": task.is_closed,
                "waiting": task.state == "04_waiting_normal",
                "priority": int(task.priority or 0),
                "deadline": fields.Date.to_string(task.date_deadline) if task.date_deadline else False,
                "late": bool(task.date_deadline and not task.is_closed and fields.Date.to_date(task.date_deadline) < today),
                "users": [{"id": user.id, "name": user.name} for user in task.user_ids],
            }
            for task in tasks
        ]

    def read_records(self, refs, complete=False):
        """Return every card of the canvas in one call, with the reader's rights.

        A record the reader cannot open is only reported as hidden.
        """
        self.ensure_one()
        self.check_access("read")
        ids = {ref["id"] for ref in refs if ref["model"] == "project.task"}
        tasks = self.env["project.task"].with_context(active_test=False).search([("id", "in", list(ids))])
        if complete:
            self._remember(tasks, ids)
        found = {card["id"]: card for card in self._task_cards(tasks)}
        return [
            found.get(ref["id"]) if ref["model"] == "project.task" and ref["id"] in found
            else {"model": ref["model"], "id": ref["id"], "hidden": True}
            for ref in refs
        ]

    def _remember(self, tasks, ids):
        """Keep the list of records shown here, to know which canvas to update.

        Only records the reader can open are added: otherwise a card pointing at
        a hidden task would reveal its stage by moving between zones.
        """
        known = {link.res_id: link for link in self.sudo().record_ids if link.res_model == "project.task"}
        gone = self.env["usl.knowledge.record"].sudo().union(*(link for res_id, link in known.items() if res_id not in ids))
        gone.unlink()
        self.env["usl.knowledge.record"].sudo().create(
            [{"canvas_id": self.id, "res_model": "project.task", "res_id": task.id} for task in tasks if task.id not in known]
        )

    def search_records(self, query=""):
        self.ensure_one()
        domain = [("project_id", "=", self.project_id.id)]
        if query:
            domain.append(("name", "ilike", query))
        else:
            domain.append(("is_closed", "=", False))
        return self._task_cards(self.env["project.task"].search(domain, limit=30, order="priority desc, write_date desc"))

    def _check_stage(self, stage_id):
        if stage_id not in self.project_id.type_ids.ids:
            raise UserError(_("This zone is linked to a stage that no longer exists in the project."))

    def create_record(self, title, notes="", stage=False):
        self.ensure_one()
        self.check_access("read")
        if not title:
            raise UserError(_("Write a title first."))
        vals = {"name": title[:200], "project_id": self.project_id.id}
        if stage:
            self._check_stage(stage)
            vals["stage_id"] = stage
        lines = (notes or "").split("\n")[1:]
        if any(line.strip() for line in lines):
            vals["description"] = plaintext2html("\n".join(lines).strip())
        return self._task_cards(self.env["project.task"].create(vals))[0]

    def set_field(self, model, res_id, field, value):
        """Apply a card dropped in a zone, with the rights of whoever moved it."""
        self.ensure_one()
        self.check_access("read")
        if (model, field) != ("project.task", "stage_id"):
            raise UserError(_("This zone cannot change anything in Odoo."))
        task = self.env["project.task"].browse(res_id).exists()
        if not task or not task.has_access("read"):
            raise UserError(_("This task is not available to you."))
        if task.project_id != self.project_id:
            raise UserError(_("“%(task)s” belongs to another project, so this zone cannot change its stage.", task=task.name))
        self._check_stage(value)
        task.with_context(usl_knowledge_canvas_path=self.path).write({"stage_id": value})
        return self._task_cards(task)[0]


class KnowledgeRecord(models.Model):
    _name = "usl.knowledge.record"
    _description = "Record Shown on a Canvas"

    canvas_id = fields.Many2one("usl.knowledge.canvas", required=True, index=True, ondelete="cascade")
    res_model = fields.Char(required=True)
    res_id = fields.Integer(required=True)

    _record_unique = models.Constraint("UNIQUE(res_model, res_id, canvas_id)", "A record is listed once per canvas.")

    @api.model
    def _paths(self, model, ids):
        """Map each record to the files that show it, in one query."""
        paths = defaultdict(list)
        links = self.sudo().search_fetch([("res_model", "=", model), ("res_id", "in", ids)], ["canvas_id", "res_id"])
        for link in links:
            paths[link.res_id].append(link.canvas_id.path)
        return paths
