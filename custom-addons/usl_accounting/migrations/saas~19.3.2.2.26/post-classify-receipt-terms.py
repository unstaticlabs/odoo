"""Classify terms pages that reached expenses before the receipt file role existed.

Only the new `usl_receipt_kind` column is written, with SQL, so no other
attachment column or row content changes.
"""

from odoo import SUPERUSER_ID, api
from odoo.exceptions import AccessError

from odoo.addons.usl_accounting.tools.expense_receipt_email import MAX_SOURCE_BYTES, incidental_terms


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    attachments = env["ir.attachment"].search([
        ("res_model", "=", "hr.expense"), ("res_id", "!=", False),
        ("mimetype", "in", ("text/html", "text/plain")),
        ("file_size", ">", 0), ("file_size", "<=", MAX_SOURCE_BYTES),
        ("usl_receipt_kind", "=", False),
    ])
    terms = []
    for attachment in attachments:
        try:
            if incidental_terms(attachment.raw.content):
                terms.append(attachment.id)
        except (AccessError, OSError):
            continue
    if terms:
        cr.execute(
            "UPDATE ir_attachment SET usl_receipt_kind = 'terms' WHERE id = ANY(%s) AND usl_receipt_kind IS NULL",
            [terms],
        )
