"""Queued Paperless operations and their retry lifecycle."""

import json
import logging
from datetime import timedelta

from odoo import (
    _,
    api,
    fields,
    models,
)
from odoo.exceptions import AccessError, LockError, UserError

from .document import CONFIDENTIALITIES, DOCUMENT_DETAIL_GROUPS
from .paperless_client import (
    PaperlessError,
    PaperlessNotFound,
    PaperlessServerError,
    PaperlessUnavailable,
    unsupported_file_type,
)

_logger = logging.getLogger(__name__)


class UslDocumentOperation(models.Model):
    _name = "usl.document.operation"
    _description = "Document Ingestion Operation"
    _order = "create_date desc, id desc"

    _active_record_status_idx = models.Index(
        "(res_model, res_id, state) WHERE acknowledged IS NOT TRUE",
    )

    name = fields.Char(required=True, readonly=True)
    state = fields.Selection(
        [
            ("pending", "Pending"),
            ("uploading", "Uploading"),
            ("processing", "Processing"),
            ("archived", "Archived"),
            ("duplicate", "Duplicate reused"),
            ("failed", "Failed"),
        ],
        required=True,
        default="pending",
        index=True,
        readonly=True,
    )
    checksum = fields.Char(required=True, index=True, readonly=True)
    mime_type = fields.Char(readonly=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True)
    confidentiality = fields.Selection(
        CONFIDENTIALITIES,
        required=True,
        default="internal",
        readonly=True,
        groups=DOCUMENT_DETAIL_GROUPS,
        help="Odoo access policy captured when the ingestion request was created.",
    )
    user_id = fields.Many2one(
        "res.users", required=True, readonly=True, default=lambda self: self.env.user,
    )
    paperless_task_id = fields.Char(index=True, readonly=True)
    processing_started_at = fields.Datetime(readonly=True, index=True)
    document_id = fields.Many2one(
        "usl.document",
        readonly=True,
        ondelete="restrict",
        groups=DOCUMENT_DETAIL_GROUPS,
    )
    target_document_id = fields.Many2one(
        "usl.document",
        string="Replacement root document",
        readonly=True,
        ondelete="restrict",
        groups=DOCUMENT_DETAIL_GROUPS,
    )
    created_document = fields.Boolean(
        readonly=True,
        help="The document of this upload did not exist before it.",
    )
    res_model = fields.Char(readonly=True)
    res_id = fields.Integer(readonly=True)
    source = fields.Selection(
        [
            ("odoo_upload", "Uploaded from Odoo"),
            ("odoo_attachment", "Archived Odoo attachment"),
            ("odoo_generated", "Odoo-generated authoritative output"),
        ],
        readonly=True,
    )
    original_created_at = fields.Datetime(readonly=True)
    original_modified_at = fields.Datetime(readonly=True)
    error_message = fields.Text(readonly=True)
    retry_count = fields.Integer(readonly=True)
    acknowledged = fields.Boolean(readonly=True)
    acknowledged_at = fields.Datetime(readonly=True)
    retry_of_id = fields.Many2one(
        "usl.document.operation", readonly=True, ondelete="set null",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(
                _("Ingestion operations can only be created by the upload workflow."),
            )
        now = fields.Datetime.now()
        for values in vals_list:
            if values.get("state") == "processing":
                values.setdefault("processing_started_at", now)
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError(
                _("Ingestion state can only be changed by the archive workflow."),
            )
        vals = dict(vals)
        if vals.get("state") == "processing":
            vals.setdefault("processing_started_at", fields.Datetime.now())
        elif "state" in vals:
            vals.setdefault("processing_started_at", False)
        return super().write(vals)

    @api.model
    def _processing_deadline(self, *, now=None):
        """Return the time before which a running upload counts as stopped."""
        timeout_minutes = max(
            5,
            self.env["ir.config_parameter"].sudo().get_int(
                "usl_documents.processing_timeout_minutes",
                360,
            ),
        )
        return (now or fields.Datetime.now()) - timedelta(minutes=timeout_minutes)

    def _processing_is_stale(self, *, now=None):
        self.ensure_one()
        started_at = self.processing_started_at or self.create_date
        return bool(started_at and started_at <= self._processing_deadline(now=now))

    def _fail_stale_processing(self):
        self.ensure_one()
        self.sudo().write(
            {
                "state": "failed",
                "error_message": _(
                    "Paperless did not return a final result before the processing "
                    "deadline. This operation was stopped instead of remaining "
                    "queued indefinitely. Check Paperless for the archived file "
                    "before retrying.",
                ),
            },
        )

    @api.model
    def _has_field_access(self, field, operation):
        """Let the upload workflow use the fields that people cannot read.

        A managed Agent keeps the field limits of its owner, in `sudo` too. The
        workflow would then refuse the files that this Agent may attach.
        """
        if self.env.su and field.groups == DOCUMENT_DETAIL_GROUPS:
            return True
        return super()._has_field_access(field, operation)

    def _document_for_reader(self):
        """Return the document of this upload, if the current person can read it."""
        self.ensure_one()
        operation = self.sudo()
        return (
            (operation.document_id or operation.target_document_id)
            .with_env(self.env)
            ._filtered_access("read")
        )

    def _confidentiality_values(self):
        """Give the level read back from the archive, or the requested one.

        The level of a document belongs to those who can read the document. When
        this upload has a document that the person cannot read, give no level:
        the requested one can be out of date, and says nothing to them.
        """
        self.ensure_one()
        operation = self.sudo()
        document = self._document_for_reader().sudo()
        if operation.state == "archived" and document:
            return document.with_context(
                lang=self.env.lang,
            )._confidentiality_values()
        if not document and (
            operation.state == "archived"
            or operation.document_id
            or operation.target_document_id
        ):
            return {"confidentiality": False, "confidentiality_label": False}
        labels = dict(
            self._fields["confidentiality"]._description_selection(self.env),
        )
        return {
            "confidentiality": operation.confidentiality,
            "confidentiality_label": labels[operation.confidentiality],
        }

    def _held_document(self):
        """Return the document that already holds this file, if readable.

        A copy that this reader can attach comes first. A copy in Trash is the
        answer only when no other copy exists.
        """
        self.ensure_one()
        Document = self.env["usl.document"]
        if self.state != "duplicate" or not self.checksum:
            return Document
        operation = self.sudo()
        content = (operation.checksum, operation.company_id)
        candidates = Document._find_same_content(
            *content,
        ) or Document._find_same_content(*content, states=("trashed",))
        readable = candidates.with_user(self.env.user)._filtered_access("read")
        attachable = readable.filtered(
            lambda document: not document._level_conflicts_with(
                operation.confidentiality,
            )
            and document.has_access("write"),
        )
        return (attachable or readable)[:1]

    def _archive_copy_is_gone(self):
        """Say if no document that this reader could use holds the file any more.

        Someone can still delete a document in Paperless itself. A copy in
        Trash that this reader can see is not gone: it can be restored. A file
        that Odoo never mirrored is not gone either.
        """
        self.ensure_one()
        operation = self.sudo()
        if operation.state != "duplicate" or not operation.checksum:
            return False
        Document = self.env["usl.document"]
        content = (operation.checksum, operation.company_id)
        if Document._find_same_content(*content):
            return False
        gone = Document._find_same_content(
            *content, states=("trashed", "missing", "permanently_deleted"),
        )
        return bool(gone) and not gone.filtered(
            lambda document: document.availability_state == "trashed",
        ).with_user(self.env.user)._filtered_access("read")

    def _link_policy(self):
        """Return the relationship policy that this upload was filed under."""
        self.ensure_one()
        operation = self.sudo()
        return {
            "archive_mode": operation.archive_mode,
            "policy_role": operation.document_role,
            "attachment_origin": operation.attachment_origin,
            "policy_reason": operation.policy_reason,
        }

    def _waiting_outcome(self):
        """Return what became of a held upload that waited for another one.

        Return nothing while the first upload runs. If it ended without a
        document, this upload failed as well: the file is in no archive. The
        same is true when the document of a held upload is gone. An attachment
        has its file in Odoo, so the queue sends that one again.
        """
        self.ensure_one()
        operation = self.sudo()
        if not operation.source_attachment_id and self._archive_copy_is_gone():
            return {
                "state": "failed",
                "error_message": _(
                    "This file was not archived, and the document that contained "
                    "it is no longer in Documents. Upload the file again.",
                ),
            }
        if self.state != "duplicate" or not (operation.context_json or {}).get(
            "waits_for_upload",
        ):
            return {}
        Document = self.env["usl.document"]
        documents = Document._find_same_content(
            operation.checksum,
            operation.company_id,
            states=("available", "permission_error", "trashed"),
        )
        if documents:
            return {"error_message": Document._held_stored_message()}
        self.env.cr.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_locks
                 WHERE locktype = 'advisory' AND granted AND objsubid = 1
                   AND pid != pg_backend_pid()
                   AND database = (
                       SELECT oid FROM pg_database WHERE datname = current_database()
                   )
                   AND ((classid::bigint << 32) | objid::bigint)
                       = hashtextextended(%s, 0)
            )
            """,
            [
                Document._upload_content_key(
                    operation.checksum, operation.company_id,
                ),
            ],
        )
        # The lock first: an upload that ends in between has committed by then.
        if self.env.cr.fetchone()[0] or Document._upload_is_running(
            operation.checksum, operation.company_id, operation,
        ):
            return {}
        return {
            "state": "failed",
            "error_message": _(
                "This file was not archived: the earlier upload of the same file "
                "did not finish. Upload the file again.",
            ),
        }

    def _follow_first_upload(self):
        """Record the outcome for the uploads that waited for another one."""
        for operation in self:
            as_uploader = operation.with_user(operation.user_id).with_context(
                lang=operation.user_id.lang or self.env.lang,
                allowed_company_ids=operation.company_id.ids,
            )
            try:
                with self.env.cr.savepoint():
                    values = as_uploader._waiting_outcome()
                    if values:
                        context = dict(operation.sudo().context_json)
                        context.pop("waits_for_upload")
                        operation.sudo().write({**values, "context_json": context})
            except Exception:  # noqa: BLE001 - isolate independent queue items
                _logger.warning(
                    "Held upload %s could not be followed", operation.id, exc_info=True,
                )

    def _held_explanation(self, document):
        """Explain a held upload to the current reader.

        ``document`` is what this reader can see. Its name is never stored: a
        document can become restricted after the upload.
        """
        self.ensure_one()
        if not document:
            return self.error_message
        operation = self.sudo()
        return document._held_message(
            record_level=operation.res_model and operation.confidentiality,
        )

    def _held_source_record(self):
        """Return the readable record this file was meant for, or False."""
        self.ensure_one()
        if (
            not self.res_id
            or self.res_model not in self.env["usl.document.link"]._allowed_models()
            or self.res_model not in self.env
        ):
            return False
        record = self.env[self.res_model].with_user(self.env.user).browse(self.res_id)
        record = record.exists()
        return record if record and record.has_access("read") else False

    def _workspace_values(self):
        self.ensure_one()
        outcome = self._waiting_outcome()
        state = outcome.get("state", self.state)
        held = state == "duplicate"
        existing = self._held_document()
        record = self._held_source_record() if held else False
        # An administrator can settle an upload with a document that the
        # uploader cannot read: do not name it.
        operation = self.sudo()
        archived = operation.document_id.with_env(self.env)._filtered_access("read")
        target = operation.target_document_id.with_env(
            self.env,
        )._filtered_access("read")
        document = existing if held else archived or target
        return {
            "id": self.id,
            "name": self.name,
            "state": state,
            "status_label": {
                "pending": _("Queued"),
                "uploading": _("Sending to Documents"),
                "processing": _("Indexing in Documents"),
                "archived": _("Archived"),
                "duplicate": _("Needs attention"),
                "failed": _("Failed"),
            }[state],
            "error": (
                self._held_explanation(existing)
                if held and existing
                else outcome.get("error_message", self.error_message)
            ),
            # The workspace asks again while another upload sends the file.
            "waiting": bool(
                held
                and not outcome
                and (operation.context_json or {}).get("waits_for_upload"),
            ),
            # A held file is in no document of its own: callers read
            # document_id as "archived there".
            "document_id": False if held else archived.id,
            "document_name": document.name or self.name,
            "existing_document_id": existing.id,
            "existing_document_name": existing.name,
            "can_attach": bool(
                record
                and existing.availability_state in ("available", "permission_error")
                and not existing._level_conflicts_with(operation.confidentiality)
                and existing.has_access("write"),
            ),
            "record_name": record.display_name if record else False,
            "res_model": self.res_model,
            "res_id": self.res_id,
            "target_document_id": target.id,
            "created_at": self.create_date,
            "retry_count": self.retry_count,
            **self._confidentiality_values(),
        }

    @api.model
    def current_workspace_operation(self):
        if not self.env.user.has_group("usl_documents.group_documents_user"):
            return False
        operation = self.search(
            [("state", "in", ("pending", "uploading", "processing"))],
            order="create_date desc, id desc",
            limit=1,
        )
        return operation._workspace_values() if operation else False

    @api.model
    def _workspace_failures_domain(self, res_model=None, res_id=None):
        domain = [
            ("state", "in", ("failed", "duplicate")),
            ("acknowledged", "=", False),
        ]
        if res_model and res_id:
            domain += [("res_model", "=", res_model), ("res_id", "=", int(res_id))]
        return domain

    @api.model
    def workspace_failures(self, res_model=None, res_id=None, exclude_ids=None):
        """List the newest uploads that need a decision, for one record if given.

        ``exclude_ids`` are the uploads that the caller already shows.
        """
        if not self.env.user.has_group("usl_documents.group_documents_user"):
            return []
        domain = self._workspace_failures_domain(res_model, res_id)
        if exclude_ids:
            domain.append(("id", "not in", [int(item) for item in exclude_ids]))
        return [
            operation._workspace_values()
            for operation in self.search(
                domain,
                order="create_date desc, id desc",
                limit=20,
            )
        ]

    def action_attach_existing(self):
        """Attach the document that already holds this file to its record."""
        self.ensure_one()
        self.check_access("read")
        if self.state != "duplicate" or self.acknowledged:
            raise UserError(_("This upload does not wait for a decision any more."))
        document = self._held_document()
        if not document:
            raise UserError(
                _(
                    "You cannot see the document that contains this file. Ask a "
                    "Documents administrator to attach it.",
                ),
            )
        record = self._held_source_record()
        if not record:
            raise UserError(
                _("The record of this upload no longer exists, or you cannot open it."),
            )
        level = self.sudo().confidentiality
        if document._level_conflicts_with(level):
            raise UserError(document._held_message(record_level=level))
        version = document.sudo()._version_with_checksum(self.checksum)
        # The link settles this upload, with the related records that it names.
        document.link_to_record(
            record._name,
            record.id,
            version_id=version.paperless_version_id or None,
            **self._link_policy(),
        )
        # A document that belongs to the record keeps its own level or takes
        # the stricter one of this upload; tell the person which one applies.
        return {
            "state": self.state,
            "document_id": document.id,
            "message": _(
                "“%(document)s” is now attached to “%(record)s”.",
                document=document.sudo().name,
                record=record.display_name,
            ),
            **document.sudo()._confidentiality_values(),
        }

    def acknowledge(self):
        acknowledged = self.filtered(
            lambda operation: operation.user_id == self.env.user
            or self.env.user.has_group("usl_documents.group_documents_manager"),
        )
        if len(acknowledged) != len(self):
            raise AccessError(_("You can only dismiss your own ingestion messages."))
        acknowledged.sudo().write(
            {
                "acknowledged": True,
                "acknowledged_at": fields.Datetime.now(),
            },
        )
        return True

    def _missing_related_record(self, archive_context):
        """Return the first deleted relationship required by this operation."""
        self.ensure_one()
        targets = list(archive_context.get("related_records") or [])
        if not targets and self.res_model and self.res_id:
            targets = [{"model": self.res_model, "id": self.res_id}]
        for target in targets:
            model_name = target.get("model")
            record_id = int(target.get("id") or 0)
            if (
                not model_name
                or model_name not in self.env
                or not record_id
                or not self.env[model_name].sudo().browse(record_id).exists()
            ):
                return model_name, record_id
        return False

    def _source_record_missing_message(self, missing):
        self.ensure_one()
        model_name, record_id = missing
        model = (
            self.env["ir.model"]._get(model_name)
            if model_name and model_name in self.env
            else False
        )
        label = model.name if model else model_name or _("business record")
        return _(
            "The source %(model)s #%(record_id)s was deleted before Documents "
            "finished linking the file. The archived file was kept for review; "
            "later uploads continue normally.",
            model=label,
            record_id=record_id,
        )

    def poll(self):
        for operation in self.filtered(
            lambda item: item.state == "processing" and item.paperless_task_id,
        ):
            try:
                task = self.env["usl.document"]._paperless().task(
                    operation.paperless_task_id,
                )
            except PaperlessError as error:
                if error.is_refusal:
                    operation.sudo().write(
                        {"state": "failed", "error_message": str(error)},
                    )
                elif operation._processing_is_stale():
                    operation._fail_stale_processing()
                else:
                    operation.sudo().write({"error_message": str(error)})
                continue
            if not task:
                if operation._processing_is_stale():
                    operation._fail_stale_processing()
                continue
            status = str(task.get("status") or "").lower()
            finish = {
                "success": operation._poll_succeeded_task,
                "successful": operation._poll_succeeded_task,
                "failure": operation._poll_failed_task,
                "failed": operation._poll_failed_task,
            }.get(status)
            if finish:
                try:
                    with self.env.cr.savepoint():
                        finish(task)
                except (PaperlessUnavailable, PaperlessServerError, LockError) as error:
                    # The answer is there: ask again, as for the task.
                    if operation._processing_is_stale():
                        operation._fail_stale_processing()
                    else:
                        message = (
                            _(
                                "Another change of this document runs now. The "
                                "upload waits, and goes on in a few minutes.",
                            )
                            if isinstance(error, LockError)
                            else str(error)
                        )
                        operation.sudo().write({"error_message": message})
            elif operation._processing_is_stale():
                operation._fail_stale_processing()
        return {
            operation.id: operation._workspace_values() for operation in self
        }

    def _poll_task_paperless_id(self, task):
        """Return the Paperless document a successful task produced, or None."""
        self.ensure_one()
        related_ids = task.get("related_document_ids") or []
        paperless_id = (
            related_ids[0]
            if related_ids
            else task.get("related_document")
            or task.get("result")
        )
        if isinstance(paperless_id, str) and paperless_id.isdigit():
            paperless_id = int(paperless_id)
        target = self.sudo().target_document_id
        if not paperless_id and target:
            paperless_id = target.paperless_id
        if not paperless_id:
            return None
        if target:
            # The supported update-version task returns the newly
            # consumed child document ID. Child versions are not exposed
            # as root resources by /api/documents/{id}/, so refresh the
            # root from the endpoint that created this task.
            paperless_id = target.paperless_id
        return paperless_id

    def _poll_succeeded_task(self, task):
        """Mirror the archived document of a successful Paperless task."""
        self.ensure_one()
        operation = self
        paperless_id = operation._poll_task_paperless_id(task)
        if not paperless_id:
            if operation._processing_is_stale():
                operation._fail_stale_processing()
            return
        archive_context = operation.sudo().context_json or {}
        missing = operation._missing_related_record(archive_context)
        client = self.env["usl.document"]._paperless()
        try:
            payload = client.get_document(paperless_id)
        except PaperlessNotFound:
            operation.sudo().write(
                {
                    "state": "failed",
                    "error_message": _(
                        "Paperless finished processing, but the archived "
                        "file is not accessible. Check its archive owner and "
                        "permissions, then retry.",
                    ),
                },
            )
            return
        document = operation._poll_cache_document(client, payload, paperless_id)
        if document is None:
            return
        operation._poll_bind_versions(document, payload)
        if missing:
            operation._poll_flag_missing_source(document, archive_context, missing)
            return
        if archive_context:
            document._apply_archive_context(
                archive_context,
                submitted_by=operation.user_id,
                access_user=operation._archive_context_access_user(),
            )
        elif operation.res_model and operation.res_id:
            record = (
                self.env[operation.res_model]
                .with_user(operation._archive_context_access_user())
                .with_context(
                    allowed_company_ids=operation.company_id.ids,
                )
                .browse(operation.res_id)
                .exists()
            )
            if not record:
                raise UserError(_("The source Odoo record no longer exists."))
            record.check_access("read")
            document.sudo().with_context(
                usl_documents_linked_by_id=operation.user_id.id,
                usl_documents_defer_access_sync=True,
            ).link_to_record(operation.res_model, operation.res_id)
            document._recompute_linked_record_access(sync_permissions=True)
        if document.permission_sync_state != "synchronized":
            document.with_user(
                self.env.ref("base.user_root"),
            ).action_sync_permissions()
        operation.sudo().write({
            "state": "archived",
            "document_id": document.id,
            "error_message": False,
        })

    def _poll_cache_document(self, client, payload, paperless_id):
        """Write the Paperless payload into the cached document of this operation.

        Return None after marking the operation as a duplicate when Paperless
        matched identical content with a different classification fingerprint.
        """
        self.ensure_one()
        operation = self
        metadata_catalog = None
        if self.env["usl.document"]._needs_metadata_catalog([payload]):
            metadata_catalog = client.metadata_catalog()
        values = self.env["usl.document"]._paperless_values(
            payload,
            source=operation.source,
            metadata_catalog=metadata_catalog,
        )
        document_cache = self.env["usl.document"].sudo()
        document = operation.sudo().target_document_id or document_cache.search(
            [("paperless_id", "=", paperless_id)], limit=1,
        )
        if document and not operation.sudo().target_document_id:
            known_metadata_hashes = set(
                document.version_ids.filtered(
                    lambda item: (
                        item.checksum == operation.checksum
                        and item.metadata_hash
                    ),
                ).mapped("metadata_hash"),
            )
            if (
                document.checksum == operation.checksum
                and document.metadata_hash
            ):
                known_metadata_hashes.add(document.metadata_hash)
            # The synchronization can see the document of this upload first, and
            # it knows no classification. An older document is another one.
            other = bool(known_metadata_hashes) or (
                document.create_date < operation.create_date
            )
            if other:
                usable = (
                    not known_metadata_hashes
                    or operation.metadata_hash in known_metadata_hashes
                ) and self.env["usl.document"]._upload_can_reuse(
                    document,
                    operation,
                    operation.sudo().context_json or {},
                    operation._source_record_reference(),
                )
            else:
                usable = operation._adopt_synchronized_document(document)
            if not usable:
                self.env["usl.document"]._upload_hold(operation, {}, document)
                return None
            if not other:
                operation.sudo().created_document = True
        if document:
            values.pop("source", None)
            # A replacement operation carries the checksum of the new
            # version. The cache follows Paperless's current version;
            # every historical checksum, including the received
            # original, remains on usl.document.version.
            if not operation.sudo().target_document_id:
                values["checksum"] = operation.checksum
            values["metadata_hash"] = operation.metadata_hash
            document.with_context(usl_documents_cache_write=True).write(values)
            return document
        original_created_at = (
            operation.original_created_at or operation.create_date
        )
        original_modified_at = (
            operation.original_modified_at or original_created_at
        )
        values.update(
            {
                "company_id": operation.company_id.id,
                "confidentiality": operation.sudo().confidentiality,
                "accounting_evidence": bool(
                    getattr(operation, "accounting_evidence", False),
                ),
                "access_scope": (
                    getattr(operation, "access_scope", False)
                    or "company"
                ),
                "intake_role": (
                    getattr(operation, "document_role", False)
                    or "background"
                ),
                "review_state": "classified",
                "submitted_by_id": operation.user_id.id,
                "submitted_at": original_created_at,
                "original_created_at": original_created_at,
                "original_modified_at": original_modified_at,
                "checksum": operation.checksum,
                "metadata_hash": operation.metadata_hash,
            },
        )
        operation.sudo().created_document = True
        return document_cache.create(values)

    def _adopt_synchronized_document(self, document):
        """Say if this upload goes on with its document, which is there already.

        The synchronization created it before this poll. Nothing is written yet.
        """
        return True

    def _source_record_reference(self):
        """Return the source record without an access check, or False."""
        self.ensure_one()
        if not self.res_id or self.res_model not in self.env:
            return False
        return self.env[self.res_model].sudo().browse(self.res_id)

    def _poll_bind_versions(self, document, payload):
        """Align original timestamps and the current version with this operation."""
        self.ensure_one()
        operation = self
        document._merge_original_timestamps(
            operation.original_created_at or operation.create_date,
            operation.original_modified_at
            or operation.original_created_at
            or operation.create_date,
        )
        document._synchronize_versions(payload.get("versions") or [])
        current_version = document.version_ids.filtered("is_current")
        if current_version:
            current_version.sudo().write(
                {
                    "submitted_by_id": operation.user_id.id,
                    "submitted_at": (
                        operation.original_created_at
                        or operation.create_date
                    ),
                    "original_created_at": (
                        operation.original_created_at
                        or operation.create_date
                    ),
                    "original_modified_at": (
                        operation.original_modified_at
                        or operation.original_created_at
                        or operation.create_date
                    ),
                    "source": operation.source,
                    "metadata_hash": operation.metadata_hash,
                },
            )

    def _poll_flag_missing_source(self, document, archive_context, missing):
        """Archive the document for review when its source record disappeared."""
        self.ensure_one()
        operation = self
        error_message = operation._source_record_missing_message(missing)
        orphan_context = {
            **archive_context,
            "related_records": [],
        }
        if orphan_context:
            document._apply_archive_context(
                orphan_context,
                submitted_by=operation.user_id,
                access_user=operation._archive_context_access_user(),
            )
        if document.permission_sync_state != "synchronized":
            document.with_user(
                self.env.ref("base.user_root"),
            ).action_sync_permissions()
        document.sudo().with_context(
            usl_documents_cache_write=True,
        ).write(
            {
                "review_state": "needs_attention",
                "last_error": error_message,
            },
        )
        operation.sudo().write(
            {
                "state": "archived",
                "document_id": document.id,
                "error_message": False,
                "review_reason": "missing_source",
            },
        )

    def _poll_failed_task(self, task):
        """Reuse an identical archive or record the failure of a Paperless task."""
        self.ensure_one()
        operation = self
        if operation.checksum and operation.metadata_hash:
            existing, matching_version = self.env[
                "usl.document"
            ]._find_archive_fingerprint(
                operation.checksum,
                operation.metadata_hash,
                company=operation.company_id,
                availability_state="available",
            )
            archive_context = operation.sudo().context_json or {}
            if existing and not self.env["usl.document"]._upload_can_reuse(
                existing,
                operation,
                archive_context,
                operation._source_record_reference(),
            ):
                self.env["usl.document"]._upload_hold(operation, {}, existing)
                return
            if existing and (archive_context or not operation.res_model):
                if matching_version:
                    archive_context = {
                        **archive_context,
                        "related_records": [
                            {
                                **target,
                                "version_id": (
                                    matching_version.paperless_version_id
                                ),
                            }
                            for target in archive_context.get(
                                "related_records",
                            )
                            or []
                        ],
                    }
                if archive_context:
                    existing._apply_archive_context(
                        archive_context,
                        submitted_by=operation.user_id,
                        access_user=(
                            operation._archive_context_access_user()
                        ),
                    )
                operation.sudo().write(
                    {
                        "state": "archived",
                        "document_id": existing.id,
                        "error_message": False,
                    },
                )
                return
        result_data = task.get("result_data")
        file_type = unsupported_file_type(
            json.dumps([result_data, task.get("result"), task.get("message")]),
        )
        if file_type and operation.source_attachment_id:
            operation._keep_unsupported_file_on_record(file_type)
            return
        message = (
            (
                result_data.get("message")
                or result_data.get("error_message")
            )
            if isinstance(result_data, dict)
            else result_data
        ) or task.get("result") or task.get("message")
        if "duplicate of" in str(message or "").lower():
            # Paperless names the other document, which the uploader may not
            # be allowed to see.
            message = self.env["usl.document"]._held_stored_message()
        operation.sudo().write({
            "state": "failed",
            "error_message": message or _("Paperless processing failed."),
        })

    @api.model
    def cron_poll_operations(self):
        if not self.env.user.has_group(
            "usl_documents.group_documents_manager",
        ):
            raise AccessError(
                _("Only Documents administrators may run the ingestion scheduler."),
            )
        self.search(
            [("state", "=", "duplicate"), ("acknowledged", "=", False)],
            order="create_date, id",
        ).filtered(
            lambda item: (item.sudo().context_json or {}).get("waits_for_upload"),
        )._follow_first_upload()
        operations = self.search(
            [("state", "=", "processing")],
            order="create_date, id",
            limit=100,
        )
        backfill = operations.filtered(
            lambda item: item.attachment_origin == "backfill",
        )
        live = operations - backfill
        result = {}
        partitions = (
            (live, {}),
            (backfill, {"usl_documents_trusted_backfill_access": True}),
        )
        for operations, context in partitions:
            for operation in operations:
                scoped = operation.with_context(**context)
                try:
                    with self.env.cr.savepoint():
                        result.update(scoped.poll())
                except UserError as error:
                    _logger.warning(
                        "Document ingestion operation %s failed safely: %s",
                        operation.id,
                        error,
                    )
                    operation.sudo().write(
                        {
                            "state": "failed",
                            "error_message": str(error),
                        },
                    )
                    result[operation.id] = operation._workspace_values()
                except Exception:  # noqa: BLE001 - isolate independent queue items
                    _logger.warning(
                        "Document ingestion operation %s failed unexpectedly",
                        operation.id,
                        exc_info=True,
                    )
                    operation.sudo().write(
                        {
                            "state": "failed",
                            "error_message": _(
                                "Documents could not finish this file safely. "
                                "Retry the operation or ask a Documents "
                                "administrator to review it.",
                            ),
                        },
                    )
                    result[operation.id] = operation._workspace_values()
        return result
