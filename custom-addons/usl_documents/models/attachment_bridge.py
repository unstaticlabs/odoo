import base64
import hashlib
import json
import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .document import (
    ARCHIVE_MODES,
    ATTACHMENT_ORIGINS,
    CONFIDENTIALITY_ORDER,
    DOCUMENT_DETAIL_GROUPS,
    DOCUMENT_ROLES,
)
from .paperless_client import (
    PaperlessError,
    PaperlessUnavailable,
    PaperlessUnsupportedFile,
    unsupported_file_message,
)

_logger = logging.getLogger(__name__)

ORIGIN_CAPTURE_TOKEN = object()

ATTACHMENT_LEDGER_STATES = [
    ("unresolved", "Policy not resolved"),
    ("pending", "Archive pending"),
    ("archived_evidence", "Archived evidence"),
    ("archived_library", "Archived library"),
    ("archived_background", "Archived background"),
    ("native_only_on_request", "Native only — keep on request"),
    ("explicitly_excluded", "Explicitly excluded"),
    ("blocked_failure", "Blocked failure"),
]


class DocumentContextTag(models.Model):
    _name = "usl.document.context.tag"
    _description = "Stable Business Entity Document Tag"
    _rec_name = "tag_name"
    _order = "namespace, tag_name"

    namespace = fields.Char(required=True, index=True, readonly=True)
    res_model = fields.Char(required=True, index=True, readonly=True)
    res_id = fields.Integer(required=True, index=True, readonly=True)
    tag_name = fields.Char(required=True, readonly=True)
    company_id = fields.Many2one(
        "res.company", required=True, index=True, ondelete="restrict", readonly=True,
    )
    tag_id = fields.Many2one(
        "usl.paperless.tag", required=True, ondelete="restrict", readonly=True,
    )
    active = fields.Boolean(default=True, readonly=True)

    _entity_unique = models.Constraint(
        "UNIQUE(namespace, res_model, res_id)",
        "A business entity can have only one stable archive tag per namespace.",
    )

    @api.model
    def _ensure_for_descriptor(self, descriptor, company):
        namespace = str(descriptor.get("namespace") or "").strip()
        res_model = str(descriptor.get("model") or "").strip()
        res_id = int(descriptor.get("id") or 0)
        entity_name = str(descriptor.get("name") or "").strip()
        if not namespace or not res_model or not res_id or not entity_name:
            raise UserError(_("A contextual document tag is incomplete."))
        document_model = self.env["usl.document"]
        parent = document_model._ensure_context_tag(
            descriptor.get("parent") or namespace.title(),
        )
        mapping = self.sudo().search(
            [
                ("namespace", "=", namespace),
                ("res_model", "=", res_model),
                ("res_id", "=", res_id),
            ],
            limit=1,
        )
        prefix = {
            "project": _("Project"),
            "platform": _("Platform"),
        }.get(namespace, namespace.title())
        desired_name = f"{prefix} · {entity_name}"
        conflicting = self.sudo().search(
            [
                ("id", "!=", mapping.id),
                ("tag_name", "=ilike", desired_name),
                ("active", "=", True),
            ],
            limit=1,
        )
        if conflicting:
            desired_name = f"{desired_name} — {company.display_name}"
        if mapping:
            values = {}
            if mapping.tag_name != desired_name:
                mapping.tag_id.with_user(self.env.ref("base.user_root")).write(
                    {"name": desired_name, "parent_id": parent.id},
                )
                values["tag_name"] = desired_name
            if mapping.company_id != company:
                values["company_id"] = company.id
            if values:
                mapping.sudo().write(values)
            return mapping.tag_id
        tag = document_model._ensure_context_tag(desired_name, parent=parent)
        self.sudo().create(
            {
                "namespace": namespace,
                "res_model": res_model,
                "res_id": res_id,
                "tag_name": desired_name,
                "company_id": company.id,
                "tag_id": tag.id,
            },
        )
        return tag


class UslDocument(models.Model):
    _inherit = "usl.document"

    @api.model
    def _archive_metadata_hash(self, context):
        """Fingerprint stable classification without making record links unique."""

        def normalized_text(value):
            return str(value or "").strip().casefold()

        entity_tags = sorted(
            (
                normalized_text(descriptor.get("namespace")),
                normalized_text(descriptor.get("model")),
                int(descriptor.get("id") or 0),
            )
            for descriptor in (context.get("entity_tags") or [])
        )
        metadata = {
            "company_id": int(context.get("company_id") or 0),
            "confidentiality": normalized_text(context.get("confidentiality")),
            "accounting_evidence": bool(context.get("accounting_evidence")),
            "access_scope": normalized_text(context.get("access_scope")),
            "tags": sorted(
                normalized_text(tag) for tag in (context.get("tags") or [])
            ),
            "entity_tags": entity_tags,
            "document_type": normalized_text(context.get("document_type")),
            "correspondent_partner_id": int(
                context.get("correspondent_partner_id") or 0,
            ),
            "document_date": str(context.get("document_date") or ""),
        }
        canonical = json.dumps(
            metadata,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def _archive_fingerprint_version(self, checksum, metadata_hash):
        """Return the exact matching version, or an empty recordset for current."""
        self.ensure_one()
        matching_version = self.version_ids.filtered(
            lambda version: (
                version.checksum == checksum
                and version.metadata_hash == metadata_hash
            ),
        )[:1]
        if matching_version:
            return True, matching_version
        return (
            self.checksum == checksum and self.metadata_hash == metadata_hash,
            self.env["usl.document.version"],
        )

    @api.model
    def _find_archive_fingerprint(
        self,
        checksum,
        metadata_hash,
        *,
        company,
        availability_state,
    ):
        candidates = self.sudo().search(
            [
                ("availability_state", "=", availability_state),
                "|",
                ("company_id", "=", company.id),
                ("company_id", "=", False),
                "|",
                ("checksum", "=", checksum),
                ("version_ids.checksum", "=", checksum),
            ],
        )
        for candidate in candidates:
            matches, version = candidate._archive_fingerprint_version(
                checksum,
                metadata_hash,
            )
            if matches:
                return candidate, version
        return self.browse(), self.env["usl.document.version"]

    @api.model
    def _ensure_context_tag(self, name, *, parent=False):
        name = str(name or "").strip()
        if not name:
            return self.env["usl.paperless.tag"]
        tag_model = self.env["usl.paperless.tag"].sudo()
        tag = tag_model.search([("name", "=ilike", name), ("active", "=", True)], limit=1)
        if tag:
            if parent and tag.parent_id != parent:
                tag.with_user(self.env.ref("base.user_root")).write(
                    {"parent_id": parent.id},
                )
            return tag
        return tag_model.with_user(self.env.ref("base.user_root")).create(
            {
                "name": name,
                "parent_id": parent.id if parent else False,
                "matching_algorithm": "0",
                "is_insensitive": True,
            },
        )

    @api.model
    def _ensure_context_document_type(self, name):
        name = str(name or "").strip()
        if not name:
            return self.env["usl.paperless.document.type"]
        model = self.env["usl.paperless.document.type"].sudo()
        record = model.search([("name", "=ilike", name), ("active", "=", True)], limit=1)
        return record or model.with_user(self.env.ref("base.user_root")).create(
            {
                "name": name,
                "matching_algorithm": "0",
                "is_insensitive": True,
            },
        )

    @api.model
    def _prepare_archive_context(self, source_record, attachment=None, *, context=None):
        source_record.ensure_one()
        context = context or source_record._document_archive_context(attachment)
        company = self.env["res.company"].browse(context["company_id"]).exists()
        tags = self.env["usl.paperless.tag"]
        for name in context.get("tags") or []:
            tags |= self._ensure_context_tag(name)
        for descriptor in context.get("entity_tags") or []:
            tags |= self.env["usl.document.context.tag"]._ensure_for_descriptor(
                descriptor, company,
            )
        document_type = self._ensure_context_document_type(
            context.get("document_type"),
        )
        correspondent = self.env["usl.paperless.correspondent"]
        if context.get("correspondent_partner_id"):
            result = correspondent.with_user(
                self.env.ref("base.user_root"),
            ).create_from_partner(context["correspondent_partner_id"])
            correspondent = correspondent.browse(result["id"])
        return {
            **context,
            "tag_record_ids": tags.ids,
            "tag_paperless_ids": tags.mapped("paperless_id"),
            "document_type_record_id": document_type.id or False,
            "document_type_paperless_id": document_type.paperless_id or False,
            "correspondent_record_id": correspondent.id or False,
            "correspondent_paperless_id": correspondent.paperless_id or False,
        }

    def _apply_archive_context(
        self,
        context,
        *,
        submitted_by=None,
        access_user=None,
    ):
        for document in self:
            document._merge_original_timestamps(
                context.get("original_created_at"),
                context.get("original_modified_at"),
            )
            actor = submitted_by or self.env.user
            access_actor = access_user or actor
            access_company_id = int(
                context.get("company_id") or document.company_id.id or 0,
            )
            access_context = (
                {"allowed_company_ids": [access_company_id]}
                if access_company_id
                else {}
            )
            incoming_role = context.get("document_role") or "background"
            if not context.get("related_records") and incoming_role in {
                "evidence",
                "library",
            }:
                role_rank = {"background": 0, "library": 1, "evidence": 2}
                if role_rank[incoming_role] > role_rank[document.intake_role]:
                    document.sudo().with_context(
                        usl_documents_policy_write=True,
                        skip_permission_invalidation=True,
                    ).write({"intake_role": incoming_role})
            for target in context.get("related_records") or []:
                record = (
                    self.env[target["model"]]
                    .with_user(access_actor)
                    .with_context(**access_context)
                    .browse(int(target["id"]))
                    .exists()
                )
                if not record:
                    raise UserError(_("A related business record no longer exists."))
                record.check_access("read")
            tags = self.env["usl.paperless.tag"].browse(
                context.get("tag_record_ids") or [],
            ).exists()
            payload = {}
            conflicts = []
            combined_tags = document.tag_ids | tags
            if combined_tags != document.tag_ids:
                payload["tags"] = combined_tags.mapped("paperless_id")
            replace_document_type = bool(context.get("replace_document_type"))
            if (not document.document_type_id or replace_document_type) and context.get(
                "document_type_paperless_id",
            ):
                if (
                    not document.document_type_id
                    or document.document_type_id.id
                    != context.get("document_type_record_id")
                ):
                    payload["document_type"] = context["document_type_paperless_id"]
            elif (
                document.document_type_id
                and context.get("document_type_record_id")
                and document.document_type_id.id
                != context["document_type_record_id"]
            ):
                conflicts.append(_("document type"))
            if not document.correspondent_id and context.get(
                "correspondent_paperless_id",
            ):
                payload["correspondent"] = context["correspondent_paperless_id"]
            elif (
                document.correspondent_id
                and context.get("correspondent_record_id")
                and document.correspondent_id.id
                != context["correspondent_record_id"]
            ):
                conflicts.append(_("correspondent"))
            if not document.document_date and context.get("document_date"):
                payload["created"] = context["document_date"]
            if payload:
                refreshed = document._paperless().update_document_metadata(
                    document.paperless_id, payload,
                )
                cache_values = document._paperless_values(refreshed)
                cache_values.pop("source", None)
                document.sudo().with_context(
                    usl_documents_cache_write=True,
                ).write(cache_values)
            incoming_confidentiality = context.get("confidentiality")
            confidentiality = document.confidentiality or incoming_confidentiality
            if (
                confidentiality
                and incoming_confidentiality
                and confidentiality != incoming_confidentiality
            ):
                stricter_confidentiality = max(
                    (confidentiality, incoming_confidentiality),
                    key=CONFIDENTIALITY_ORDER.get,
                )
                # Multiple trusted records may legitimately require different
                # audiences for the same bytes. Preserve the strictest scope;
                # this is deterministic and never broadens access.
                confidentiality = stricter_confidentiality
            access_scopes = {
                document.access_scope,
                context.get("access_scope"),
            }
            if conflicts:
                conflict_template = _(
                    "This file is linked from records suggesting different "
                    "archive metadata (%s). Review its classification.",
                )
                document.sudo().with_context(
                    usl_documents_cache_write=True,
                ).write(
                    {
                        "review_state": "needs_attention",
                        "last_error": conflict_template % ", ".join(conflicts),
                    },
                )
            else:
                conflict_prefix = _(
                    "This file is linked from records suggesting different "
                    "archive metadata (%s). Review its classification.",
                ).partition("%s")[0]
                if (document.last_error or "").startswith(conflict_prefix):
                    document.sudo().with_context(
                        usl_documents_cache_write=True,
                    ).write({"last_error": False})
            policy = {
                "company_id": document.company_id.id or context.get("company_id"),
                "confidentiality": confidentiality or "internal",
                "accounting_evidence": (
                    document.accounting_evidence
                    or bool(context.get("accounting_evidence"))
                ),
                "access_scope": (
                    # The readers of a restricted document stay the same: a
                    # link must not hand it over to the readers of a record.
                    "company"
                    if document.access_scope == "company"
                    and document.confidentiality in ("hr", "private")
                    else "linked_record"
                    if "linked_record" in access_scopes
                    else (
                        context.get("access_scope")
                        or document.access_scope
                        or "company"
                    )
                ),
            }
            with document._revoke_or_undo():
                document.sudo().with_context(
                    usl_documents_policy_write=True,
                ).write(policy)
                for target in context.get("related_records") or []:
                    document.sudo().with_context(
                        usl_documents_linked_by_id=actor.id,
                        usl_documents_defer_access_sync=True,
                    ).link_to_record(
                        target["model"],
                        int(target["id"]),
                        version_id=target.get("version_id"),
                        archive_mode=context.get("archive_mode") or "automatic",
                        policy_role=(
                            target.get("document_role")
                            or context.get("document_role")
                            or "library"
                        ),
                        attachment_origin=(
                            context.get("attachment_origin") or "migration"
                        ),
                        policy_reason=(
                            context.get("policy_reason")
                            or "legacy_relationship_backfill_pending"
                        ),
                    )
                document._recompute_linked_record_access(sync_permissions=True)
        self.reconcile_linked_classification(limit=1000)
        return True

    def _register_trashed_archive_context(
        self,
        context,
        *,
        submitted_by=None,
        access_user=None,
    ):
        """Keep source Trash intent while retaining the Odoo business links."""
        for document in self:
            document._merge_original_timestamps(
                context.get("original_created_at"),
                context.get("original_modified_at"),
            )
            actor = submitted_by or self.env.user
            access_actor = access_user or actor
            access_company_id = int(
                context.get("company_id") or document.company_id.id or 0,
            )
            access_context = (
                {"allowed_company_ids": [access_company_id]}
                if access_company_id
                else {}
            )
            for target in context.get("related_records") or []:
                record = (
                    self.env[target["model"]]
                    .with_user(access_actor)
                    .with_context(**access_context)
                    .browse(int(target["id"]))
                    .exists()
                )
                if not record:
                    raise UserError(_("A related business record no longer exists."))
                record.check_access("read")
                document.sudo().with_context(
                    usl_documents_linked_by_id=actor.id,
                    usl_documents_defer_access_sync=True,
                    usl_documents_allow_trashed_link=True,
                ).link_to_record(
                    target["model"],
                    int(target["id"]),
                    version_id=target.get("version_id"),
                    archive_mode=context.get("archive_mode") or "automatic",
                    policy_role=(
                        target.get("document_role")
                        or context.get("document_role")
                        or "library"
                    ),
                    attachment_origin=(
                        context.get("attachment_origin") or "migration"
                    ),
                    policy_reason=(
                        context.get("policy_reason")
                        or "legacy_relationship_backfill_pending"
                    ),
                )
            document.sudo().with_context(
                usl_documents_cache_write=True,
            ).write(
                {
                    "review_state": "needs_attention",
                    "last_error": _(
                        "This file is still attached to an Odoo record, but its "
                        "matching archive document is in Trash. Restore it to apply "
                        "the current classification and archive access.",
                    ),
                },
            )
            document._recompute_linked_record_access(sync_permissions=False)
        return True


class UslDocumentOperation(models.Model):
    _inherit = "usl.document.operation"

    source_attachment_id = fields.Many2one(
        "ir.attachment", readonly=True, index=True, ondelete="set null",
    )
    source_attachment_checksum = fields.Char(readonly=True, index=True)
    archive_mode = fields.Selection(
        ARCHIVE_MODES,
        required=True,
        default="automatic",
        readonly=True,
        index=True,
    )
    document_role = fields.Selection(
        DOCUMENT_ROLES,
        required=True,
        default="library",
        readonly=True,
        index=True,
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
        default="legacy_operation_backfill_pending",
        readonly=True,
        index=True,
    )
    metadata_hash = fields.Char(readonly=True, index=True)
    context_json = fields.Json(readonly=True, groups=DOCUMENT_DETAIL_GROUPS)
    accounting_evidence = fields.Boolean(readonly=True)
    access_scope = fields.Selection(
        [("company", "Company policy"), ("linked_record", "Linked record access")],
        readonly=True,
        default="linked_record",
    )
    next_attempt_at = fields.Datetime(readonly=True, index=True)
    attempt_count = fields.Integer(readonly=True)
    review_reason = fields.Selection(
        [
            ("paperless_trash", "Matching archive document is in Trash"),
            ("missing_source", "Source business record was deleted"),
            ("unsupported_file", "Documents cannot read this type of file"),
        ],
        readonly=True,
        index=True,
    )

    _source_version_unique = models.Constraint(
        "UNIQUE(source_attachment_id, source_attachment_checksum)",
        "This attachment version is already queued for archival.",
    )

    def _archive_context_access_user(self):
        self.ensure_one()
        if self.env.su and self.env.context.get(
            "usl_documents_trusted_backfill_access",
        ):
            return self.env.ref("base.user_root")
        return self.user_id

    def write(self, vals):
        result = super().write(vals)
        if "state" in vals:
            self._sync_source_attachment_ledger()
        if vals.get("state") == "archived":
            for operation in self.filtered("source_attachment_id"):
                superseded = self.sudo().search(
                    [
                        ("id", "<", operation.id),
                        (
                            "source_attachment_id",
                            "=",
                            operation.source_attachment_id.id,
                        ),
                        ("state", "in", ("failed", "duplicate")),
                        ("acknowledged", "=", False),
                    ],
                )
                if superseded:
                    superseded.sudo().write(
                        {
                            "acknowledged": True,
                            "acknowledged_at": fields.Datetime.now(),
                        },
                    )
        return result

    def _sync_source_attachment_ledger(self):
        for operation in self.filtered("source_attachment_id"):
            ledger_state = {
                "pending": "pending",
                "uploading": "pending",
                "processing": "pending",
                "archived": f"archived_{operation.document_role}",
                "duplicate": "blocked_failure",
                "failed": "blocked_failure",
            }[operation.state]
            operation.source_attachment_id.sudo().with_context(
                usl_documents_attachment_policy_write=True,
            ).write({"usl_documents_ledger_state": ledger_state})
        return True

    @api.model
    def _queue_attachment(
        self,
        attachment,
        *,
        source="odoo_attachment",
        force_on_request=False,
    ):
        attachment.ensure_one()
        eligible, _reason = attachment._usl_documents_archive_eligibility(
            force_on_request=force_on_request,
        )
        if not eligible:
            return self.browse()
        record = self.env[attachment.res_model].browse(attachment.res_id).exists()
        original_created_at = fields.Datetime.to_datetime(
            self.env.context.get("usl_documents_original_created_at"),
        ) or attachment.create_date
        original_modified_at = fields.Datetime.to_datetime(
            self.env.context.get("usl_documents_original_modified_at"),
        ) or attachment.write_date or original_created_at
        context = {
            **record._document_archive_context(attachment),
            "archive_mode": attachment.usl_documents_archive_mode,
            "document_role": attachment.usl_documents_document_role,
            "attachment_origin": attachment.usl_documents_origin,
            "policy_reason": attachment.usl_documents_policy_reason,
            "original_created_at": fields.Datetime.to_string(original_created_at),
            "original_modified_at": fields.Datetime.to_string(original_modified_at),
        }
        metadata_hash = self.env["usl.document"]._archive_metadata_hash(context)
        existing = self.sudo().search(
            [
                ("source_attachment_id", "=", attachment.id),
                ("source_attachment_checksum", "=", attachment.checksum),
            ],
            limit=1,
        )
        if existing:
            provenance_values = {}
            if not existing.original_created_at:
                provenance_values["original_created_at"] = original_created_at
            if not existing.original_modified_at:
                provenance_values["original_modified_at"] = original_modified_at
            if provenance_values:
                existing.sudo().write(provenance_values)
            if existing.policy_reason == "legacy_operation_backfill_pending":
                existing.sudo().write(
                    {
                        "archive_mode": attachment.usl_documents_archive_mode,
                        "document_role": attachment.usl_documents_document_role,
                        "attachment_origin": attachment.usl_documents_origin,
                        "policy_reason": attachment.usl_documents_policy_reason,
                        "context_json": context,
                        "metadata_hash": metadata_hash,
                    },
                )
            if source != "odoo_attachment" and existing.source == "odoo_attachment":
                existing.sudo().write({"source": source})
            if existing.state == "failed" or (
                existing.with_user(existing.user_id)._archive_copy_is_gone()
            ):
                existing.sudo().write(
                    {
                        "state": "pending",
                        "next_attempt_at": False,
                        "error_message": False,
                        "review_reason": False,
                        "acknowledged": False,
                        "acknowledged_at": False,
                    },
                )
            elif existing.state == "archived":
                existing._sync_source_attachment_ledger()
            else:
                existing._sync_source_attachment_ledger()
            if existing.state == "archived" and existing.document_id:
                existing.document_id._merge_original_timestamps(
                    existing.original_created_at,
                    existing.original_modified_at,
                )
            return existing
        previous = self.sudo().search(
            [
                ("source_attachment_id", "=", attachment.id),
                ("state", "=", "archived"),
                ("document_id", "!=", False),
            ],
            order="id desc",
            limit=1,
        )
        operation = self.sudo().create(
            {
                "name": attachment.name or _("Untitled attachment"),
                "state": "pending",
                "checksum": attachment.checksum,
                "mime_type": attachment.mimetype,
                "company_id": context["company_id"],
                "confidentiality": context.get("confidentiality") or "internal",
                "accounting_evidence": bool(context.get("accounting_evidence")),
                "access_scope": context.get("access_scope") or "linked_record",
                "res_model": attachment.res_model,
                "res_id": attachment.res_id,
                "source": source,
                "source_attachment_id": attachment.id,
                "source_attachment_checksum": attachment.checksum,
                "archive_mode": attachment.usl_documents_archive_mode,
                "document_role": attachment.usl_documents_document_role,
                "attachment_origin": attachment.usl_documents_origin,
                "policy_reason": attachment.usl_documents_policy_reason,
                "metadata_hash": metadata_hash,
                "context_json": context,
                "original_created_at": original_created_at,
                "original_modified_at": original_modified_at,
                "target_document_id": previous.document_id.id or False,
                "user_id": attachment.create_uid.id or self.env.user.id,
            },
        )
        operation._sync_source_attachment_ledger()
        return operation

    def _wait_for_archive_sync(self):
        """Keep a queued attachment pending until its Paperless copy is mirrored.

        Paperless already holds the file, but the archive synchronization has
        not mirrored that copy. Nobody has to act: the queue tries again.
        """
        self.ensure_one()
        delay = min(60, 2 ** max(0, self.attempt_count))
        message = _(
            "This file is not archived yet: the archive already holds it, and "
            "Odoo has not synchronized that copy. Odoo tries again "
            "automatically after the next synchronization.",
        )
        self.sudo().write(
            {
                "state": "pending",
                "attempt_count": self.attempt_count + 1,
                "next_attempt_at": fields.Datetime.now() + timedelta(minutes=delay),
                "error_message": message,
                "review_reason": False,
            },
        )
        return {"state": "pending", "operation_id": self.id, "message": message}

    def _process_native_attachment(self):
        self.ensure_one()
        attachment = self.source_attachment_id.exists()
        if not attachment:
            self.sudo().write(
                {"state": "failed", "error_message": _("The Odoo file was removed.")},
            )
            return False
        if attachment.checksum != self.source_attachment_checksum:
            self.sudo().write(
                {
                    "state": "failed",
                    "error_message": _("The Odoo file changed before it was archived."),
                },
            )
            attachment._queue_usl_documents_archive()
            return False
        try:
            content = bytes(attachment.raw)
            content_base64 = base64.b64encode(content).decode()
            # Mail processing may detach inline files from their direct business
            # record while preserving them on the original chatter message. The
            # operation target is the immutable archival contract; attachment
            # fields only support operations created before that target existed.
            source_model = self.res_model or attachment.res_model
            source_id = self.res_id or attachment.res_id
            source_record = (
                self.env[source_model].browse(source_id).exists()
                if source_model and source_model in self.env and source_id
                else self.env["ir.model"].browse()
            )
            if not source_record:
                self.sudo().write(
                    {
                        "state": "failed",
                        "attempt_count": self.attempt_count + 1,
                        "next_attempt_at": False,
                        "review_reason": "missing_source",
                        "error_message": _(
                            "The Odoo record was removed before archival.",
                        ),
                    },
                )
                return False
            if self.target_document_id:
                raw_context = self.context_json or source_record._document_archive_context(
                    attachment,
                )
                metadata_hash = self.metadata_hash or self.env[
                    "usl.document"
                ]._archive_metadata_hash(raw_context)
                archive_context = self.env["usl.document"]._prepare_archive_context(
                    source_record,
                    attachment,
                    context=raw_context,
                )
                task_id = self.env["usl.document"]._paperless().update_version(
                    self.target_document_id.paperless_id,
                    content,
                    attachment.name,
                    attachment.mimetype,
                    version_label=attachment.name,
                )
                self.sudo().write(
                    {
                        "state": "processing",
                        "checksum": attachment.checksum,
                        "metadata_hash": metadata_hash,
                        "paperless_task_id": task_id,
                        "context_json": archive_context,
                        "attempt_count": self.attempt_count + 1,
                        "next_attempt_at": False,
                        "error_message": False,
                        "review_reason": False,
                    },
                )
                return True
            checksum = hashlib.sha256(content).hexdigest()
            raw_context = self.context_json or source_record._document_archive_context(
                attachment,
            )
            metadata_hash = self.metadata_hash or self.env[
                "usl.document"
            ]._archive_metadata_hash(raw_context)
            trashed, _matching_version = self.env[
                "usl.document"
            ]._find_archive_fingerprint(
                checksum,
                metadata_hash,
                company=self.company_id,
                availability_state="trashed",
            )
            if trashed and trashed._readable_by(
                self._archive_context_access_user(), self.company_id,
            ):
                archive_context = self.env["usl.document"]._prepare_archive_context(
                    source_record,
                    attachment,
                    context=raw_context,
                )
                if self.env["usl.document"]._upload_can_reuse(
                    trashed, self, raw_context, source_record,
                ):
                    trashed._register_trashed_archive_context(
                        archive_context,
                        submitted_by=self.user_id,
                        access_user=self._archive_context_access_user(),
                    )
                else:
                    trashed = trashed.browse()
                self.sudo().write(
                    {
                        "state": "failed",
                        "checksum": checksum,
                        "metadata_hash": metadata_hash,
                        "document_id": trashed.id,
                        "context_json": archive_context,
                        "attempt_count": self.attempt_count + 1,
                        "next_attempt_at": False,
                        "review_reason": "paperless_trash",
                        "error_message": _(
                            "The matching archive document is in Trash. Restore it "
                            "to complete archival; the native Odoo file remains "
                            "available.",
                        ),
                    },
                )
                return False
            result = self.env["usl.document"].sudo().with_context(
                usl_documents_operation_id=self.id,
            ).upload_from_odoo(
                attachment.name,
                content_base64,
                attachment.mimetype,
                res_model=source_model,
                res_id=source_id,
                company_id=self.company_id.id,
                source=self.source or "odoo_attachment",
            )
        except PaperlessUnavailable as error:
            delay = min(60, 2 ** max(0, self.attempt_count))
            self.sudo().write(
                {
                    "state": "pending",
                    "attempt_count": self.attempt_count + 1,
                    "next_attempt_at": fields.Datetime.now() + timedelta(minutes=delay),
                    "error_message": str(error),
                    "review_reason": False,
                },
            )
            return False
        except PaperlessUnsupportedFile as error:
            self._keep_unsupported_file_on_record(error.file_type)
            return False
        except PaperlessError as error:
            self.sudo().write(
                {
                    "state": "failed",
                    "attempt_count": self.attempt_count + 1,
                    "error_message": str(error),
                    "review_reason": False,
                },
            )
            return False
        except UserError as error:
            retry_at = False
            if isinstance(error.__cause__, PaperlessUnavailable):
                delay = min(60, 2 ** max(0, self.attempt_count))
                retry_at = fields.Datetime.now() + timedelta(minutes=delay)
            self.sudo().write(
                {
                    "state": "pending" if retry_at else "failed",
                    "attempt_count": self.attempt_count + 1,
                    "next_attempt_at": retry_at,
                    "review_reason": False,
                    "error_message": str(error),
                },
            )
            return False
        return result.get("state") != "pending"

    def _keep_unsupported_file_on_record(self, file_type):
        """Close this operation: the file stays on its record, nothing failed.

        The attachment follows the same policy as a file whose name already
        shows an unsupported format, so no job sends it again.
        """
        self.ensure_one()
        # The queue has no language: explain it in the one of the uploader.
        env = self.with_context(lang=self.user_id.lang or self.env.lang).env
        self.sudo().write(
            {
                "state": "failed",
                "attempt_count": self.attempt_count + 1,
                "next_attempt_at": False,
                "review_reason": "unsupported_file",
                "error_message": env._(
                    "%(reason)s The original stays attached to its record.",
                    reason=unsupported_file_message(env, file_type),
                ),
                "acknowledged": True,
                "acknowledged_at": fields.Datetime.now(),
            },
        )
        attachment = self.source_attachment_id
        if attachment.checksum != self.source_attachment_checksum:
            # The file was replaced meanwhile: its own operation decides.
            self.sudo().search(
                [
                    ("source_attachment_id", "=", attachment.id),
                    ("source_attachment_checksum", "=", attachment.checksum),
                ],
            )._sync_source_attachment_ledger()
            return
        attachment._usl_documents_capture_policy(
            exclusion_reason="unsupported_archive_format",
        )

    @api.model
    def _requeue_held_attachments(self):
        """Archive the held files whose document is gone from Paperless."""
        held = self.sudo().search(
            [
                ("state", "=", "duplicate"),
                ("acknowledged", "=", False),
                ("source_attachment_id", "!=", False),
            ],
        )
        for operation in held:
            if operation.with_user(operation.user_id)._archive_copy_is_gone():
                self._queue_attachment(
                    operation.source_attachment_id, force_on_request=True,
                )

    @api.model
    def cron_process_attachment_queue(self):
        self._cron_queue_existing_attachments()
        self._requeue_held_attachments()
        now = fields.Datetime.now()
        operations = self.sudo().search(
            [
                ("state", "=", "pending"),
                ("source_attachment_id", "!=", False),
                "|",
                ("next_attempt_at", "=", False),
                ("next_attempt_at", "<=", now),
            ],
            order="id",
            limit=20,
        )
        for operation in operations:
            try:
                with self.env["usl.document"]._access_savepoint():
                    operation._process_native_attachment()
            except Exception as error:  # noqa: BLE001 - cron must isolate bad items
                _logger.exception(
                    "Unexpected Documents attachment operation failure for %s",
                    operation.id,
                )
                operation.sudo().write(
                    {
                        "state": "failed",
                        "attempt_count": operation.attempt_count + 1,
                        "next_attempt_at": False,
                        "review_reason": False,
                        "error_message": _(
                            "Unexpected archive error (%(error_type)s). "
                            "Review the server log before retrying.",
                            error_type=type(error).__name__,
                        ),
                    },
                )
        return len(operations)

    @api.model
    def _cron_queue_existing_attachments(self):
        parameters = self.env["ir.config_parameter"].sudo()
        if parameters.get_str(
            "usl_documents.attachment_backfill_state", "pending",
        ) == "complete":
            return False
        cursor = parameters.get_int(
            "usl_documents.attachment_backfill_cursor", 0,
        )
        result = self._queue_existing_attachments(after_id=cursor, limit=200)
        parameters.set_int(
            "usl_documents.attachment_backfill_cursor", result["last_id"],
        )
        if result["complete"]:
            parameters.set_str(
                "usl_documents.attachment_backfill_state", "complete",
            )
        return result

    @api.model
    def _queue_existing_attachments(self, *, after_id=0, limit=200):
        attachments = self.env["ir.attachment"].sudo().search(
            [
                ("id", ">", int(after_id)),
                ("type", "=", "binary"),
                ("res_field", "=", False),
                ("res_model", "in", sorted(self.env["usl.document.link"]._allowed_models())),
                ("res_id", ">", 0),
            ],
            order="id",
            limit=min(max(int(limit), 1), 1000),
        )
        queued = self.browse()
        for attachment in attachments:
            queued |= attachment._queue_usl_documents_archive(
                origin=attachment.usl_documents_origin or "backfill",
                refresh=not bool(attachment.usl_documents_origin),
            )
        return {
            "scanned": len(attachments),
            "queued": len(queued),
            "last_id": attachments[-1].id if attachments else int(after_id),
            "complete": len(attachments) < min(max(int(limit), 1), 1000),
        }
