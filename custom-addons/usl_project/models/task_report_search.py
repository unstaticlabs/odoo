from odoo import api, models

from .content_search import task_content_execution


class ReportProjectTaskUser(models.Model):
    """Tasks Analysis searches the content of its tasks under the same scope as the task list."""

    _inherit = "report.project.task.user"

    @api.model
    @api.private
    @api.readonly
    def search_fetch(self, domain, field_names=None, offset=0, limit=None, order=None):
        with task_content_execution(self, domain):
            return super().search_fetch(domain, field_names, offset=offset, limit=limit, order=order)

    @api.model
    @api.readonly
    def search_count(self, domain, limit=None):
        with task_content_execution(self, domain):
            return super().search_count(domain, limit=limit)

    @api.model
    def _read_group(self, domain, groupby=(), aggregates=(), having=(), offset=0, limit=None, order=None):
        with task_content_execution(self, domain):
            return super()._read_group(domain, groupby, aggregates, having, offset, limit, order)

    @api.model
    def _read_grouping_sets(self, domain, grouping_sets, aggregates=(), order=None):
        with task_content_execution(self, domain):
            return super()._read_grouping_sets(domain, grouping_sets, aggregates, order)
