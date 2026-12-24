"""Upload, versioning, linking, trash and permanent deletion workflows."""

import base64
import hashlib
from contextlib import nullcontext
from datetime import timedelta

from odoo import (
    Command,
    SUPERUSER_ID,
    _,
    api,
    fields,
    models,
)
from odoo.exceptions import AccessError, UserError, ValidationError

from .document import CONFIDENTIALITIES, CONFIDENTIALITY_ORDER
from .paperless_client import PaperlessError, PaperlessNotFound


class UslDocument(models.Model):
    _inherit = "usl.document"

    def update_archive_metadata(self, values, *, add_tags=False):
        """Write Paperless-authoritative metadata, then refresh the local cache."""
        self.ensure_one()
        self.check_access("write")
        if not isinstance(add_tags, bool):
            raise ValidationError(_("Invalid additive tag option."))
        allowed = {
            "name",
            "document_date",
            "correspondent_id",
            "document_type_id",
            "tag_ids",
        }
        if set(values or {}) - allowed:
            raise ValidationError(_("Unsupported document metadata field."))
        payload = {}
        if "name" in values:
            title = (values.get("name") or "").strip()
            if not title:
                raise ValidationError(_("A document title is required."))
            if title != self.name:
                payload["title"] = title
        if "document_date" in values:
            requested_date = fields.Date.to_date(values.get("document_date"))
            if requested_date != self.document_date:
                payload["created"] = (
                    fields.Date.to_string(requested_date) if requested_date else None
                )
        for local_field, remote_field, model_name in (
            ("correspondent_id", "correspondent", "usl.paperless.correspondent"),
            ("document_type_id", "document_type", "usl.paperless.document.type"),
        ):
            if local_field not in values:
                continue
            record = self.env[model_name].browse(
                int(values[local_field]) if values[local_field] else 0,
            ).exists()
            if values[local_field] and not record:
                raise ValidationError(_("Choose an available Paperless metadata item."))
            record.check_access("read")
            if record and not record.active:
                raise ValidationError(_("Choose an active Paperless metadata item."))
            if record != self[local_field]:
                payload[remote_field] = record.paperless_id if record else None
        if "tag_ids" in values:
            requested = {int(tag_id) for tag_id in values.get("tag_ids") or []}
            tags = self.env["usl.paperless.tag"].search(
                [("id", "in", list(requested)), ("active", "=", True)],
            )
            if set(tags.ids) != requested:
                raise ValidationError(_("One or more selected tags are unavailable."))
            if add_tags:
                # Include every current remote tag, even one not yet cached in
                # Odoo. Additive editing must never erase an unrelated tag.
                remote = self._paperless().get_document(self.paperless_id)
                if remote.get("id") != self.paperless_id:
                    raise ValidationError(_("The archive returned a different document."))
                remote_ids = {
                    int(tag.get("id") if isinstance(tag, dict) else tag)
                    for tag in remote.get("tags") or []
                }
                requested_ids = set(tags.mapped("paperless_id"))
                if not requested_ids.issubset(remote_ids):
                    payload["tags"] = sorted(remote_ids | requested_ids)
            elif set(tags.ids) != set(self.tag_ids.ids):
                payload["tags"] = tags.mapped("paperless_id")
        if payload:
            self._paperless().update_document_metadata(self.paperless_id, payload)
            refreshed = self._paperless().get_document(self.paperless_id)
            if refreshed.get("id") != self.paperless_id:
                raise ValidationError(_("The archive returned a different document."))
            cache_values = self._paperless_values(refreshed)
            cache_values.pop("source", None)
            self.sudo().with_context(
                usl_documents_cache_write=True,
            ).write(cache_values)
            self._synchronize_versions(refreshed.get("versions") or [])
        return self.document_detail(self.id)

    def set_company(self, company_id):
        """Apply Odoo-owned company policy and immediately refresh permissions."""
        self.ensure_one()
        self.check_access("write")
        self._require_manager()
        if self.availability_state != "available":
            raise UserError(
                _("The company cannot be changed while the document is unavailable."),
            )

        company = self.env["res.company"]
        if company_id:
            company = company.browse(int(company_id)).exists()
            if not company:
                raise ValidationError(_("That company is no longer available."))
            if company not in self.env.companies:
                raise AccessError(
                    _(
                        "Select the target company in Odoo's company switcher "
                        "before assigning this document.",
                    ),
                )
        elif self.review_state != "needs_attention":
            raise ValidationError(
                _("Only a document that needs review may be left without a company."),
            )

        if self.company_id == company:
            return self.document_detail(self.id)

        active_links = self.sudo().link_ids.filtered("active")
        if active_links and (
            not company
            or any(link.company_id != company for link in active_links)
        ):
            raise ValidationError(
                _(
                    "Remove links to records from another company before changing "
                    "this document's company.",
                ),
            )

        with self._revoke_or_undo():
            self.write({"company_id": company.id})
            self.action_sync_permissions()
        return self.document_detail(self.id)

    @api.model
    def upload_from_odoo(
        self,
        filename,
        content_base64,
        content_type,
        *,
        res_model=None,
        res_id=None,
        company_id=None,
        confidentiality=None,
        source="odoo_upload",
        document_date=None,
        document_type_id=None,
        tag_ids=None,
        original_created_at=None,
        original_modified_at=None,
    ):
        """Archive one file, or hold it when Documents already contains it.

        ``confidentiality`` is the level the caller asks for. Without it, the
        source record decides, or the file is internal. The result gives the
        level that applies.
        """
        content = self._upload_decode_content(filename, content_base64, confidentiality)
        source_record = self._upload_source_record(res_model, res_id)
        operation = self._upload_pending_operation()
        company = self._upload_company(source_record, res_model, company_id)
        archive_context, original_created_at, original_modified_at = (
            self._upload_archive_context(
                source_record,
                operation,
                company,
                confidentiality,
                document_date=document_date,
                document_type_id=document_type_id,
                tag_ids=tag_ids,
                original_created_at=original_created_at,
                original_modified_at=original_modified_at,
            )
        )
        confidentiality = archive_context["confidentiality"]
        checksum = hashlib.sha256(content).hexdigest()
        metadata_hash = (
            operation.metadata_hash
            if operation and operation.metadata_hash
            else self._archive_metadata_hash(archive_context)
        )
        retry_operation = self._upload_retry_operation(checksum, metadata_hash)
        existing, matching_version = self._find_archive_fingerprint(
            checksum,
            metadata_hash,
            company=company,
            availability_state="available",
        )
        if existing and self._upload_can_reuse(
            existing, operation, archive_context, source_record,
        ):
            retry_operation.acknowledge()
            if source_record and self._paperless().configured:
                archive_context = self._prepare_archive_context(
                    source_record,
                    operation.source_attachment_id if operation else None,
                    context=archive_context,
                )
            return self._upload_reuse_document(
                existing,
                matching_version,
                operation,
                archive_context,
                checksum,
                metadata_hash,
            )
        trashed, _trashed_version = self._find_archive_fingerprint(
            checksum,
            metadata_hash,
            company=company,
            availability_state="trashed",
        )
        if (
            trashed
            and not existing
            and (
                (self.env.su and not operation)
                or trashed._readable_by(
                    operation.user_id if operation else self.env.user, company,
                )
            )
        ):
            raise UserError(
                _(
                    "Identical content and classification are already in Trash. "
                    "Restore that document before linking or uploading it again.",
                ),
            )
        operation_values = self._upload_operation_values(
            filename,
            content_type,
            company,
            confidentiality,
            res_model,
            res_id,
            source,
            archive_context,
            checksum,
            metadata_hash,
            retry_operation,
            original_created_at,
            original_modified_at,
        )
        same_content = self._upload_same_content(
            checksum, company, source_record, operation, archive_context,
        )
        if same_content["reuse"]:
            retry_operation.acknowledge()
            if source_record and self._paperless().configured:
                archive_context = self._prepare_archive_context(
                    source_record,
                    operation.source_attachment_id if operation else None,
                    context=archive_context,
                )
            return self._upload_reuse_document(
                same_content["reuse"],
                same_content["reuse"]._version_with_checksum(checksum),
                operation,
                archive_context,
                checksum,
                metadata_hash,
            )
        if same_content["documents"]:
            return self._upload_hold(
                operation, operation_values, same_content["documents"],
            )
        if same_content["in_progress"]:
            if operation:
                return operation._wait_for_archive_sync()
            operation_values["context_json"] = {
                **archive_context, "waits_for_upload": True,
            }
            return self._upload_hold(
                operation,
                operation_values,
                message=_(
                    "This file was not archived again: an earlier upload of the "
                    "same file is still in progress. Look here again in a few "
                    "minutes.",
                ),
            )
        if source_record:
            archive_context = self._prepare_archive_context(
                source_record,
                operation.source_attachment_id if operation else None,
                context=archive_context,
            )
            operation_values["context_json"] = archive_context
        mirrored, mirrored_version, same_remote_content, unknown_remote_matches = (
            self._upload_remote_matches(checksum, metadata_hash, company)
        )
        if mirrored and not self._upload_can_reuse(
            mirrored, operation, archive_context, source_record,
        ):
            same_remote_content |= mirrored
        elif mirrored:
            retry_operation.acknowledge()
            return self._upload_reuse_document(
                mirrored,
                mirrored_version,
                operation,
                archive_context,
                checksum,
                metadata_hash,
            )
        if same_remote_content:
            return self._upload_hold(operation, operation_values, same_remote_content)
        if unknown_remote_matches:
            if operation:
                return operation._wait_for_archive_sync()
            return self._upload_hold(
                operation,
                operation_values,
                # Elevated callers see every mirrored document, so for them
                # the copy is only missing until the next synchronization.
                message=_(
                    "This file is not archived yet: the archive already holds "
                    "it, and Odoo has not synchronized that copy. Try again in "
                    "a few minutes, after the next synchronization.",
                )
                if self.env.su
                else False,
            )
        operation = self._upload_store_operation(operation, operation_values)
        try:
            task_id = self._paperless().upload_multipart(
                content,
                filename,
                content_type,
                title=filename,
                created=archive_context.get("document_date"),
                correspondent_id=archive_context.get("correspondent_paperless_id"),
                document_type_id=archive_context.get("document_type_paperless_id"),
                tag_ids=archive_context.get("tag_paperless_ids"),
            )
            operation.sudo().write(
                {
                    "state": "processing",
                    "paperless_task_id": task_id,
                    # A queued attachment may have waited for the archive sync.
                    "error_message": False,
                },
            )
            retry_operation.acknowledge()
        except PaperlessError as error:
            operation.sudo().write({"state": "failed", "error_message": str(error)})
            raise
        return {
            "state": "processing",
            "operation_id": operation.id,
            "task_id": task_id,
            "message": _(
                "“%(document)s” was accepted and is being processed.",
            )
            % {"document": filename},
            **operation._confidentiality_values(),
        }

    @api.model
    def _upload_content_key(self, checksum, company):
        """Name the lock that one upload of a file holds until it commits."""
        return f"usl_documents:content:{company.id}:{checksum}"

    @api.model
    def _upload_in_progress(self, checksum, company, operation):
        """Say if another upload sends this file, and reserve it if not.

        Another transaction can send the file and not be visible here. The
        lock covers it until it commits, and its operation covers it then.
        """
        self.env.cr.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
            [self._upload_content_key(checksum, company)],
        )
        if not self.env.cr.fetchone()[0]:
            return True
        return self._upload_is_running(checksum, company, operation)

    @api.model
    def _upload_is_running(self, checksum, company, operation):
        """Say if another upload of this file runs, or ended a moment ago.

        This transaction keeps its first snapshot, so a new one reads what the
        others committed since then.
        """
        operations = self.env["usl.document.operation"].sudo()
        # An upload that stopped while it sent the file never ends by itself.
        abandoned = operations._processing_deadline()
        same_file = [
            ("checksum", "=", checksum),
            ("company_id", "=", company.id),
            ("id", "!=", operation.id),
        ]
        if operations.search_count(
            [
                *same_file,
                "|",
                ("state", "=", "processing"),
                "&",
                ("state", "=", "uploading"),
                ("write_date", ">", abandoned),
            ],
            limit=1,
        ):
            return True
        with self.env.registry.cursor() as new_cr:
            new_cr.execute(
                """
                SELECT id FROM usl_document_operation
                 WHERE checksum = %s AND company_id = %s AND id != %s
                   AND (state IN ('processing', 'archived')
                        OR (state = 'uploading' AND write_date > %s))
                """,
                [checksum, company.id, operation.id or 0, abandoned],
            )
            committed = {row[0] for row in new_cr.fetchall()}
        known = operations.search([*same_file, ("state", "=", "archived")])
        return bool(committed - set(known.ids))

    @api.model
    def _upload_can_reuse(self, document, operation, archive_context, source_record):
        """Say if this upload can use this document without a decision.

        The uploader must read the document already, and nothing may change for
        its readers: a restricted document gets no link to a record with
        another level, and only a person who can edit it makes it stricter.
        ``document`` comes from an elevated search; the caller is ``self.env``.
        """
        if self.env.su and not operation:
            # A service can limit this to the documents that it may use.
            allowed = self.env.context.get("usl_documents_reuse_only")
            return allowed is None or document.id in allowed
        person = (
            operation._archive_context_access_user() if operation else self.env.user
        )
        document = document.sudo()
        as_person = document.with_user(person).with_context(
            allowed_company_ids=[
                int(archive_context.get("company_id") or 0) or person.company_id.id,
            ],
        )
        # Odoo itself copied the file from a record that has this document, so
        # nobody asks for anything new and nobody has to read it to continue.
        copied = (
            operation
            and source_record
            and document._is_linked_to_origin_of(source_record)
        )
        if not copied and not as_person.has_access("read"):
            return False
        level = archive_context.get("confidentiality") or "internal"
        if (
            source_record
            and not document._is_linked_to(source_record)
            and document._level_conflicts_with(level)
        ):
            return False
        stricter = CONFIDENTIALITY_ORDER[level] > CONFIDENTIALITY_ORDER.get(
            document.confidentiality, 0,
        ) or (
            archive_context.get("accounting_evidence")
            and not document.accounting_evidence
        )
        return not stricter or as_person.has_access("write")

    def _is_linked_to_origin_of(self, record):
        """Say if a record from which Odoo copies files has this document."""
        return any(
            self._is_linked_to(origin)
            for origin in (
                record.sudo()._document_evidence_origins()
                if hasattr(record, "_document_evidence_origins")
                else ()
            )
        )

    def _is_linked_to(self, record):
        self.ensure_one()
        return bool(
            self.sudo().link_ids.filtered(
                lambda link: link.active
                and link.res_model == record._name
                and link.res_id == record.id,
            ),
        )

    def _level_conflicts_with(self, level):
        """Say if a record of this level is wrong for a restricted document."""
        self.ensure_one()
        own_level = self.sudo().confidentiality
        return own_level in ("hr", "private") and level != own_level

    @api.model
    def _upload_same_content(
        self, checksum, company, source_record, operation, archive_context,
    ):
        """Look for this file in Documents, whatever its classification.

        ``reuse`` is a document that the source record has already, and that
        needs no decision. ``documents`` are all the documents with this file,
        and ``in_progress`` says that the file is on its way.
        """
        documents = self._find_same_content(checksum, company)
        reuse = documents.filtered(
            lambda document: source_record
            and (
                document._is_linked_to(source_record)
                or document._is_linked_to_origin_of(source_record)
            )
            and self._upload_can_reuse(
                document, operation, archive_context, source_record,
            ),
        )[:1]
        if not documents:
            person = operation.user_id if operation else self.env.user
            trashed = self._find_same_content(
                checksum, company, states=("trashed",),
            )._readable_by(person, company)
            if trashed and operation:
                # The file is safe on its record: hold it until a restore.
                return {"reuse": reuse, "documents": trashed, "in_progress": False}
            if trashed:
                raise UserError(
                    _(
                        "This file is already in Documents, in Trash. Restore that "
                        "document instead of uploading the file again.",
                    ),
                )
        return {
            "reuse": reuse,
            "documents": documents,
            "in_progress": not documents
            and self._upload_in_progress(checksum, company, operation),
        }

    @api.model
    def _find_same_content(
        self, checksum, company, *, states=("available", "permission_error"),
    ):
        """Return the documents of this company that hold this exact file.

        The search is elevated: the caller decides what a person may see. A
        document without a company counts, as in the exact match.
        """
        return self.sudo().search(
            [
                ("availability_state", "in", states),
                ("company_id", "in", (company.id, False)),
                "|",
                ("checksum", "=", checksum),
                ("version_ids.checksum", "=", checksum),
            ],
            order="id",
        )

    def _readable_by(self, person, company):
        """Return the documents of this set that this person can read."""
        # This transaction can have changed the level, the links, or the readers.
        self.env.flush_all()
        self.env.transaction.invalidate_access_cache(self._name)
        companies = company & person.sudo().company_ids or person.sudo().company_id
        return self.with_user(person).with_context(
            allowed_company_ids=companies.ids,
        )._filtered_access("read")

    def _version_with_checksum(self, checksum):
        self.ensure_one()
        return self.version_ids.filtered(lambda item: item.checksum == checksum)[:1]

    @api.model
    def _upload_hold(self, operation, values, documents=None, *, message=False):
        """Keep the upload out of the archive until a person decides.

        Only a document that this person can read is named, and only in the
        answer. The operation stores neither the document nor its name: it
        finds the document again for each reader, with the access of that day.
        """
        person = operation.user_id if operation else self.env.user
        service = self.env.su and not operation
        if documents and not self._reserve_for_hold(
            documents, values.get("checksum") or operation.checksum,
        ):
            if operation.state == "processing":
                # Paperless has the answer already: the next poll reads it.
                return None
            if operation:
                return operation._wait_for_archive_sync()
            raise UserError(self._content_is_busy_message())
        if operation:
            # The queue has no language: explain it in the one of the uploader.
            self = self.with_context(lang=person.lang or self.env.lang)  # noqa: PLW0642
        visible = self.browse()
        if documents and not service:
            visible = documents.with_user(person)._filtered_access("read")[:1]
        if not message and not service:
            message = self.browse()._held_message()
        elif documents and service:
            message = _(
                "This file was not archived again: another document already "
                "contains it. A Documents administrator must link that document "
                "to the record. Then try again.",
            )
        operation = self._upload_store_operation(
            operation,
            {
                **values,
                "state": "duplicate",
                "document_id": False,
                # A name must not outlive the access to the document.
                "error_message": self._held_stored_message() if visible else message,
                "next_attempt_at": False,
            },
        )
        if visible:
            reader = operation.with_user(person).with_context(lang=self.env.lang)
            message = reader.sudo()._held_explanation(reader._held_document())
        # A retry held for the same reason replaces the earlier attempt in
        # Needs attention; retry_of_id keeps the history.
        operation.retry_of_id.filtered(
            lambda item: item.state in ("failed", "duplicate"),
        ).with_user(person).sudo().acknowledge()
        return {
            # The workspace keeps this outcome on screen: label and explain it
            # the way Needs attention does.
            **operation._workspace_values(),
            "operation_id": operation.id,
            "message": message,
        }

    @api.model
    def _held_stored_message(self):
        """Explain a held upload without a word about the other document."""
        return _(
            "This file was not archived again: another document already contains "
            "it. If you cannot see that document, ask a Documents administrator "
            "to give you access to it.",
        )

    def _held_message(self, *, record_level=False):
        """Explain a held upload to a person who can read this document.

        An empty recordset stands for a document that the person cannot read.
        """
        if not self:
            return _(
                "This file was not archived: the archive already holds it, "
                "in a document you cannot see. Ask a Documents "
                "administrator to give you access to that document rather "
                "than uploading this file again.",
            )
        self.ensure_one()
        if self.availability_state == "trashed":
            return _(
                "This file was not archived again: “%(document)s” already "
                "contains it, and is in Trash. A Documents administrator must "
                "restore that document first.",
                document=self.name,
            )
        if not record_level:
            return _(
                "This file was not archived again: “%(document)s” already "
                "contains it.",
                document=self.name,
            )
        if self._level_conflicts_with(record_level):
            return _(
                "This file was not archived again: “%(document)s” already "
                "contains it. That document is “%(level)s”, so it cannot be "
                "attached to this record.",
                document=self.name,
                level=self._confidentiality_values()["confidentiality_label"],
            )
        if not self.has_access("write"):
            return _(
                "This file was not archived again: “%(document)s” already "
                "contains it. Ask a Documents administrator to attach it to "
                "this record.",
                document=self.name,
            )
        return _(
            "This file was not archived again: “%(document)s” already "
            "contains it. Open that document, and attach it to this "
            "record if it belongs here.",
            document=self.name,
        )

    @api.model
    def _upload_decode_content(self, filename, content_base64, confidentiality):
        """Validate the upload request and return the decoded file content."""
        if not filename or not content_base64:
            raise ValidationError(_("Choose a non-empty file."))
        if confidentiality and confidentiality not in dict(CONFIDENTIALITIES):
            raise ValidationError(_("Invalid confidentiality policy."))
        try:
            content = base64.b64decode(content_base64, validate=True)
        except (ValueError, TypeError) as error:
            raise ValidationError(_("The uploaded file is not valid base64.")) from error
        maximum = self.env["ir.config_parameter"].sudo().get_int(
            "usl_documents.max_upload_bytes", 50 * 1024 * 1024,
        )
        if not content or len(content) > maximum:
            raise ValidationError(
                _("The file is empty or exceeds the %(size)s MB upload limit.")
                % {"size": maximum // (1024 * 1024)},
            )
        return content

    @api.model
    def _upload_source_record(self, res_model, res_id):
        """Return the readable source record of the upload, or False."""
        if not (res_model or res_id):
            return False
        if (
            res_model not in self.env["usl.document.link"]._allowed_models()
            or not res_id
        ):
            raise ValidationError(_("Invalid source record for archive ingestion."))
        source_record = self.env[res_model].browse(int(res_id)).exists()
        if not source_record:
            raise ValidationError(_("The source Odoo record no longer exists."))
        source_record.check_access("read")
        return source_record

    @api.model
    def _upload_pending_operation(self):
        """Return the pending operation a queued upload runs for, if any."""
        operation = self.env["usl.document.operation"]
        operation_id = self.env.context.get("usl_documents_operation_id")
        if operation_id and self.env.su:
            operation = operation.sudo().browse(int(operation_id)).exists()
            if not operation or operation.state != "pending":
                raise ValidationError(_("The attachment archive request is no longer pending."))
        return operation

    @api.model
    def _upload_company(self, source_record, res_model, company_id):
        """Resolve the legal company of the upload and check it is allowed."""
        record_company = False
        if source_record:
            record_company = (
                source_record
                if res_model == "res.company"
                else getattr(source_record, "company_id", False)
            )
        company = (
            record_company
            or (
                self.env["res.company"].browse(int(company_id)).exists()
                if company_id
                else self.env.company
            )
        )
        if company_id and record_company and int(company_id) != record_company.id:
            raise ValidationError(
                _("The upload company must match the source record's legal company."),
            )
        if not self.env.su and company not in self.env.user.company_ids:
            raise AccessError(_("You cannot archive a document for this company."))
        return company

    @api.model
    def _upload_archive_context(
        self,
        source_record,
        operation,
        company,
        confidentiality,
        *,
        document_date=None,
        document_type_id=None,
        tag_ids=None,
        original_created_at=None,
        original_modified_at=None,
    ):
        """Build the archive context and return it with the original timestamps."""
        document_type = self.env["usl.paperless.document.type"]
        if document_type_id:
            document_type = document_type.browse(int(document_type_id)).exists()
            if not document_type or not document_type.active:
                raise ValidationError(_("Choose an active Paperless document type."))
        requested_tags = {int(tag_id) for tag_id in (tag_ids or [])}
        tags = self.env["usl.paperless.tag"].search(
            [("id", "in", list(requested_tags)), ("active", "=", True)],
        )
        if set(tags.ids) != requested_tags:
            raise ValidationError(_("One or more selected tags are unavailable."))
        archive_context = (
            (
                operation.context_json
                if operation and operation.context_json
                else source_record.with_context(
                    usl_documents_policy_origin="documents_workspace",
                )._document_archive_context(
                    operation.source_attachment_id if operation else None,
                )
            )
            if source_record
            else {
                "company_id": company.id,
                "confidentiality": confidentiality or "internal",
                "accounting_evidence": False,
                "access_scope": "company",
                "archive_mode": "automatic",
                "document_role": "library",
                "attachment_origin": "documents_workspace",
                "policy_reason": "generic_documents_upload",
                "tags": [],
                "entity_tags": [],
                "tag_record_ids": [],
                "tag_paperless_ids": [],
                "related_records": [],
            }
        )
        archive_context["confidentiality"] = self._upload_confidentiality(
            confidentiality, archive_context, source_record,
        )
        if document_date:
            # JSON-RPC callers (the Documents MCP) can only send a string.
            try:
                parsed_date = fields.Date.to_date(document_date)
            except (TypeError, ValueError):
                parsed_date = None
            if not parsed_date:
                raise ValidationError(
                    _("The document date must be a date written as YYYY-MM-DD."),
                )
            archive_context["document_date"] = fields.Date.to_string(parsed_date)
        if document_type:
            archive_context.update(
                {
                    "document_type": document_type.name,
                    "document_type_record_id": document_type.id,
                    "document_type_paperless_id": document_type.paperless_id or False,
                },
            )
        if tags:
            tag_names = set(tags.mapped("name"))
            paperless_tag_ids = {
                paperless_id
                for paperless_id in tags.mapped("paperless_id")
                if paperless_id
            }
            archive_context.update(
                {
                    "tags": sorted(
                        set(archive_context.get("tags") or []) | tag_names,
                    ),
                    "tag_record_ids": sorted(
                        set(archive_context.get("tag_record_ids") or [])
                        | set(tags.ids),
                    ),
                    "tag_paperless_ids": sorted(
                        set(archive_context.get("tag_paperless_ids") or [])
                        | paperless_tag_ids,
                    ),
                },
            )
        original_created_at = fields.Datetime.to_datetime(
            original_created_at or archive_context.get("original_created_at"),
        ) or fields.Datetime.now()
        original_modified_at = fields.Datetime.to_datetime(
            original_modified_at or archive_context.get("original_modified_at"),
        ) or original_created_at
        archive_context.update(
            {
                "original_created_at": fields.Datetime.to_string(
                    original_created_at,
                ),
                "original_modified_at": fields.Datetime.to_string(
                    original_modified_at,
                ),
            },
        )
        return archive_context, original_created_at, original_modified_at

    @api.model
    def _upload_confidentiality(self, requested, archive_context, source_record):
        """Return the level that applies, or refuse a level that cannot.

        The source record sets the lowest level, and its readers see the file
        whatever the level is. A person who asks for less, or for an audience
        that the record does not have, gets an explanation instead of a file
        under another level.
        """
        policy = archive_context.get("confidentiality") or "internal"
        if not requested or requested == policy:
            return policy
        stronger = CONFIDENTIALITY_ORDER[requested] > CONFIDENTIALITY_ORDER[policy]
        if self.env.su:
            # A service such as Sign cannot answer a question: never go lower.
            return requested if stronger else policy
        labels = dict(
            self._fields["confidentiality"]._description_selection(self.env),
        )
        names = {
            "record": source_record.display_name,
            "requested": labels[requested],
            "policy": labels[policy],
        }
        if not stronger:
            raise UserError(
                _(
                    "The file was not archived. Files of “%(record)s” are always "
                    "“%(policy)s”, so “%(requested)s” is not possible here. Leave "
                    "the level empty, or upload the file without this record.",
                    **names,
                ),
            )
        if (
            requested in ("hr", "private")
            and archive_context.get("access_scope") == "linked_record"
        ):
            raise UserError(
                _(
                    "The file was not archived. Everyone who can open “%(record)s” "
                    "would see it, so it cannot be “%(requested)s” here. Upload "
                    "the file without this record, or choose another level.",
                    **names,
                ),
            )
        return requested

    @api.model
    def _upload_retry_operation(self, checksum, metadata_hash):
        """Return the user's latest unacknowledged failed attempt for this file."""
        return self.env["usl.document.operation"].search(
            [
                ("checksum", "=", checksum),
                ("metadata_hash", "=", metadata_hash),
                ("user_id", "=", self.env.user.id),
                ("state", "in", ("failed", "duplicate")),
                ("acknowledged", "=", False),
            ],
            order="create_date desc, id desc",
            limit=1,
        )

    @api.model
    def _upload_remote_matches(self, checksum, metadata_hash, company):
        """Find a mirrored Paperless document with the same fingerprint.

        Return the matching mirrored document and version, the mirrored
        documents with the same file under another classification, and the
        remote matches that no authorized Odoo document mirrors. A copy that belongs
        to another company is neither: the upload archives its own company's
        copy, whichever companies the uploader has switched on.
        """
        # Paperless declares only text lookups on the root file's checksum and
        # ignores a bare ``checksum`` parameter, so the exact lookup is the
        # one that filters. API v10 lists each file's checksum in ``versions``.
        remote_candidates = self._paperless().search(
            "", page=1, page_size=2, filters={"checksum__iexact": checksum},
        ).get("results", [])
        remote_matches = [
            item
            for item in remote_candidates
            if checksum
            in {
                item.get("checksum"),
                *[
                    version.get("checksum")
                    for version in (item.get("versions") or [])
                ],
            }
        ]
        unknown_remote_matches = []
        mirrored_match = self.browse()
        same_content = self.browse()
        mirrored_version = self.env["usl.document.version"]
        for remote_match in remote_matches:
            remote_id = int(remote_match["id"])
            # Only the owning company is read here, to set the copy aside;
            # nothing from the elevated lookup reaches the user or the result.
            owner = self.sudo().search([("paperless_id", "=", remote_id)], limit=1)
            if owner.company_id and owner.company_id != company:
                continue
            mirrored = self.search([("paperless_id", "=", remote_id)], limit=1)
            if not mirrored:
                unknown_remote_matches.append(remote_match)
                continue
            matches, version = mirrored._archive_fingerprint_version(
                checksum,
                metadata_hash,
            )
            if matches:
                mirrored_match = mirrored
                mirrored_version = version
                break
            same_content |= mirrored
        return mirrored_match, mirrored_version, same_content, unknown_remote_matches

    @api.model
    def _upload_reuse_document(
        self,
        document,
        version,
        operation,
        archive_context,
        checksum,
        metadata_hash,
    ):
        """Attach the upload's classification to an identical existing document."""
        if document._level_conflicts_with(archive_context.get("confidentiality")):
            # The record has this restricted document already: add no reader.
            archive_context = {
                **archive_context,
                "related_records": [
                    target
                    for target in archive_context.get("related_records") or []
                    if document._is_linked_to(
                        self.env[target["model"]].browse(int(target["id"])),
                    )
                ],
            }
        if version:
            archive_context = {
                **archive_context,
                "related_records": [
                    {
                        **target,
                        "version_id": version.paperless_version_id,
                    }
                    for target in archive_context.get("related_records") or []
                ],
            }
        document._apply_archive_context(
            archive_context,
            submitted_by=operation.user_id if operation else self.env.user,
            access_user=(
                operation._archive_context_access_user()
                if operation
                else self.env.user
            ),
        )
        if operation:
            operation.sudo().write(
                {
                    "state": "archived",
                    "checksum": checksum,
                    "metadata_hash": metadata_hash,
                    "document_id": document._readable_by(
                        operation.user_id, operation.company_id,
                    ).id,
                    "context_json": archive_context,
                    "error_message": False,
                    "next_attempt_at": False,
                },
            )
        return {
            "state": "duplicate",
            "document_id": document.id,
            "message": _(
                "“%(document)s” already contains this exact file and "
                "classification; the existing archive document was reused.",
            )
            % {"document": document.name},
            **document._confidentiality_values(),
        }

    def _confidentiality_values(self):
        """Give the level that applies, for a receipt or for the workspace."""
        self.ensure_one()
        labels = dict(
            self._fields["confidentiality"]._description_selection(self.env),
        )
        return {
            "confidentiality": self.confidentiality,
            "confidentiality_label": labels.get(self.confidentiality, False),
        }

    @api.model
    def _upload_operation_values(
        self,
        filename,
        content_type,
        company,
        confidentiality,
        res_model,
        res_id,
        source,
        archive_context,
        checksum,
        metadata_hash,
        retry_operation,
        original_created_at,
        original_modified_at,
    ):
        """Return the operation values of a new upload in the uploading state."""
        return {
            "name": filename,
            "state": "uploading",
            "checksum": checksum,
            "metadata_hash": metadata_hash,
            "mime_type": content_type,
            "company_id": company.id,
            "confidentiality": confidentiality,
            "res_model": res_model,
            "res_id": int(res_id) if res_id else 0,
            "source": source,
            "accounting_evidence": bool(archive_context.get("accounting_evidence")),
            "access_scope": archive_context.get("access_scope") or "linked_record",
            "archive_mode": archive_context.get("archive_mode") or "automatic",
            "document_role": archive_context.get("document_role") or "library",
            "attachment_origin": (
                archive_context.get("attachment_origin") or "documents_workspace"
            ),
            "policy_reason": (
                archive_context.get("policy_reason") or "generic_documents_upload"
            ),
            "context_json": archive_context,
            "original_created_at": original_created_at,
            "original_modified_at": original_modified_at,
            "retry_of_id": retry_operation.id,
            "retry_count": (retry_operation.retry_count + 1)
            if retry_operation
            else 0,
        }

    @api.model
    def _upload_store_operation(self, operation, values):
        """Write the values on the queued operation or create a new one."""
        if operation:
            operation.sudo().write(values)
            return operation
        return self.env["usl.document.operation"].sudo().create(values)

    def link_to_record(
        self,
        res_model,
        res_id,
        version_id=None,
        *,
        archive_mode="automatic",
        policy_role="library",
        attachment_origin="documents_workspace",
        policy_reason="manual_documents_link",
    ):
        self.ensure_one()
        if not version_id:
            # The record waits for this exact file, maybe an earlier version.
            held = self._held_uploads(res_model, int(res_id))[:1]
            version = held and self.sudo()._version_with_checksum(held.checksum)
            version_id = version and version.paperless_version_id or None
        link = self.env["usl.document.link"].create_for_record(
            self,
            res_model,
            int(res_id),
            version_id=version_id,
            archive_mode=archive_mode,
            policy_role=policy_role,
            attachment_origin=attachment_origin,
            policy_reason=policy_reason,
        )
        self._settle_held_uploads(res_model, int(res_id))
        self._link_evidence_copies(res_model, int(res_id))
        return link

    def _held_uploads(self, res_model, res_id):
        """Return the uploads of this file that wait for this record."""
        return self._waiting_uploads().filtered(
            lambda item: (item.res_model, item.res_id) == (res_model, res_id),
        )

    def _content_checksums(self):
        """Return the checksum of each file that this document holds."""
        self.ensure_one()
        document = self.sudo()
        return sorted(
            {document.checksum, *document.version_ids.mapped("checksum")} - {False},
        )

    def _waiting_uploads(self):
        """Return the uploads of this file that wait for a decision."""
        self.ensure_one()
        document = self.sudo()
        domain = [
            ("state", "=", "duplicate"),
            ("acknowledged", "=", False),
            ("checksum", "in", document._content_checksums()),
        ]
        if document.company_id:
            domain.append(("company_id", "=", document.company_id.id))
        return self.env["usl.document.operation"].sudo().search(domain)

    @api.model
    def _content_is_busy_message(self):
        return _(
            "Somebody else uses the same file in Documents at this moment. Try "
            "again in a few seconds.",
        )

    @api.model
    def _reserve_for_hold(self, documents, checksum):
        """Keep these documents out of Trash until this transaction ends.

        Return False if one of them goes to Trash now, or went there after
        this transaction took its snapshot.
        """
        documents = documents.sudo()
        for company in documents._content_companies():
            self.env.cr.execute(
                "SELECT pg_try_advisory_xact_lock_shared(hashtextextended(%s, 0))",
                [self._upload_content_key(checksum, company)],
            )
            if not self.env.cr.fetchone()[0]:
                return False
        live = documents.filtered(lambda item: item.availability_state != "trashed")
        if not live:
            return True
        with self.env.registry.cursor() as new_cr:
            new_cr.execute(
                """
                SELECT 1 FROM usl_document
                 WHERE id = ANY(%s) AND availability_state = 'trashed'
                """,
                [live.ids],
            )
            return not new_cr.fetchone()

    def _confirm_archived_content(self, checksum):
        """Return a document of this set that holds this file at this moment.

        ``availability_state`` is a copy of Paperless that the synchronization
        refreshes every few minutes, and a deletion made in Paperless itself
        can take longer to arrive. So the state is only a first filter: Odoo
        keeps the documents out of Trash until this transaction ends, and asks
        Paperless for the document and its checksums. No answer is no proof.
        """
        if not self:
            return self
        if not self._reserve_for_hold(self, checksum):
            raise UserError(self._content_is_busy_message())
        for document in self.sudo():
            try:
                payload = self._paperless().get_document(document.paperless_id)
            except PaperlessNotFound:
                continue
            except PaperlessError:
                return self.browse()
            versions = payload.get("versions") or []
            if checksum in {
                payload.get("checksum"),
                *(version.get("checksum") for version in versions),
            }:
                return document
        return self.browse()

    def _content_companies(self):
        """Return the companies whose uploads can wait for these documents."""
        documents = self.sudo()
        if all(document.company_id for document in documents):
            return documents.company_id.sorted("id")
        return self.env["res.company"].sudo().with_context(
            active_test=False,
        ).search([], order="id")

    def _reserve_links(self, *, shared):
        """Reserve the links of this document until this transaction ends."""
        self.ensure_one()
        function = "pg_try_advisory_xact_lock" + ("_shared" if shared else "")
        self.env.cr.execute(
            f"SELECT {function}(hashtextextended(%s, 0))",
            [f"usl_documents:links:{self.id}"],
        )
        if not self.env.cr.fetchone()[0]:
            raise UserError(self._content_is_busy_message())

    def _reserve_for_link(self):
        """Keep these documents out of Trash while a record gets a link to them."""
        if not self:
            return
        for document in self:
            document._reserve_links(shared=True)
        with self.env.registry.cursor() as new_cr:
            new_cr.execute(
                """
                SELECT 1 FROM usl_document
                 WHERE id = ANY(%s) AND availability_state = 'trashed'
                """,
                [self.ids],
            )
            if new_cr.fetchone():
                raise UserError(self._content_is_busy_message())

    def _check_no_link_since_snapshot(self):
        """Refuse when another transaction linked this document a moment ago.

        This transaction cannot see such a link. A link that it removed itself
        is still in the other transactions, but its row is in the snapshot.
        """
        known = self.sudo().link_ids.filtered("active").ids
        self.env.cr.execute("SELECT pg_current_snapshot()::text")
        snapshot = self.env.cr.fetchone()[0]
        with self.env.registry.cursor() as new_cr:
            new_cr.execute(
                """
                SELECT 1 FROM usl_document_link
                 WHERE document_id = %s AND active AND id != ALL(%s::int[])
                   AND NOT pg_visible_in_snapshot(
                       xmin::text::xid8, %s::pg_snapshot)
                """,
                [self.id, known, snapshot],
            )
            if new_cr.fetchone():
                raise UserError(self._content_is_busy_message())

    def _reserve_for_trash(self):
        """Stop new links and held uploads until this transaction ends."""
        self.ensure_one()
        self._reserve_links(shared=False)
        self._check_no_link_since_snapshot()
        checksums = self._content_checksums()
        for company in self._content_companies():
            for checksum in checksums:
                self.env.cr.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                    [self._upload_content_key(checksum, company)],
                )
                if not self.env.cr.fetchone()[0]:
                    raise UserError(self._content_is_busy_message())
        # This transaction keeps its first snapshot: a new one shows the
        # uploads that were held since then.
        with self.env.registry.cursor() as new_cr:
            new_cr.execute(
                """
                SELECT id FROM usl_document_operation
                 WHERE state = 'duplicate' AND acknowledged IS NOT TRUE
                   AND checksum = ANY(%s) AND company_id = ANY(%s)
                """,
                [checksums, self._content_companies().ids],
            )
            committed = {row[0] for row in new_cr.fetchall()}
        known = self.env["usl.document.operation"].sudo().search(
            [
                ("id", "in", list(committed)),
                ("state", "in", ("duplicate", "archived")),
            ],
        )
        if committed - set(known.ids):
            raise UserError(self._content_is_busy_message())

    def _waiting_blocker(self):
        """Say which uploads wait for this file, or return False.

        Name only the records that the current user can read.
        """
        self.ensure_one()
        waiting = self._waiting_uploads()
        if not waiting:
            return False
        names = []
        hidden = False
        for operation in waiting:
            record = operation._held_source_record()
            if record:
                names.append(
                    _(
                        "%(model)s “%(record)s”",
                        model=self.env["ir.model"]._get(record._name).name,
                        record=record.display_name,
                    ),
                )
            elif operation.user_id == self.env.user:
                names.append(_("your upload “%(name)s”", name=operation.name))
            else:
                hidden = True
        names = list(dict.fromkeys(names))
        others = len(names) - 10
        names = names[:10]
        if others > 0:
            names.append(_("%(count)s more", count=others))
        if hidden:
            names.append(_("other uploads that you cannot see"))
        return _(
            "“%(document)s” cannot be deleted now: the same file waits for a "
            "decision under “Needs attention” on the Documents home page, for: "
            "%(uploads)s. The person who uploaded it, or a Documents "
            "administrator, must attach it or dismiss it first.",
            document=self.name,
            uploads=", ".join(names),
        )

    def _link_evidence_copies(self, res_model, res_id):
        """Link the records to which Odoo copied this file from this record.

        Only a copy that already waits for a decision is concerned: the person
        who linked the original has made that decision for both.
        """
        self.ensure_one()
        record = self.env[res_model].sudo().browse(res_id)
        if not hasattr(record, "_document_evidence_copies"):
            return
        for copy in record._document_evidence_copies():
            held = self._held_uploads(copy._name, copy.id)[:1]
            if held and not self._level_conflicts_with(held.confidentiality):
                version = self.sudo()._version_with_checksum(held.checksum)
                self.sudo().with_context(
                    usl_documents_linked_by_id=self.env.uid,
                ).link_to_record(
                    copy._name,
                    copy.id,
                    version_id=version.paperless_version_id or None,
                    **held._link_policy(),
                )

    def _settle_held_uploads(self, res_model, res_id):
        """Close the uploads of this file that this record was waiting for.

        The record now has the document, so nothing is left to decide. The
        document keeps the strictest level of the two, as when several records
        archive the same file. An uploader who cannot read the document learns
        that the upload is settled, and nothing about the document.
        """
        self.ensure_one()
        document = self.sudo()
        held = self._held_uploads(res_model, res_id)
        if not held:
            return
        level = max(
            (document.confidentiality, *held.mapped("confidentiality")),
            key=lambda item: CONFIDENTIALITY_ORDER.get(item, 0),
        )
        evidence = document.accounting_evidence or any(
            held.mapped("accounting_evidence"),
        )
        # The readers of a restricted document stay the same, as when the
        # archive reuses a document for a record.
        scope = (
            "linked_record"
            if document.confidentiality not in ("hr", "private")
            and any(
                (operation.context_json or {}).get("access_scope") == "linked_record"
                for operation in held
            )
            else document.access_scope
        )
        if (level, evidence, scope) != (
            document.confidentiality,
            document.accounting_evidence,
            document.access_scope,
        ):
            deferred = self.env.context.get("usl_documents_defer_access_sync")
            with nullcontext() if deferred else document._revoke_or_undo():
                document.with_context(usl_documents_policy_write=True).write(
                    {
                        "confidentiality": level,
                        "accounting_evidence": evidence,
                        "access_scope": scope,
                    },
                )
                if not deferred:
                    archive = document.with_user(self.env.ref("base.user_root"))
                    archive._recompute_linked_record_access()
                    archive.action_sync_permissions()
        link = document.link_ids.filtered(
            lambda item: item.active
            and item.res_model == res_model
            and item.res_id == res_id,
        )
        for operation in held:
            link._keep_strictest_policy(**operation._link_policy())
            link._keep_versions(document._version_with_checksum(operation.checksum))
        held.write({"state": "archived", "document_id": False, "error_message": False})
        self._link_related_records(held)
        # Last: the links and the level above decide who reads the document.
        for operation in held:
            operation.document_id = document._readable_by(
                operation.user_id, operation.company_id,
            )
        document.reconcile_linked_classification(limit=1000)

    def _link_related_records(self, held):
        """Link the other records of these uploads, as the archive would do."""
        for operation in held:
            if self._level_conflicts_with(operation.confidentiality):
                continue
            policy = operation._link_policy()
            version = self.sudo()._version_with_checksum(operation.checksum)
            for target in (operation.context_json or {}).get("related_records") or []:
                key = (target["model"], int(target["id"]))
                record = self.env[key[0]].browse(key[1]).exists()
                if (
                    key == (operation.res_model, operation.res_id)
                    or not record
                    or not record.has_access("read")
                ):
                    continue
                self.link_to_record(
                    record._name,
                    record.id,
                    version_id=version.paperless_version_id or None,
                    **{
                        **policy,
                        "policy_role": target.get("document_role")
                        or policy["policy_role"],
                    },
                )

    def _links_blocker(self, *, permanent=False):
        """Explain which records or uploads still need this document, or return False.

        Name only the records the current user can read, and say that others
        exist. A link to a record that no longer exists protects nothing,
        except from a permanent deletion.
        """
        self.ensure_one()
        every_link = self.sudo().link_ids.filtered("active")
        links = every_link.filtered(
            lambda link: link.res_model in self.env
            and self.env[link.res_model].sudo().browse(link.res_id).exists(),
        )
        if not (every_link if permanent else links):
            return self._waiting_blocker()
        visible = links & self._accessible_active_links().sudo()
        shown = visible[:10]
        names = [
            _(
                "%(model)s “%(record)s”",
                model=self.env["ir.model"]._get(link.res_model).name,
                record=link.record_name,
            )
            for link in shown
        ]
        others = len(visible) - len(shown)
        if others:
            names.append(_("%(count)s more", count=others))
        if links - visible:
            names.append(_("other records that you cannot see"))
        if permanent and every_link - links:
            names.append(_("a record that no longer exists"))
        values = {"document": self.name, "records": ", ".join(names)}
        if permanent:
            return _(
                "“%(document)s” is still linked to: %(records)s. Remove every link "
                "before permanent deletion.",
                **values,
            )
        return _(
            "“%(document)s” is still linked to: %(records)s. Remove every link "
            "before you move it to Trash.",
            **values,
        )

    def upload_new_version(
        self, filename, content_base64, content_type, version_label=None,
    ):
        self.ensure_one()
        self.check_access("write")
        if self.availability_state != "available":
            raise UserError(
                _("A replacement cannot be added while the root document is unavailable."),
            )
        try:
            content = base64.b64decode(content_base64, validate=True)
        except (ValueError, TypeError) as error:
            raise ValidationError(_("The replacement file is not valid base64.")) from error
        maximum = self.env["ir.config_parameter"].sudo().get_int(
            "usl_documents.max_upload_bytes", 50 * 1024 * 1024,
        )
        if not content or len(content) > maximum:
            raise ValidationError(
                _("The file is empty or exceeds the %(size)s MB upload limit.")
                % {"size": maximum // (1024 * 1024)},
            )
        checksum = hashlib.sha256(content).hexdigest()
        if checksum in ({self.checksum} | set(self.version_ids.mapped("checksum"))):
            return {
                "state": "duplicate",
                "document_id": self.id,
                "message": _(
                    "“%(document)s” already contains this exact file.",
                )
                % {"document": self.name},
            }
        return self._queue_new_version(
            content,
            filename,
            content_type,
            version_label=version_label or filename,
        )

    def _queue_new_version(
        self, content, filename, content_type, *, version_label, restored_from=None,
    ):
        self.ensure_one()
        checksum = hashlib.sha256(content).hexdigest()
        operation = self.env["usl.document.operation"].sudo().create(
            {
                # The uploader did not send this file: its name is a detail of
                # the document, and that person can lose access to it.
                "name": _("Earlier version of a document")
                if restored_from
                else filename,
                "state": "uploading",
                "checksum": checksum,
                "mime_type": content_type,
                "company_id": self.company_id.id,
                "confidentiality": self.confidentiality,
                "source": self.source
                if self.source in dict(
                    self.env["usl.document.operation"]._fields["source"].selection,
                )
                else "odoo_upload",
                "target_document_id": self.id,
                "archive_mode": "automatic",
                "document_role": self.intake_role or "library",
                "attachment_origin": "documents_workspace",
                "policy_reason": "document_version_update",
            },
        )
        try:
            task_id = self._paperless().update_version(
                self.paperless_id,
                content,
                filename,
                content_type,
                version_label=version_label or filename,
            )
            operation.sudo().write(
                {"state": "processing", "paperless_task_id": task_id},
            )
        except PaperlessError as error:
            operation.sudo().write({"state": "failed", "error_message": str(error)})
            raise
        return {
            "state": "processing",
            "operation_id": operation.id,
            "task_id": task_id,
            "message": (
                _(
                    "An earlier file from “%(document)s” is being restored as its "
                    "new current version. "
                    "Earlier versions remain available.",
                )
                % {"document": self.name}
                if restored_from
                else _(
                    "“%(document)s” is receiving a new version. Earlier versions "
                    "remain available.",
                )
                % {"document": self.name}
            ),
        }

    def restore_version(self, paperless_version_id):
        self.ensure_one()
        self.check_access("write")
        if self.availability_state != "available":
            raise UserError(
                _("A version cannot be restored while the document is unavailable."),
            )
        version = self.version_ids.filtered(
            lambda item: item.paperless_version_id == str(paperless_version_id),
        )
        if not version:
            raise ValidationError(_("That file version is no longer available."))
        if version.is_current:
            raise ValidationError(_("That file is already the current version."))
        content, headers = self._paperless().download(
            self.paperless_id,
            version_id=version.paperless_version_id,
            original=True,
        )
        content_type = (
            headers.get("Content-Type")
            or headers.get("content-type")
            or version.mime_type
            or "application/octet-stream"
        ).split(";", 1)[0]
        filename = version.original_filename or self.original_filename or self.name
        return self._queue_new_version(
            content,
            filename,
            content_type,
            version_label=_("Restored from %s") % version.label,
            restored_from=version.paperless_version_id,
        )

    def restore_from_trash(self):
        self.ensure_one()
        self._require_manager()
        self.check_access("write")
        if self.availability_state != "trashed":
            raise ValidationError(_("This document is not in Trash."))
        result = self._paperless().restore_trashed_documents([self.paperless_id])
        restored_ids = {int(item) for item in result.get("doc_ids", [])}
        if restored_ids and self.paperless_id not in restored_ids:
            raise UserError(
                _("Paperless did not confirm restoration of this document."),
            )
        payload = self._paperless().get_document(self.paperless_id)
        values = self._paperless_values(payload)
        values.pop("source", None)
        values.update(
            {
                "trashed_at": False,
                "trashed_by_id": False,
                "trashed_by_label": False,
                "retention_until": False,
                "deletion_approved_by_id": False,
                "deletion_approved_at": False,
                "deletion_reason": False,
            },
        )
        self.sudo().with_context(usl_documents_cache_write=True).write(values)
        self._synchronize_versions(payload.get("versions") or [])
        self.action_sync_permissions()
        return {
            "state": "restored",
            "document_id": self.id,
            "message": _(
                "“%(document)s” was restored. Its Odoo links and archive identity "
                "were preserved.",
            )
            % {"document": self.name},
        }

    def move_to_trash(self):
        """Move a document that no Odoo record uses any more to Trash."""
        self.ensure_one()
        self.check_access("write")
        if self.availability_state != "available":
            raise ValidationError(_("Only an available document can be moved to Trash."))
        self._reserve_for_trash()
        blocker = self._links_blocker()
        if blocker:
            raise UserError(blocker)
        self._paperless().trash_document(self.paperless_id)
        now = fields.Datetime.now()
        retention_days = self.env["ir.config_parameter"].sudo().get_int(
            "usl_documents.paperless_trash_retention_days",
            30,
        )
        self.sudo().with_context(usl_documents_cache_write=True).write(
            {
                "availability_state": "trashed",
                "trashed_at": now,
                "trashed_by_id": self.env.user.id,
                "trashed_by_label": self.env.user.display_name,
                "retention_until": now + timedelta(days=max(0, retention_days)),
                "last_error": False,
                "permission_sync_state": "pending",
                "permission_sync_error": False,
                "permission_checked_at": False,
            },
        )
        self.message_post(
            body=_(
                "%(user)s moved this document to Paperless Trash.",
                user=self.env.user.display_name,
            ),
        )
        return {
            "state": "trashed",
            "document_id": self.id,
            "message": _(
                "“%(document)s” was moved to Trash. A Documents administrator can "
                "restore it.",
            )
            % {"document": self.name},
        }

    def approve_permanent_deletion(self, reason):
        self.ensure_one()
        self._require_manager()
        if self.availability_state != "trashed":
            raise ValidationError(_("Only a document in Trash can be approved."))
        if not (reason or "").strip():
            raise ValidationError(_("Record why permanent deletion is authorized."))
        self.sudo().with_context(usl_documents_cache_write=True).write(
            {
                "deletion_approved_by_id": self.env.user.id,
                "deletion_approved_at": fields.Datetime.now(),
                "deletion_reason": reason.strip(),
            },
        )
        return True

    def action_approve_permanent_deletion(self):
        for document in self:
            document.approve_permanent_deletion(document.deletion_reason)
        return True

    def action_permanently_delete_from_trash(self):
        for document in self:
            document.permanently_delete_from_trash()
        return True

    def permanently_delete_from_trash(self):
        """Delete an approved, expired, unlinked root and retain an Odoo tombstone."""
        self.ensure_one()
        self._require_manager()
        if self.availability_state != "trashed":
            raise ValidationError(_("Only a document in Trash can be deleted."))
        if self.retention_hold:
            raise UserError(_("A retention hold blocks permanent deletion."))
        self._reserve_for_trash()
        blocker = self._links_blocker(permanent=True)
        if blocker:
            raise UserError(blocker)
        if not self.deletion_approved_at or not self.deletion_reason:
            raise UserError(_("Approve permanent deletion and record a reason first."))
        if self.retention_until and self.retention_until > fields.Datetime.now():
            raise UserError(
                _("The archive retention period has not ended yet."),
            )
        self._paperless().permanently_delete_trashed_documents([self.paperless_id])
        self.sudo().with_context(usl_documents_cache_write=True).write(
            {
                "availability_state": "permanently_deleted",
                "permanently_deleted_at": fields.Datetime.now(),
                "last_error": False,
            },
        )
        self.message_post(
            body=_(
                "Paperless document %(paperless_id)s was permanently deleted. "
                "Approval: %(reason)s",
            )
            % {
                "paperless_id": self.paperless_id,
                "reason": self.deletion_reason,
            },
        )
        return True

    def _stays_usable_without(self, record):
        """Say if this person could link this document to the record again.

        The readers of a document can come from its links. So remove the link of
        this record, ask the native rules, and undo that: nothing is sent.
        """
        self.ensure_one()
        with self.env.cr.savepoint() as savepoint:
            self.sudo().link_ids.filtered(
                lambda link: link.active
                and (link.res_model, link.res_id) == (record._name, record.id),
            ).with_user(SUPERUSER_ID).unlink()
            self._recompute_linked_record_access(sync_permissions=False)
            self.env.flush_all()
            self.env.transaction.invalidate_access_cache(self._name)
            usable = self.has_access("write")
            savepoint.rollback()
        return usable

    def _forget_version_of_record(self, record, checksum, files):
        """Stop naming a removed file; the record still has these other files."""
        self.ensure_one()
        on_record, former = files._usl_documents_files_on_record(
            self, record._name, record.id,
        )
        kept = {on_record[file] for file in files}
        if checksum in kept:
            return
        link = self.sudo().link_ids.filtered(
            lambda item: item.active
            and (item.res_model, item.res_id) == (record._name, record.id),
        )
        versions = self.sudo().version_ids
        removed = versions.filtered(lambda version: version.checksum == checksum)
        others = (
            link.other_version_ids
            | versions.filtered(lambda version: version.checksum in kept)
        ).filtered(lambda version: version.checksum not in former) - removed
        main = versions.filtered(
            lambda version: version.paperless_version_id == link.version_id,
        )
        if main <= removed and others:
            main = others[0]
        others -= main
        values = {}
        if main and main.paperless_version_id != link.version_id:
            values["version_id"] = main.paperless_version_id
        if others != link.other_version_ids:
            values["other_version_ids"] = [Command.set(others.ids)]
        if values:
            link.write(values)

    def unlink_from_record(self, res_model, res_id):
        self.ensure_one()
        self.check_access("write")
        if res_model not in self.env["usl.document.link"]._allowed_models():
            raise ValidationError(_("This Odoo model cannot carry archived documents."))
        record = self.env[res_model].browse(int(res_id)).exists()
        if not record:
            raise ValidationError(_("The linked Odoo record no longer exists."))
        record.check_access("write")
        links = self.env["usl.document.link"].sudo().search(
            [
                ("document_id", "=", self.id),
                ("res_model", "=", res_model),
                ("res_id", "=", int(res_id)),
                ("active", "=", True),
            ],
        )
        if not links:
            return False
        # The caller and target record were authorized above. Removing this
        # recoverable relationship can cascade to technical chatter metadata,
        # so execute that narrow cleanup as Odoo's service identity instead of
        # requiring the human-only permanent-deletion capability.
        links.with_user(SUPERUSER_ID).unlink()
        self._recompute_linked_record_access(sync_permissions=True)
        return True
