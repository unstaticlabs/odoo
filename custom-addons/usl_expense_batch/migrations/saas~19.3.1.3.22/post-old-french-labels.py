"""Replace the French labels that this module delivered with a wrong text.

An ordinary update adds an absent French text and keeps a present one. A label
that is not exactly the old delivered text was changed by a person: keep it.
"""

from odoo import SUPERUSER_ID, api

LANG = "fr_FR"
# (English text, old French text, new French text, field, records)
LABELS = [
    (
        "Batch readiness",
        "Préparation de la note",
        "Préparation du lot",
        "field_description",
        [
            "usl_expense_batch.field_hr_expense__batch_readiness",
            "usl_expense_batch.field_usl_expense_batch__readiness_state",
            "usl_expense_batch.field_usl_expense_batch_create_wizard__readiness_state",
        ],
    ),
]


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    if LANG not in dict(env["res.lang"].get_installed()):
        return
    for source, old, new, field_name, xmlids in LABELS:
        for xmlid in xmlids:
            record = env.ref(xmlid, raise_if_not_found=False)
            if not record:
                continue
            translations, _context = record.get_field_translations(field_name, [LANG])
            if not any(t["source"] == source and t["value"] == old for t in translations):
                continue
            by_term = callable(record._fields[field_name].translate)
            record.update_field_translations(field_name, {LANG: {source: new} if by_term else new})
