"""One-hop description evidence over existing, current native relations."""

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.exceptions import UserError, ValidationError
from odoo.tools import SQL

from odoo.addons.usl_project.models.content_index import Projection
from odoo.addons.usl_project.models.content_search import company_domain, task_content_execution

from .task_message_search import _query_text, _source_excerpt


class ProjectTask(models.Model):
    _inherit = "project.task"

    usl_search_sources = fields.Json(help=(
        "Readable chatter and immediate parent/project description evidence for the explicit search_source_query context."
    ))

    # The grouped list travels to the browser as a domain, so "listed through its
    # parent" needs a name the server can evaluate again when the list loads.
    usl_search_parent_description = fields.Char(
        string="Parent task description", store=False, readonly=True,
        search="_search_usl_search_parent_description",
        help="Use an ilike content domain. It matches tasks whose immediate parent description contains the text.",
    )

    @api.model
    def _search_usl_search_parent_description(self, operator, value):
        if operator not in {"ilike", "not ilike"}:
            raise ValidationError(self.env._("Use a text search for the parent task description."))
        text = _query_text(value, self.env)
        domain = self._usl_relation_content_domain(text, ("parent_id",)) if text else Domain.FALSE
        return company_domain(self) & (~domain if operator.startswith("not ") else domain)

    def _usl_description_relations(self, relations=None):
        for relation, model, projection in (
            ("parent_id", "project.task", Projection("usl_task_search", "task_id", ("description",))),
            ("project_id", "project.project", Projection("usl_project_search", "project_id", ("description",), translated=True)),
        ):
            target = self.env[model]
            if ((relations is None or relation in relations)
                    and self.has_field_access(self._fields[relation], "read") and target.has_access("read")
                    and target.has_field_access(target._fields["description"], "read")):
                yield relation, target, projection

    def _usl_has_rows(self, query):
        """Whether a native query returns anything, without ordering or reading it."""
        probe = query.select(query.table.id)
        return bool(self.env.execute_query(SQL("SELECT 1 FROM (%s) probe LIMIT 1", probe)))

    @api.model
    def _usl_relation_content_domain(self, query, relations=None):
        clauses = []
        for relation, target, projection in self._usl_description_relations(relations):
            source = target._search(company_domain(target) & target._usl_indexed_projection_domain(projection, query))
            if not self._usl_has_rows(source):
                continue
            clauses.append(Domain(relation, "any", source))
        return Domain.OR(clauses)

    @api.model
    def _usl_home_task_domain(self, query):
        """The tasks Home lists one by one: own text, or a matching parent description.

        The native ``usl_search_text`` searcher is deliberately not widened: a
        Tasks search bar or an MCP domain keeps matching a task's own text. Only
        Home, which explains each row, adds the parent relation. A project
        description is shown as one grouping row instead (see
        ``_usl_project_task_groups``).
        """
        own = Domain("usl_search_text", "ilike", query)
        return own, company_domain(self) & (own | self._usl_relation_content_domain(query, ("parent_id",)))

    @api.model
    def _usl_parent_matches_among(self, query, task_ids):
        """The tasks among these ids whose own description matches, for use as parents."""
        for _relation, target, projection in self._usl_description_relations(("parent_id",)):
            return target.search(company_domain(target) & Domain("id", "in", task_ids)
                & target._usl_indexed_projection_domain(projection, query)).ids
        return []

    @staticmethod
    def _usl_project_only_predicate(query):
        """No own match and not listed through the parent, as a domain that can travel.

        A parent that matches by chatter or activity does not remove its child
        here. An own match lists a child, and the title of the parent is one: the
        text search of a task includes the names of its related records. The
        description of the parent lists a child too.
        """
        return [("usl_search_text", "not ilike", query), ("usl_search_parent_description", "not ilike", query)]

    @api.model
    def _usl_project_only_domain(self, query, listed_ids=None):
        """Tasks reached only through their project's description, not listed one by one.

        On the first page every listed row is known, children reached through
        their parent included, so ``listed_ids`` alone excludes them; later pages
        exclude the full own-or-parent match set.
        """
        text = _query_text(query, self.env)
        specification = next(((target, projection) for edge, target, projection
            in self._usl_description_relations(("project_id",))), None)
        if not text or not specification:
            return Domain.FALSE
        target, projection = specification
        projects = target._search(company_domain(target) & target._usl_indexed_projection_domain(projection, text))
        if not self._usl_has_rows(projects):
            return Domain.FALSE
        if listed_ids is None:
            exclusion = Domain(self._usl_project_only_predicate(text))
        else:
            exclusion = Domain("id", "not in", listed_ids)
        return company_domain(self) & Domain("project_id", "in", projects) & exclusion

    @api.model
    def _usl_project_task_groups(self, query, limit=3, listed_ids=None):
        """One (project, task count) entry per project reached only through its description."""
        tasks = self.with_context(active_test=False)
        domain = tasks._usl_project_only_domain(query, listed_ids)
        if domain.is_false():
            return []
        with task_content_execution(tasks, Domain("usl_search_text", "ilike", query)):
            return tasks._read_group(domain, ["project_id"], ["__count"], order="__count desc, project_id", limit=limit)

    def _usl_matching_relation_sources(self, query, relations=None):
        text = _query_text(query, self.env)
        if not text or not self.has_access("read"):
            return {}
        ids = [record.id for record in self if type(record.id) is int]
        if not ids:
            return {}
        tasks = self.with_context(active_test=False).search(company_domain(self) & Domain("id", "in", ids))
        # Preserve native own-text/activity results before relation explanations.
        direct = tasks._usl_own_text_matches(text)
        tasks -= direct
        result = {}
        for relation, target, projection in self._usl_description_relations(relations):
            remaining = tasks.filtered(lambda task: task.id not in result)
            ids = remaining.mapped(relation).ids
            if not ids:
                continue
            sources = target.with_context(active_test=False).search(company_domain(target) & Domain("id", "in", ids)
                & target._usl_indexed_projection_domain(projection, text), order="id")
            can_read_name = target.has_field_access(target._fields["name"], "read")
            sources.fetch(["description", "name"] if can_read_name else ["description"])
            by_id = {}
            for source in sources:
                name = source.display_name if can_read_name else ""
                if relation == "parent_id":
                    label = self.env._("Via parent task: %(name)s", name=name) if name else self.env._("Via parent task")
                else:
                    label = self.env._("Via project: %(name)s", name=name) if name else self.env._("Via project")
                by_id[source.id] = {
                    "kind": "relation", "relation": relation, "model": target._name, "id": source.id,
                    "field": "description", "label": label,
                    "excerpt": _source_excerpt(self.env, source.description, text),
                    "url": "/odoo/%s/%s" % (target._name, source.id),
                    "open_label": self.env._("Open parent task") if relation == "parent_id" else self.env._("Open project"),
                }
            for task in remaining:
                source = by_id.get(task[relation].id)
                if source:
                    result[task.id] = dict(source)

        return result

    def _usl_matching_search_sources(self, query, relations=None):
        messages = self._usl_matching_message_sources(query)
        relations = (self - self.browse(list(messages)))._usl_matching_relation_sources(query, relations)
        return relations | messages

    @api.depends("company_id", "active", "parent_id", "parent_id.description", "parent_id.name", "parent_id.active",
        "parent_id.company_id", "project_id", "project_id.description", "project_id.name", "project_id.active",
        "project_id.company_id", "name", "description", "message_ids", "message_ids.body", "message_ids.subject",
        "message_ids.model", "message_ids.res_id", "message_ids.message_type", "message_ids.subtype_id")
    @api.depends_context("uid", "lang", "company", "allowed_company_ids", "search_source_query")
    def _compute_usl_search_sources(self):
        sources = self._usl_matching_search_sources(self.env.context.get("search_source_query"))
        for task in self:
            source = sources.get(task.id)
            task.usl_search_sources = [source] if source else []


class HomeRelationSearch(models.AbstractModel):
    _inherit = "usl.home.service"

    def _get_search_group_action(self, project, source_id, query):
        """Open the tasks that matched only through this project's description."""
        error = self.env._("This search source is no longer available. Refresh the search and try again.")
        Task = self.env["project.task"].with_context(active_test=False)
        text = _query_text(query, self.env)
        if not text or project.id != source_id:
            raise UserError(error)
        with task_content_execution(Task, Domain("usl_search_text", "ilike", text)):
            tasks = Task.search(Task._usl_project_only_domain(text) & Domain("project_id", "=", project.id), limit=1)
        if not tasks:
            raise UserError(error)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Tasks in project %(name)s", name=project.display_name)
                if project.has_field_access(project._fields["name"], "read") else self.env._("Tasks in this project"),
            "res_model": "project.task", "views": [(False, "list"), (False, "form")],
            # Evaluated by the server when the list loads: no id list travels.
            "domain": [("project_id", "=", project.id), *Task._usl_project_only_predicate(text)], "target": "current",
            # The group counts archived tasks too, so its list must show them.
            "context": {**{key: value for key, value in self.env.context.items()
                if key in {"lang", "tz", "allowed_company_ids"}}, "active_test": False},
        }

    def _get_search_relation_action(self, task, relation, source_id, query):
        error = self.env._("This search source is no longer available. Refresh the search and try again.")
        if task._name == "project.project" and relation == "project_tasks":
            return self._get_search_group_action(task, source_id, query)
        if task._name != "project.task" or relation not in ("parent_id", "project_id") or type(source_id) is not int:
            raise UserError(error)
        text = _query_text(query, self.env)
        specification = next(((target, projection) for edge, target, projection
            in task._usl_description_relations() if edge == relation), None)
        if not text or not specification or task[relation].id != source_id:
            raise UserError(error)
        target, projection = specification
        source = target.with_context(active_test=False).search(company_domain(target) & Domain("id", "=", source_id)
            & target._usl_indexed_projection_domain(projection, text), limit=1, order="id")
        if not source:
            raise UserError(error)
        return {
            "type": "ir.actions.act_window",
            "name": source.display_name if target.has_field_access(target._fields["name"], "read") else self.env._("Search source"),
            "res_model": target._name, "res_id": source.id,
            "views": [(False, "form")], "target": "current",
            "context": {key: value for key, value in self.env.context.items()
                if key in {"lang", "tz", "allowed_company_ids"}},
        }
