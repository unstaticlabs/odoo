"""Replace the French labels that this module delivered with a wrong text.

An ordinary update adds an absent French text and keeps a present one. A label
that is not exactly the old delivered text was changed by a person: keep it.
"""

from odoo import SUPERUSER_ID, api

LANG = "fr_FR"
# (English text, old French text, new French text, field, records)
LABELS = [
    (
        "Channel",
        "Chaîne",
        "Canal",
        "field_description",
        [
            "usl_b2c.field_b2c_accounting_session__channel_id",
            "usl_b2c.field_b2c_fulfilment_event__channel_id",
            "usl_b2c.field_b2c_order__channel_id",
            "usl_b2c.field_b2c_order_line__channel_id",
            "usl_b2c.field_b2c_order_source__channel_id",
            "usl_b2c.field_b2c_payment_event__channel_id",
            "usl_b2c.field_b2c_product_alias__channel_id",
        ],
    ),
    (
        "Channel",
        "Chaîne",
        "Canal",
        "arch_db",
        [
            "usl_b2c.view_b2c_accounting_session_search",
            "usl_b2c.view_b2c_fulfilment_event_search",
            "usl_b2c.view_b2c_order_line_search",
            "usl_b2c.view_b2c_order_search",
            "usl_b2c.view_b2c_payment_event_search",
            "usl_b2c.view_b2c_product_alias_search",
        ],
    ),
    (
        "Complete",
        "Terminer",
        "Complet",
        "name",
        [
            "usl_b2c.selection__b2c_fulfilment_event__completeness_state__complete",
            "usl_b2c.selection__b2c_order__amount_completeness__complete",
            "usl_b2c.selection__b2c_order_line__amount_completeness__complete",
            "usl_b2c.selection__b2c_order_source__completeness_state__complete",
            "usl_b2c.selection__b2c_payment_event__completeness_state__complete",
        ],
    ),
    (
        "Mixed",
        "Mélangé",
        "Mixte",
        "name",
        [
            "usl_b2c.selection__b2c_channel__default_fulfilment_mode__mixed",
            "usl_b2c.selection__b2c_fulfilment_event__fulfilment_mode__mixed",
            "usl_b2c.selection__b2c_order__fulfilment_mode__mixed",
            "usl_b2c.selection__product_template__b2c_fulfilment_mode__mixed",
        ],
    ),
    (
        "Order",
        "Commander",
        "Commande",
        "field_description",
        [
            "usl_b2c.field_b2c_accounting_link__order_id",
            "usl_b2c.field_b2c_fulfilment_event__order_id",
            "usl_b2c.field_b2c_order_line__order_id",
            "usl_b2c.field_b2c_order_source__order_id",
            "usl_b2c.field_b2c_payment_event__order_id",
        ],
    ),
    (
        "Provider",
        "Fournisseur",
        "Prestataire",
        "arch_db",
        [
            "usl_b2c.view_b2c_accounting_session_search",
            "usl_b2c.view_b2c_fulfilment_event_search",
            "usl_b2c.view_b2c_payment_event_search",
            "usl_b2c.view_b2c_product_alias_search",
        ],
    ),
    (
        "Revenue",
        "Revenus",
        "Chiffre d’affaires",
        "name",
        [
            "usl_b2c.selection__b2c_accounting_link__link_type__revenue",
        ],
    ),
    (
        "Revenue",
        "Revenus",
        "Chiffre d’affaires",
        "arch_db",
        [
            "usl_b2c.view_b2c_accounting_session_list",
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
