"""The "Canvas" view of projects and tasks: a map computed from the records searched.

Nothing is stored. Every read below runs with the rights of the reader.
"""

from lxml.builder import E

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.tools import format_date

# What a person opens to look at projects or tasks.
ACTIONS = (
    "project.open_view_project_all",
    "project.open_view_project_all_group_stage",
    "project.act_project_project_2_project_task_all",
    "project.action_view_my_task",
    "project.action_view_all_task",
)
# Odoo's Kanban moves cards between these; assignees are added to that list here.
MOVABLE_TYPES = ("boolean", "char", "integer", "many2one", "selection")
# Odoo's colour indexes, as its own tags and Kanban cards show them.
COLORS = (None, "#ee2d2d", "#dc8534", "#e8bb1d", "#5794dd", "#9f628f", "#db8865", "#41a9a2", "#304be0", "#ee2f8a", "#61c36e", "#9872e6")


class IrUiView(models.Model):
    _inherit = "ir.ui.view"

    type = fields.Selection(selection_add=[("canvas", "Canvas")])

    def _get_view_info(self):
        return {"canvas": {"icon": "fa fa-object-group"}} | super()._get_view_info()


class IrActionsActWindowView(models.Model):
    _inherit = "ir.actions.act_window.view"

    view_mode = fields.Selection(selection_add=[("canvas", "Canvas")], ondelete={"canvas": "cascade"})


class ProjectProject(models.Model):
    _inherit = "project.project"

    @api.model
    def _get_default_canvas_view(self):
        return E.canvas(js_class="usl_project_canvas")


class ProjectTask(models.Model):
    _inherit = "project.task"

    @api.model
    def _get_default_canvas_view(self):
        return E.canvas()


class KnowledgeMap(models.AbstractModel):
    _name = "usl.knowledge.map"
    _description = "Canvas View of Projects and Tasks"

    @api.model
    def _add_canvas_view(self):
        """Offer the view on the actions above. Run again at each upgrade, which rewrites them."""
        for xmlid in ACTIONS:
            action = self.env.ref(xmlid, raise_if_not_found=False)
            if action and "canvas" not in action.view_mode.split(","):
                action.view_mode += ",canvas"

    @api.model
    def _tasks_domain(self, project_ids):
        # A sub-task counts with its parent, as in the views of Odoo.
        return [("project_id", "in", project_ids), ("is_closed", "=", False), ("has_template_ancestor", "=", False), ("display_in_project", "=", True)]

    @api.model
    def _counted_tasks(self, any_active):
        """As the Kanban of projects counts: archived tasks when only archived projects are shown."""
        return self.env["project.task"].with_context(active_test=bool(any_active))

    @api.model
    def _group_field(self, group_by):
        name = group_by.split(":")[0]
        field = self.env["project.task"]._fields.get(name.split(".")[0])
        if not field:
            raise UserError(_("Tasks cannot be grouped by “%s”.", name))
        return field

    @api.model
    def _movable(self, group_by):
        """Whether a card may go from one of these columns to another.

        Only where Odoo says when a task changed: a move that comes late must not undo a newer one.
        """
        field = self._group_field(group_by)
        dated = field.name == "personal_stage_type_id" or field.name in self.env["project.task"]._track_get_fields()
        return dated and (field.type in MOVABLE_TYPES or field.name == "user_ids") and not field.readonly and not {":", "."}.intersection(group_by)

    @api.model
    def _value(self, group):
        """A group of formatted_read_group() as (value, title)."""
        if isinstance(group, (list, tuple)):
            return group[0], group[1]
        return group, group

    @api.model
    def _column(self, value, title, count=0):
        return {"key": str(value), "value": value, "title": title, "count": count}

    @api.model
    def _title(self, field, value, title):
        if field.type == "boolean":
            return _("Yes") if value else _("No")
        if value is False:
            if label := field._description_falsy_value_label(self.env):
                return label
            if field.name == "milestone_id":
                return _("No milestone")
            if field.name in ("stage_id", "personal_stage_type_id"):
                return _("No stage")
            return _("None")
        if field.type == "selection":
            return dict(field._description_selection(self.env)).get(value, value)
        return title

    @api.model
    def _declared(self, field, projects):
        """The columns shown even when empty, so that a task can be moved there."""
        if field.name == "stage_id":
            return {
                project.id: project.type_ids.sorted(lambda stage: (stage.sequence, stage.id))
                for project in projects
            }
        if field.name == "milestone_id" and self.env["project.milestone"].has_access("read"):
            found = self.env["project.milestone"].search([("project_id", "in", projects.ids)])
            by_project = found.grouped("project_id")
            return {project.id: by_project.get(project, found.browse()) for project in projects if project.allow_milestones}
        if field.name == "personal_stage_type_id":
            own = self.env["project.task.type"].search([("user_id", "=", self.env.uid)])
            return {0: own}
        return {}

    @api.model
    def scene(self, model, domain, group_by, order=None, project_id=False):
        """Return the zones of the map, their columns and their counts.

        `model` says what was searched. Projects: a zone a project, with its open
        tasks. Tasks: one zone, named when they are the tasks of one project.
        """
        Task = self.env["project.task"]
        field = self._group_field(group_by)
        by_project = model == "project.project"
        if by_project:
            projects = self.env["project.project"].search(domain, order=order or None)
            Task = self._counted_tasks(any(project.active for project in projects))
            domain = self._tasks_domain(projects.ids)
            keys = projects.ids
        else:
            # Opened by the person, archived or not.
            projects = self.env["project.project"].with_context(active_test=False).search([("id", "=", project_id or 0)])
            keys = [projects.id or 0]
        if field.name == "project_id":
            groups = Task.formatted_read_group(domain, [group_by], ["__count"])
        else:
            groups = Task.formatted_read_group(domain, ["project_id", group_by] if by_project else [group_by], ["__count"])
        if by_project:
            totals = dict((project.id, count) for project, count in Task._read_group(domain, ["project_id"], ["__count"]))
        else:
            totals = {keys[0]: Task.search_count(domain)}
        counts = {key: {} for key in keys}
        titles = {}
        for group in groups:
            value, title = self._value(group[group_by])
            zone = self._value(group["project_id"])[0] if by_project else keys[0]
            counts[zone][value] = group["__count"]
            titles[value] = self._title(field, value, title)
        declared = self._declared(field, projects)
        boards = {}
        if self.env["usl.knowledge.canvas"].has_access("read"):
            for canvas in self.env["usl.knowledge.canvas"].with_context(active_test=True).search([("kind", "=", "canvas"), ("project_id", "in", projects.ids)]):
                boards.setdefault(canvas.project_id.id, []).append({"id": canvas.id, "name": canvas.name})
        by_id = {project.id: project for project in projects}
        zones = []
        for key in keys:
            project = by_id.get(key)
            found = counts[key]
            columns = [self._column(one.id, one.display_name, found.get(one.id, 0)) for one in declared.get(key, [])]
            seen = {column["value"] for column in columns}
            columns += [
                self._column(value, titles[value], count)
                for value, count in sorted(found.items(), key=lambda item: item[0] is False)
                if value not in seen
            ]
            zones.append({
                "id": key,
                "title": project.display_name if project else False,
                "color": project and COLORS[project.color % len(COLORS)] or False,
                "count": totals.get(key, 0),
                "columns": columns,
                "boards": boards.get(key, []),
            })
        return {
            "zones": zones,
            "movable": self._movable(group_by) and Task.has_access("write"),
            "can_create": bool(
                not by_project
                and projects
                # The titles of the columns go in a file that every reader of the canvas has:
                # other records, such as a client or a parent task, may be hidden from some.
                and (group_by in ("stage_id", "milestone_id") or field.type in ("boolean", "date", "datetime", "selection"))
                and self.env["usl.knowledge.canvas"].has_access("create")
            ),
        }

    @api.model
    def cards(self, model, domain, group_by, zone_ids):
        """Return the task cards of these zones, and the column each one is in, in one call."""
        Task = self.env["project.task"]
        field = self._group_field(group_by)
        by_project = model == "project.project"
        if by_project:
            Task = self._counted_tasks(self.env["project.project"].search_count(Domain(domain) & Domain("active", "=", True), limit=1))
            domain = self._tasks_domain(zone_ids)
        groupby = [group_by] if field.name == "project_id" or not by_project else ["project_id", group_by]
        groups = Task.formatted_read_group(domain, groupby, ["id:array_agg"])
        tasks = Task.search(domain)
        rank = {task_id: index for index, task_id in enumerate(tasks.ids)}
        columns = {}
        for group in groups:
            value = self._value(group[group_by])[0]
            if by_project:
                zone = value if field.name == "project_id" else self._value(group["project_id"])[0]
            else:
                zone = zone_ids[0]
            ids = [task_id for task_id in group["id:array_agg"] if task_id in rank]
            columns[f"{zone}:{value}"] = sorted(ids, key=rank.get)
        today = fields.Date.context_today(self)
        project = self.env["project.project"].browse([] if by_project else zone_ids[0])
        # A stage column already says the stage.
        stage = field.name != "stage_id"
        cards = [
            {
                "id": task.id,
                "name": task.name,
                "label": self.env["usl.knowledge.canvas"]._label(task, task.project_id if by_project else project),
                "stage": stage and bool(task.stage_id) and {"id": task.stage_id.id, "name": task.stage_id.name},
                "closed": task.is_closed,
                "waiting": task.state == "04_waiting_normal",
                "priority": int(task.priority or 0),
                "deadline": bool(task.date_deadline) and format_date(self.env, task.date_deadline),
                "late": bool(task.date_deadline and not task.is_closed and fields.Date.to_date(task.date_deadline) < today),
                "users": [{"id": user.id, "name": user.name} for user in task.user_ids],
                "since": self.env["usl.knowledge.canvas"]._since(task, field.name),
            }
            for task in tasks
        ]
        return {"cards": cards, "columns": columns}

    @api.model
    def new_canvas(self, project_id):
        """Make an empty shared canvas of a project; the page then writes on it what it shows."""
        project = self.env["project.project"].browse(project_id)
        project.check_access("read")
        if not self.env.user.has_group("project.group_project_user"):
            raise AccessError(_("Only project users can create a canvas."))
        canvas = self.env["usl.knowledge.canvas"].create({"name": project.name, "project_id": project.id})
        return {"id": canvas.id, "name": canvas.name}
