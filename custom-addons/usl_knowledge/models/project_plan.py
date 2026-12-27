"""The plan of a project: one canvas for everybody, with all its canvases and its tasks.

Each of them stays where it is. The file of the plan says where each one lies on it, and
holds what people put between them.
"""

from psycopg2.errors import UniqueViolation

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, UserError
from odoo.fields import Domain
from odoo.tools import frozendict, ormcache

from . import live_service


class KnowledgeCanvas(models.Model):
    _inherit = "usl.knowledge.canvas"

    is_plan = fields.Boolean("Plan of its project", copy=False, readonly=True, help="The canvas where all those of the project lie side by side.")

    _plan_unique = models.UniqueIndex("(project_id) WHERE is_plan", "This project already has a plan.")

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                vals["is_plan"] = False
        canvases = super().create(vals_list)
        if any(canvases.mapped("is_plan")):
            self.env.registry.clear_cache()
        canvases._tell_their_plans()
        return canvases

    def write(self, vals):
        if "is_plan" in vals and not self.env.su:
            raise AccessError(_("Odoo chooses which canvas is the plan of a project."))
        leaving = not vals.get("project_id", True) or not vals.get("active", True)
        if leaving and (plan := self.sudo().filtered(lambda file: file.is_plan and file.project_id)[:1]):
            # Everybody writes on it, and no list shows it: whoever deletes it did not mean to.
            raise UserError(_("The plan of “%s” stays as long as the project. Remove from it what you no longer want.", plan.project_id.name))
        if vals.get("project_id") and self.sudo().filtered(lambda file: file.is_plan and not file.project_id):
            # Its project is gone, and somebody changed its file in Git since: an ordinary canvas for whoever gets it.
            vals = {**vals, "is_plan": False}
        shown = not vals.keys().isdisjoint({"name", "active", "project_id"})
        if shown:
            self._tell_their_plans()
        result = super().write(vals)
        if shown:
            self._tell_their_plans()
        return result

    @api.model
    def _create_plan(self, project):
        try:
            return self.sudo().create({"name": "Plan", "project_id": project.id, "is_plan": True})
        except UniqueViolation as error:
            # Somebody else opened it first at the same moment. Odoo starts this request again, which finds theirs.
            raise ConcurrencyError("This project just got its plan") from error

    @api.model
    @ormcache()
    def _plans(self):
        """The file of the plan of each project that has one. Kept in memory: each change of a task asks for it."""
        plans = self.sudo().search([("is_plan", "=", True), ("project_id", "!=", False)])
        return frozendict({plan.project_id.id: plan.path for plan in plans})

    @api.model
    def _tell_plan(self, project, records):
        """The open pages of the plan of this project read these records again once the change is saved."""
        if path := self._plans().get(project.id):
            live_service.waiting(self.env).plans.setdefault(path, (project.id, set()))[1].update((records._name, one) for one in records._ids)

    def _tell_their_plans(self):
        """The same for the canvases that lie on a plan."""
        for project in self.sudo().filtered(lambda file: file.kind == "canvas" and not file.is_plan).project_id:
            self._tell_plan(project, project)

    def action_open(self):
        self.ensure_one()
        if not self.is_plan:
            return super().action_open()
        action = self.project_id.action_view_tasks()
        views = [(False, "canvas"), *(view for view in action["views"] if view[1] != "canvas")]
        # On a phone, Odoo opens this one whatever comes first.
        return {**action, "views": views, "view_mode": ",".join(mode for _view, mode in views), "mobile_view_mode": "canvas"}

    def move_comments(self, target_id, cards):
        """The discussions on some cards follow them to another canvas of the project, where each card may have another id."""
        self._enter()
        target = self.browse(target_id)
        target._enter()
        if target.project_id != self.project_id:
            raise UserError(_("A discussion stays in the project where it began."))
        for card, comments in self.comment_ids.filtered(lambda comment: comment.card in cards).grouped("card").items():
            comments.write({"canvas_id": target.id, "card": cards[card]})


class KnowledgeMap(models.AbstractModel):
    _inherit = "usl.knowledge.map"

    @api.model
    def open_plan(self, project_id):
        """What the page of the plan needs first. Whoever may write makes the plan the first time they open it."""
        project = self._opened(project_id)
        Canvas = self.env["usl.knowledge.canvas"]
        files = Canvas
        if Canvas.has_access("read"):
            files = Canvas.with_context(active_test=True).search([("kind", "=", "canvas"), ("project_id", "=", project.id)])
        live, write, plan = live_service.is_set_up(), Canvas._may_change(), files.filtered("is_plan")
        if live and write and not plan:
            plan = Canvas._create_plan(project)
        return {
            "live": live,
            "canvas": live and plan.id,
            "project": project.display_name,
            "user": Canvas._person(),
            "write": write,
            **Canvas._zones(project),
            "boards": [{"id": board.id, "name": board.name, "path": board.path} for board in files if not board.is_plan],
        }

    @api.model
    def plan_tasks(self, project_id, domain, group_by, order=None):
        """The tasks of a project that the search finds, in columns, in the order of the project."""
        project, field = self._opened(project_id), self._group_field(group_by)
        Task = self.env["project.task"]
        domain = Domain(domain) & Domain("project_id", "=", project.id)
        groups = Task.formatted_read_group(domain, [group_by], ["id:array_agg"])
        tasks = Task.search(domain, order=order or None)
        rank = self._rank(tasks)
        found, titles = {}, {}
        for group in groups:
            value, title = self._value(group[group_by])
            found[value], titles[value] = self._ranked(group, rank), self._title(field, value, title)
        # Of one project, or of this person when the columns are their own.
        declared = next(iter(self._declared(field, project).values()), [])
        columns = self._columns(declared, {value: len(ids) for value, ids in found.items()}, titles)
        return {
            "columns": [{**column, "ids": found.get(column["value"], [])} for column in columns],
            "movable": self._movable(group_by) and Task.has_access("write"),
            "count": len(tasks),
            "since": field.name == "personal_stage_type_id" and {task.id: self.env["usl.knowledge.canvas"]._since(task, field.name) for task in tasks},
        }

    @api.model
    def read_cards(self, project_id, refs, shown=False):
        """As read_records(), for all the canvases of a plan in one call.

        `shown` gives the tasks that each canvas shows, all of them among `refs`.
        """
        project = self._opened(project_id)
        Canvas = self.env["usl.knowledge.canvas"]
        cards = Canvas.new({"project_id": project.id})._cards(refs)
        if shown:
            lists = {int(canvas): set(ids) for canvas, ids in shown.items()}
            for canvas in Canvas.search([("id", "in", [*lists]), ("project_id", "=", project.id)]):
                canvas._remember(cards, lists[canvas.id])
        return cards
