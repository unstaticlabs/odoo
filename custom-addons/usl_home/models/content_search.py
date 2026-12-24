"""Read-only live business search for Home and the native Projects search bar."""

import re
import unicodedata
from contextlib import contextmanager

from psycopg2.extensions import TRANSACTION_STATUS_INTRANS

from odoo import api, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL, html2plaintext

from odoo.addons.usl_project.models.content_search import (
    _CREDENTIAL_FIELD, company_domain, readable_content_domain, task_content_execution,
)

from .search_relevance import relevance_order
from .task_message_search import _source_excerpt

# Business destinations, not a registry scan of configuration or credentials.
SEARCH_MODELS = (
    ("tasks", "project.task", "Tasks"),
    ("projects", "project.project", "Projects"),
    ("notes", "usl.knowledge.canvas", "Notes and canvases"),
    ("documents", "usl.document", "Documents"),
    ("accounting", "account.move", "Invoices and entries"),
    ("accounting_lines", "account.move.line", "Accounting lines"),
    ("expenses", "hr.expense", "Expenses"),
    ("contacts", "res.partner", "Contacts"),
    ("sales", "sale.order", "Sales orders"),
    ("purchases", "purchase.order", "Purchase orders"),
    ("opportunities", "crm.lead", "Opportunities"),
    ("bank_transactions", "account.bank.statement.line", "Bank transactions"),
    ("products", "product.template", "Products"),
    ("transfers", "stock.picking", "Inventory transfers"),
)

_TITLE_SEARCH_MODELS = {"project.task", "project.project", "res.partner"}
_TITLE_PUNCTUATION = frozenset(" '-.’")
_TITLE_SIMILARITY_SETTING = "pg_trgm.strict_word_similarity_threshold"


def _eligible_title_query(text):
    text = unicodedata.normalize("NFC", text)
    return (len(text) <= 120 and sum(char.isalpha() for char in text) >= 5
            and all(char.isalpha() or char in _TITLE_PUNCTUATION for char in text))


@contextmanager
def _title_similarity_threshold(cr):
    cr.execute("SELECT current_setting(%s, true)", [_TITLE_SIMILARITY_SETTING])
    previous = cr.fetchone()[0]
    if previous is None:
        # Install the pg_trgm settings in this connection before remembering them.
        cr.execute("SELECT strict_word_similarity('', '')")
        cr.execute("SELECT current_setting(%s)", [_TITLE_SIMILARITY_SETTING])
        previous = cr.fetchone()[0]
    cr.execute("SELECT set_config(%s, '0.45', true)", [_TITLE_SIMILARITY_SETTING])
    try:
        yield
    finally:
        if not cr.closed and cr.connection.get_transaction_status() == TRANSACTION_STATUS_INTRANS:
            cr.execute("SELECT set_config(%s, %s, true)", [_TITLE_SIMILARITY_SETTING, previous])


def _excerpt(value, query):
    text = " ".join(html2plaintext(str(value or "")).split())
    position = text.casefold().find(query.casefold())
    start = max(0, position - 65) if position >= 0 else 0
    return ("…" if start else "") + text[start:start + 240] + ("…" if len(text) > start + 240 else "")


class HomeContentSearch(models.AbstractModel):
    _inherit = "usl.home.service"

    @api.model
    def _search_catalog(self):
        self._ensure_internal()
        # Evaluate/validate the caller's selected company context before queries.
        self.env.companies
        return {
            key: (model, self.env._(label))
            for key, model, label in SEARCH_MODELS
            if self._model_is_readable(model)
        }

    @api.model
    def _search_arguments(self, query, limit, offset):
        if not isinstance(query, str) or len(query) > 2048:
            raise ValidationError(self.env._("Enter a search of up to 2,048 characters."))
        if type(limit) is not int or not 1 <= limit <= 25 or type(offset) is not int or offset < 0:
            raise ValidationError(self.env._("The search page is not valid."))
        return query.strip()

    def _search_preview(self, record, query):
        """Read only authorized own text, not hidden related owner values."""
        values = []
        metadata = record.fields_get(attributes=["type"])
        for name, definition in metadata.items():
            field = record._fields[name]
            if definition["type"] not in {"char", "text", "html"} or field.related or not field.store:
                continue
            if name in {"display_name", "access_url", "access_warning", "usl_search_text"} or _CREDENTIAL_FIELD.search(name):
                continue
            if record.has_field_access(field, "read"):
                value = record.with_context(prefetch_fields=False)[name]
                if value:
                    values.append(str(value))
        for name, field in record._fields.items():
            if field.type != "properties" or not record.has_field_access(field, "read"):
                continue
            for item in record.with_context(prefetch_fields=False).read([name])[0][name] or []:
                label = re.sub(r"\W+", "_", str(item.get("string", "")).casefold())
                if item.get("type") in {"char", "text", "html"} and not _CREDENTIAL_FIELD.search(label):
                    values.append(str(item.get("value") or ""))
        if record._name == "project.task":
            Activity = self.env["mail.activity"]
            if Activity.has_access("read"):
                activities = Activity.search(
                    Domain("res_model", "=", "project.task") & Domain("res_id", "=", record.id)
                    & readable_content_domain(Activity, query), limit=1,
                )
                for activity in activities:
                    for name in ("summary", "note"):
                        if Activity.has_field_access(Activity._fields[name], "read"):
                            values.append(activity[name] or "")
        matching = next((value for value in values if query.casefold() in html2plaintext(value).casefold()), "")
        return _excerpt(matching, query)

    def _search_context_label(self, record):
        labels = []
        if record._name == "project.task" and record.has_field_access(record._fields["project_id"], "read"):
            project = record.project_id._filtered_access("read")
            if project and project.has_field_access(project._fields["name"], "read"):
                labels.append(project.display_name)
        if "company_id" in record._fields and record.has_field_access(record._fields["company_id"], "read"):
            company = record.company_id
            if company and company.id in self.env.companies.ids:
                labels.append(company.display_name)
        return " · ".join(labels)

    def _search_ranked_records(self, model, domain, text, limit, offset):
        """Order the native authorized match set before applying its page window.

        Only a readable own title affects rank. The content domain, source access
        and all native rules remain responsible for membership; no fragments or
        related labels are read to compute a title score.
        """
        if model._name not in _TITLE_SEARCH_MODELS or not model.has_field_access(model._fields["name"], "read"):
            return model.search(domain, limit=limit, offset=offset, order="id desc")
        with task_content_execution(model, domain):
            native = model._search(domain)
            if native.is_empty():
                return model.browse()
            native.order = relevance_order(model, native.table, text)
            native.limit = limit
            native.offset = offset
            return model.browse(row[0] for row in self.env.execute_query(native.select()))

    def _search_task_records(self, model, query, limit, offset):
        """A task's own matches first, then the tasks reached through their parent.

        Matches through a related record rank after every own title, description,
        chatter or activity match, so the related query only runs once the own
        matches run out inside the requested window.
        """
        own = Domain("usl_search_text", "ilike", query)
        records = self._search_ranked_records(model, own, query, limit + 1, offset)
        if len(records) > limit:
            return records, None
        if not offset:
            # A parent matched by its description is itself an own match, so on the
            # first page the whole own set is `records` and nothing else is scanned.
            parents = model._usl_parent_matches_among(query, records.ids) if records else []
            if not parents:
                return records, records.ids
            related_only = company_domain(model) & Domain("parent_id", "in", parents) & Domain("id", "not in", records.ids)
            return (records | self._search_ranked_records(model, related_only, query, limit + 1 - len(records), 0)), records.ids
        related = model._usl_relation_content_domain(query, ("parent_id",))
        if related.is_false():
            return records, None
        with task_content_execution(model, own):
            own_total = offset + len(records) if records else (model.search_count(own) if offset else 0)
            related_only = company_domain(model) & related & Domain("id", "not in", model._search(own))
            return records | self._search_ranked_records(
                model, related_only, query, limit + 1 - len(records), max(0, offset - own_total)), None

    def _search_project_group_rows(self, tasks, query, listed_ids=None, own_ids=None):
        """One row per project whose description alone reached tasks, never one row per task."""
        rows = []
        for project, count in tasks._usl_project_task_groups(query, listed_ids=listed_ids, own_ids=own_ids):
            can_read_name = project.has_field_access(project._fields["name"], "read")
            if count == 1:
                title = (self.env._("1 task in project %(name)s", name=project.display_name)
                    if can_read_name else self.env._("1 task in a project"))
            else:
                title = (self.env._("%(count)s tasks in project %(name)s", count=count, name=project.display_name)
                    if can_read_name else self.env._("%(count)s tasks in a project", count=count))
            rows.append({
                "model": "project.project", "id": project.id, "kind": "task_group", "count": count,
                "title": title, "context_label": "", "source": None,
                "excerpt": _source_excerpt(self.env, project.description, query),
            })
        return rows

    def _search_title_suggestions(self, model, text, limit, offset):
        native = model._search(company_domain(model))
        if native.is_empty():
            return model.browse()
        suggestion = native.make_alias(model._table, "title_suggestion")
        suggestion_id = SQL.identifier(suggestion, "record_id")
        native.add_join("JOIN", suggestion, SQL("(%s)", model._usl_title_suggestion_query(text)),
                        SQL("%s = %s", native.table.id, suggestion_id))
        native.order = SQL("%s DESC, %s DESC", SQL.identifier(suggestion, "similarity"), native.table.id)
        native.limit = limit
        native.offset = offset
        with _title_similarity_threshold(self.env.cr):
            return model.browse(row[0] for row in self.env.execute_query(native.select()))

    @api.model
    def search_records(self, query, categories=None, limit=5, offset=0, exclude_categories=None):
        catalog = self._search_catalog()
        query = self._search_arguments(query, limit, offset)
        requested = list(catalog) if categories is None else categories
        if not isinstance(requested, list) or any(not isinstance(key, str) or key not in dict((k, m) for k, m, _l in SEARCH_MODELS) for key in requested):
            raise ValidationError(self.env._("Choose a supported search category."))
        excluded = [] if exclude_categories is None else exclude_categories
        if not isinstance(excluded, list) or any(not isinstance(key, str) or key not in {item[0] for item in SEARCH_MODELS} for key in excluded):
            raise ValidationError(self.env._("Choose a supported search category."))
        requested = [key for key in requested if key not in excluded]
        groups = []
        if not query:
            return {"groups": groups}
        suggest_titles = (self.env.context.get("usl_title_suggestions") is True
                          and self.env.registry.has_trigram and _eligible_title_query(query))
        for key in dict.fromkeys(requested):
            if key not in catalog or key == "documents":
                continue
            model_name, label = catalog[key]
            model = self.env[model_name].with_context(active_test=False)
            if model_name == "project.task":
                records, own_ids = self._search_task_records(model, query, limit, offset)
                exact = None
            else:
                exact = Domain("usl_search_text", "ilike", query) if model_name in _TITLE_SEARCH_MODELS else readable_content_domain(model, query)
                records = self._search_ranked_records(model, exact, query, limit + 1, offset)
            group_rows = []
            if model_name == "project.task" and len(records) <= limit:
                # Project-only matches rank last: they join the list once every own
                # and parent match has been shown, so a full page never pays for them.
                group_rows = self._search_project_group_rows(model, query, None if offset else records.ids, own_ids)
            # An exhausted exact page does not switch into a different result set.
            use_suggestions = (not records and not group_rows and suggest_titles and model_name in _TITLE_SEARCH_MODELS
                               and model.has_field_access(model._fields["name"], "read")
                               and (not offset or not model.search(
                                   model._usl_home_task_domain(query)[1] if exact is None else exact, limit=1)))
            if use_suggestions:
                records = self._search_title_suggestions(model, query, limit + 1, offset)
                rows = [{"model": model_name, "id": record.id, "title": record.display_name, "title_suggestion": True,
                         "context_label": self._search_context_label(record)}
                        for record in records[:limit]]
            else:
                sources = records[:limit]._usl_matching_search_sources(query, ("parent_id",)) if model_name == "project.task" else {}
                rows = []
                for record in records[:limit]:
                    source = sources.get(record.id)
                    rows.append({
                        "model": model_name, "id": record.id,
                        "title": record.display_name,
                        "excerpt": source["excerpt"] if source else self._search_preview(record, query),
                        "source": source,
                        "context_label": self._search_context_label(record),
                    })
                rows += group_rows
            groups.append({"key": key, "label": label, "records": rows, "has_more": len(records) > limit, "offset": offset})
        return {"groups": groups}

    @api.model
    def search_documents(self, query, limit=5, offset=0):
        catalog = self._search_catalog()
        query = self._search_arguments(query, limit, offset)
        group = {"key": "documents", "label": self.env._("Documents"), "records": [], "has_more": False, "offset": offset}
        if "documents" not in catalog or not query:
            return {"group": group}
        if offset >= 50:
            group["continue_in_documents"] = True
            return {"group": group}
        try:
            result = self.env["usl.document"].mcp_search(query, mode="hybrid", limit=min(limit, 50 - offset), offset=offset)
        except UserError:
            group["unavailable"] = True
            return {"group": group}
        group["records"] = [{"model": "usl.document", "id": row["id"], "title": row["name"], "excerpt": row.get("excerpt", ""), "context_label": (row.get("company") or {}).get("name", "")} for row in result["results"]]
        group["has_more"] = bool(result.get("has_more")) and offset + limit < 50
        group["continue_in_documents"] = bool(result.get("truncated")) or offset + limit >= 50
        group["warnings"] = result.get("warnings", [])
        return {"group": group}

    @api.model
    def get_search_result_action(self, model_name, record_id, source_message_id=None, source_field=None,
            *, source_relation=None, source_record_id=None, source_query=None):
        catalog = self._search_catalog()
        if model_name not in {model for model, _label in catalog.values()} or type(record_id) is not int:
            raise AccessError(self.env._("This search destination is not available."))
        model = self.env[model_name].with_context(active_test=False)
        record = model.search(company_domain(model) & Domain("id", "=", record_id), limit=1)
        if not record:
            raise UserError(self.env._("This record is no longer available in your selected companies."))
        if source_relation is not None or source_record_id is not None or source_query is not None:
            if source_message_id is not None or source_field is not None:
                raise UserError(self.env._("This search source is no longer available. Refresh the search and try again."))
            return self._get_search_relation_action(record, source_relation, source_record_id, source_query)
        if source_message_id is not None or source_field is not None:
            Message = self.env["mail.message"]
            if (model_name != "project.task" or type(source_message_id) is not int
                    or source_field not in Message._usl_readable_task_message_fields()
                    or not record.has_field_access(record._fields["message_ids"], "read")):
                raise UserError(self.env._("This message source is no longer available. Refresh the search and try again."))
            message = Message.search(
                Message._usl_task_conversation_domain()
                & Domain("id", "=", source_message_id) & Domain("res_id", "=", record.id),
                limit=1,
            )
            if not message:
                raise UserError(self.env._("This message source is no longer available. Refresh the search and try again."))
        action = {
            "type": "ir.actions.act_window", "name": record.display_name,
            "res_model": model_name, "res_id": record.id,
            "views": [(False, "form")], "target": "current",
            "context": {key: value for key, value in self.env.context.items() if key in {"lang", "tz", "allowed_company_ids"}},
        }
        if source_message_id is not None:
            # Opened in the web client, so the breadcrumb and the page stay; the
            # chatter scrolls to and highlights this message from the router state.
            action["usl_highlight_message_id"] = message.id
        return action
