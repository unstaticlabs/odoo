from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Tell each upload of an official statement its file and its person.

    An earlier release kept only the link from the file to its last upload, and a
    retry removed it. The same bytes, sent by a service for no record, show the
    other uploads.
    """
    del version
    env = api.Environment(cr, SUPERUSER_ID, {})
    Operation = env["usl.document.operation"]
    files = env["account.bank.ingestion.file"].search(
        [("classification", "=", "pdf"), ("statement_id", "!=", False)], order="id",
    )
    for source_file in files:
        uploads = source_file.paperless_operation_id | Operation.search(
            [
                ("checksum", "=", source_file.sha256),
                ("company_id", "=", source_file.company_id.id),
                ("source", "=", "odoo_attachment"),
                ("source_attachment_id", "=", False),
                ("res_id", "in", (0, False)),
                ("target_document_id", "=", False),
            ],
        )
        uploads.filtered(lambda item: not item.bank_evidence_file_id).write(
            {
                "bank_evidence_file_id": source_file.id,
                "bank_evidence_requested_by_id": source_file._person_who_asks().id,
            },
        )
        for upload in uploads.filtered(
            lambda item: item.state == "archived"
            and item.document_id
            and not item.target_document_id,
        ):
            document = upload.document_id
            upload.created_document = (
                document.create_date >= upload.create_date
                and document.metadata_hash == upload.metadata_hash
            )
