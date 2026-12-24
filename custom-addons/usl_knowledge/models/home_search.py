from odoo import models


class HomeSearch(models.AbstractModel):
    """The search of Home finds notes and canvases as the search of Knowledge does."""

    _inherit = "usl.home.service"

    def _search_ranked_records(self, model, domain, text, limit, offset):
        if model._name != "usl.knowledge.canvas":
            return super()._search_ranked_records(model, domain, text, limit, offset)
        domain = [("search_text", "ilike", text)]
        files, order = model.with_context(active_test=True)._searched(domain, None)
        return files.search(domain, order=order, limit=limit, offset=offset)

    def _search_preview(self, record, query):
        return record.excerpt or "" if record._name == "usl.knowledge.canvas" else super()._search_preview(record, query)

    def _search_context_label(self, record):
        return record.project_id.display_name if record._name == "usl.knowledge.canvas" else super()._search_context_label(record)

    def get_search_result_action(self, model_name, record_id, *args, **kwargs):
        action = super().get_search_result_action(model_name, record_id, *args, **kwargs)
        # Not in a form: a file has its own page.
        return self.env[model_name].browse(record_id).action_open() if model_name == "usl.knowledge.canvas" else action
