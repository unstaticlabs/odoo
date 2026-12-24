"""Authorized links between documents and business records."""

from odoo import (
    Command,
    _,
    api,
    fields,
    models,
)
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.tools import format_date

from .document import ARCHIVE_MODES, ATTACHMENT_ORIGINS, DOCUMENT_ROLES


class UslDocumentLink(models.Model):
    _name = "usl.document.link"
    _description = "Archived Document Business Relationship"
    _inherit = ["mail.thread"]
    _order = "create_date desc, id desc"

    document_id = fields.Many2one(
        "usl.document", required=True, index=True, ondelete="restrict", tracking=True,
    )
    res_model = fields.Char(required=True, index=True, readonly=True)
    res_id = fields.Integer(required=True, index=True, readonly=True)
    record_name = fields.Char(required=True, readonly=True)
    company_id = fields.Many2one(
        "res.company", required=True, index=True, ondelete="restrict", readonly=True,
    )
    linked_by_id = fields.Many2one(
        "res.users", required=True, readonly=True, default=lambda self: self.env.user,
    )
    linked_at = fields.Datetime(
        required=True, readonly=True, default=fields.Datetime.now,
    )
    version_id = fields.Char(
        help="Paperless version that supports this business record, when legally relevant.",
        readonly=True,
    )
    other_version_ids = fields.Many2many(
        "usl.document.version",
        string="Other files",
        readonly=True,
        copy=False,
        help="Other versions of the document that support this business record.",
    )
    archive_mode = fields.Selection(
        ARCHIVE_MODES,
        required=True,
        default="automatic",
        readonly=True,
        index=True,
    )
    policy_role = fields.Selection(
        DOCUMENT_ROLES,
        required=True,
        default="library",
        readonly=True,
        index=True,
        help="Document role resolved by the business archive policy.",
    )
    document_role = fields.Selection(
        DOCUMENT_ROLES,
        required=True,
        default="library",
        tracking=True,
        index=True,
        help=(
            "Current Odoo presentation role. Promotion or demotion changes only "
            "this relationship and never uploads another Paperless file."
        ),
    )
    attachment_origin = fields.Selection(
        ATTACHMENT_ORIGINS,
        required=True,
        default="migration",
        readonly=True,
        index=True,
    )
    policy_reason = fields.Char(
        required=True,
        default="legacy_relationship_backfill_pending",
        readonly=True,
        index=True,
    )
    active = fields.Boolean(default=True, tracking=True)

    _record_link_unique = models.Constraint(
        "UNIQUE(document_id, res_model, res_id)",
        "This archived document is already linked to that Odoo record.",
    )
    _active_record_lookup_idx = models.Index(
        "(res_model, res_id, document_id) WHERE active IS TRUE",
    )

    @api.model_create_multi
    def create(self, vals_list):
        protected = {
            "archive_mode",
            "policy_role",
            "document_role",
            "attachment_origin",
            "policy_reason",
        }
        if any(protected.intersection(values) for values in vals_list) and not (
            self.env.su
            and self.env.context.get("usl_documents_link_policy_write")
        ):
            raise AccessError(
                _("Document relationship policy can only change through Documents."),
            )
        self._reserve_documents(
            values.get("document_id")
            for values in vals_list
            if values.get("active", True)
        )
        former = [self._former_link(values) for values in vals_list]
        created = iter(
            super().create(
                [
                    values
                    for values, link in zip(vals_list, former, strict=True)
                    if not link
                ],
            ),
        )
        links = self.browse()
        for values, link in zip(vals_list, former, strict=True):
            if link:
                link.with_context(usl_documents_defer_access_sync=True).write(
                    {
                        "active": True,
                        "linked_by_id": self.env.user.id,
                        "linked_at": fields.Datetime.now(),
                        "version_id": False,
                        "other_version_ids": [Command.clear()],
                        **values,
                    },
                )
            links |= link or next(created)
        return links

    def _former_link(self, values):
        """Return the inactive link of this document and record, if there is one.

        The database keeps one link for both. A new link uses that row again. The
        versions of the former link do not come back: their files can have left
        the record.
        """
        former = self.sudo().with_context(active_test=False).search(
            [
                ("document_id", "=", values.get("document_id")),
                ("res_model", "=", values.get("res_model")),
                ("res_id", "=", values.get("res_id")),
                ("active", "=", False),
            ],
            limit=1,
        )
        return self.browse(former.id)

    @api.model
    def _reserve_documents(self, document_ids):
        """Keep the documents of new links out of Trash until this transaction ends."""
        if self.env.su and self.env.context.get("usl_documents_allow_trashed_link"):
            return
        documents = self.env["usl.document"].sudo().browse(
            sorted({document_id for document_id in document_ids if document_id}),
        )
        documents.exists().filtered(
            lambda document: document.availability_state != "trashed",
        )._reserve_for_link()

    @api.model
    def _allowed_models(self):
        return {
            "account.move",
            "account.payment",
            "hr.expense",
            "res.partner",
            "res.company",
            "project.project",
            "project.task",
            "hr.employee",
            "usl.document.intake",
        }

    @api.model
    def create_for_record(
        self,
        document,
        res_model,
        res_id,
        version_id=None,
        *,
        archive_mode="automatic",
        policy_role="library",
        attachment_origin="documents_workspace",
        policy_reason="manual_documents_link",
    ):
        document.ensure_one()
        document.check_access("write")
        allow_trashed_link = (
            self.env.su
            and self.env.context.get("usl_documents_allow_trashed_link")
            and document.availability_state == "trashed"
        )
        # A permission_error root is live in Paperless; only its last access
        # push failed. Linking it is what lets the next access recomputation
        # repair that push, so refusing here would latch the failure instead.
        if (
            document.availability_state not in ("available", "permission_error")
            and not allow_trashed_link
        ):
            raise UserError(
                _("Only an available archived document can receive a new Odoo link."),
            )
        if res_model not in self._allowed_models():
            raise ValidationError(_("This Odoo model cannot receive archived documents."))
        if version_id and not document.version_ids.filtered(
            lambda version: version.paperless_version_id == str(version_id),
        ):
            raise ValidationError(
                _("The selected file version does not belong to this document."),
            )
        record = self.env[res_model].browse(res_id).exists()
        if not record:
            raise ValidationError(_("The target Odoo record no longer exists."))
        record.check_access("read")
        company = (
            getattr(record, "company_id", False)
            or document.company_id
            or self.env.company
        )
        if res_model == "res.company":
            company = record
        if company not in self.env.user.company_ids:
            raise AccessError(_("You cannot link records from this company."))
        if document.company_id and document.company_id != company:
            raise ValidationError(
                _("The document and Odoo record must belong to the same legal company."),
            )
        existing = self.sudo().search([
            ("document_id", "=", document.id),
            ("res_model", "=", res_model),
            ("res_id", "=", res_id),
            ("active", "=", True),
        ], limit=1)
        if existing and not allow_trashed_link:
            # A new link reserves the document when it is written. This one
            # stays the same, but another person can remove it and use Trash.
            document._reserve_for_link()
        if existing:
            diagnostics = {}
            if version_id and not existing.version_id:
                diagnostics["version_id"] = str(version_id)
            if existing.policy_reason == "legacy_relationship_backfill_pending":
                diagnostics.update(
                    {
                        "archive_mode": archive_mode,
                        "policy_role": policy_role,
                        "document_role": policy_role,
                        "attachment_origin": attachment_origin,
                        "policy_reason": policy_reason,
                    },
                )
            if diagnostics:
                existing.sudo().with_context(
                    usl_documents_link_policy_write=True,
                ).write(diagnostics)
            existing._keep_strictest_policy(
                archive_mode=archive_mode,
                policy_role=policy_role,
                attachment_origin=attachment_origin,
                policy_reason=policy_reason,
            )
            if version_id:
                existing._keep_versions(
                    document.sudo().version_ids.filtered(
                        lambda version: version.paperless_version_id
                        == str(version_id),
                    ),
                )
            if not self.env.context.get("usl_documents_defer_access_sync"):
                document._recompute_linked_record_access(sync_permissions=True)
                document.reconcile_linked_classification(limit=1000)
            return existing
        if not document.company_id:
            document.sudo().with_context(usl_documents_policy_write=True).write(
                {
                    "company_id": company.id,
                    "review_state": "classified",
                },
            )
        record_name = (record.display_name or "").strip()
        if not record_name:
            record_name = (
                document.original_filename or document.name or ""
            ).strip()
        if not record_name:
            model = self.env["ir.model"]._get(res_model)
            record_name = _(
                "%(model)s #%(record_id)s",
                model=model.name or record._description,
                record_id=record.id,
            )
        link = self.sudo().with_context(
            usl_documents_link_policy_write=True,
        ).create(
            {
                "document_id": document.id,
                "res_model": res_model,
                "res_id": res_id,
                "record_name": record_name,
                "company_id": company.id,
                "linked_by_id": (
                    int(self.env.context.get("usl_documents_linked_by_id"))
                    if self.env.su
                    and self.env.context.get("usl_documents_linked_by_id")
                    else self.env.user.id
                ),
                "version_id": (
                    str(version_id)
                    if version_id
                    else document.version_ids.filtered("is_current")[
                        :1
                    ].paperless_version_id
                    or False
                ),
                "archive_mode": archive_mode,
                "policy_role": policy_role,
                "document_role": policy_role,
                "attachment_origin": attachment_origin,
                "policy_reason": policy_reason,
            },
        )
        if not self.env.context.get("usl_documents_defer_access_sync"):
            document._recompute_linked_record_access(sync_permissions=True)
            document.reconcile_linked_classification(limit=1000)
        return link

    def _keep_strictest_policy(
        self, *, archive_mode, policy_role, attachment_origin, policy_reason,
    ):
        """Let evidence and mandatory retention win over a weaker policy."""
        for link in self.sudo():
            values = {}
            if policy_role == "evidence" and link.policy_role != "evidence":
                values.update(policy_role="evidence", document_role="evidence")
            if archive_mode == "mandatory" and link.archive_mode != "mandatory":
                values["archive_mode"] = "mandatory"
            if values:
                link.with_context(usl_documents_link_policy_write=True).write(
                    {
                        **values,
                        "attachment_origin": attachment_origin,
                        "policy_reason": policy_reason,
                    },
                )

    def _keep_versions(self, versions):
        """Name these versions too: the record needs each of them."""
        for link in self.sudo():
            missing = versions.sudo().filtered(
                lambda version: version.document_id == link.document_id
                and version.paperless_version_id != link.version_id,
            ) - link.other_version_ids
            if missing:
                link.write(
                    {"other_version_ids": [Command.link(item.id) for item in missing]},
                )

    def _named_versions(self):
        """Return the versions that support this record, the main one first."""
        self.ensure_one()
        versions = self.document_id.version_ids
        main = versions.filtered(
            lambda version: version.paperless_version_id == self.version_id,
        )[:1]
        if len(versions) < 2:
            return main
        # A link of an older release names only one version, and a file can be
        # replaced later. The files on the record tell what they contain now.
        files, former = self.env["ir.attachment"]._usl_documents_files_on_record(
            self.document_id, self.res_model, self.res_id,
        )
        others = self.sudo().other_version_ids.sudo(False) & versions
        others |= versions.filtered(lambda item: item.checksum in files.values())
        return (main | others).filtered(
            lambda item: item.checksum not in former,
        ) or main

    def _forget_versions(self, checksums):
        """Stop naming versions of a file that left the record.

        A version stays when another file of the record has this content. The
        main version stays too when the record has no other file here: the
        removal of the link is a separate decision.
        """
        self.ensure_one()
        link = self.sudo()
        files, former = self.env["ir.attachment"]._usl_documents_files_on_record(
            link.document_id, link.res_model, link.res_id,
        )
        kept = set(files.values())
        gone = (checksums | former) - kept
        versions = link.document_id.version_ids
        main = versions.filtered(
            lambda version: version.paperless_version_id == link.version_id,
        )
        others = (
            link.other_version_ids
            | versions.filtered(lambda version: version.checksum in kept)
        ).filtered(lambda version: version.checksum not in gone)
        if main.checksum in gone and others:
            main = others[0]
        others -= main
        values = {}
        if main and main.paperless_version_id != link.version_id:
            values["version_id"] = main.paperless_version_id
        if others != link.other_version_ids:
            values["other_version_ids"] = [Command.set(others.ids)]
        if values:
            link.write(values)

    def action_open_record(self):
        self.ensure_one()
        return self._record_action()

    def _record_action(self, user_env=None, *, preview=False):
        self.ensure_one()
        user_env = user_env or self.env
        record = user_env[self.res_model].browse(self.res_id).exists()
        if not record:
            raise UserError(_("The linked Odoo record no longer exists."))
        record.check_access("read")
        if preview:
            return {
                "res_model": self.res_model,
                "res_id": self.res_id,
                "name": record.display_name,
                "fields": self._preview_fields(record),
            }
        return {
            "type": "ir.actions.act_window",
            "name": record.display_name,
            "res_model": self.res_model,
            "res_id": self.res_id,
            "view_mode": "form",
            "views": [(False, "form")],
        }

    @api.model
    def _preview_fields(self, record):
        # Use native translated metadata and the target user's field access.
        # Render a few identifying facts as text, never a business form widget.
        candidates = (
            "stage_id", "state", "project_id", "partner_id", "user_id",
            "department_id", "invoice_date", "date_deadline", "date",
            "city", "country_id", "company_id",
        )
        metadata = record.fields_get(candidates, ["type", "string", "selection"])
        result = []
        for name in candidates:
            field = metadata.get(name)
            if not field or field["type"] not in ("char", "selection", "many2one", "date"):
                continue
            value = record[name]
            if not value:
                continue
            if field["type"] == "many2one":
                if not value.has_access("read"):
                    continue
                value = value.display_name
            elif field["type"] == "selection":
                value = dict(field["selection"]).get(value)
            elif field["type"] == "date":
                value = format_date(record.env, value)
            if value:
                result.append({"label": field["string"], "value": value})
        return result

    def unlink(self):
        if self.env.su:
            return super().unlink()
        # Relationships can be removed; the archived original is deliberately untouched.
        for link in self:
            record = (
                self.env[link.res_model].browse(link.res_id).exists()
                if link.res_model in self.env
                else False
            )
            if record:
                record.check_access("read")
        documents = self.mapped("document_id")
        result = super().unlink()
        documents._recompute_linked_record_access(sync_permissions=True)
        return result

    def write(self, vals):
        protected = {
            "archive_mode",
            "policy_role",
            "document_role",
            "attachment_origin",
            "policy_reason",
        }
        if protected.intersection(vals) and not (
            self.env.su
            and self.env.context.get("usl_documents_link_policy_write")
        ):
            raise AccessError(
                _("Document relationship policy can only change through Documents."),
            )
        if vals.get("active"):
            self._reserve_documents(
                self.filtered(lambda link: not link.active).document_id.ids,
            )
        documents = self.mapped("document_id") if "active" in vals else self.env[
            "usl.document"
        ]
        result = super().write(vals)
        if documents and not (
            self.env.su and self.env.context.get("usl_documents_defer_access_sync")
        ):
            documents._recompute_linked_record_access(sync_permissions=True)
        return result
