"""Replace the French labels that this module delivered with a wrong text.

An ordinary update adds an absent French text and keeps a present one. A label
that is not exactly the old delivered text was changed by a person: keep it.
"""

from odoo import SUPERUSER_ID, api

LANG = "fr_FR"
# (English text, old French text, new French text, field, records)
LABELS = [
    (
        "Complete",
        "Terminer",
        "Terminé",
        "name",
        [
            "rebuild_account_migration.selection__hr_expense__rebuild_next_step__done",
        ],
    ),
    (
        "Confirm exceptional direction",
        "Confirmer la direction exceptionnelle",
        "Confirmer le sens exceptionnel",
        "arch_db",
        [
            "rebuild_account_migration.view_move_form_entry_direction_guard",
        ],
    ),
    (
        "Decision Summary",
        "synthèse de la décision",
        "Synthèse de la décision",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_account_assurance_decision__decision_summary",
            "rebuild_account_migration.field_rebuild_account_closing_snapshot__decision_summary",
        ],
    ),
    (
        "Dividends / RCM",
        "Dividendes / MRC",
        "Dividendes / RCM",
        "name",
        [
            "rebuild_account_migration.selection__rebuild_account_declaration_rule__category__dividend",
        ],
    ),
    (
        "Fill Missing Rates",
        "Remplir les tarifs manquants",
        "Compléter les taux manquants",
        "arch_db",
        [
            "rebuild_account_migration.view_rebuild_currency_rate_update_wizard_form",
        ],
    ),
    (
        "Four IS Instalments",
        "Quatre versements IS",
        "Quatre acomptes d’IS",
        "name",
        [
            "rebuild_account_migration.selection__rebuild_account_declaration_rule__cadence__is_instalments",
        ],
    ),
    (
        "IS instalments already paid",
        "IS acomptes déjà payés",
        "Acomptes IS déjà payés",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_account_overview__cash_projection_tax_prepayment_amount",
        ],
    ),
    (
        "Instalment Number",
        "Numéro de versement",
        "Numéro d’acompte",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_account_declaration__instalment_number",
        ],
    ),
    (
        "Progress",
        "En cours",
        "Avancement",
        "arch_db",
        [
            "rebuild_account_migration.view_rebuild_account_deferral_form",
        ],
    ),
    (
        "Provider",
        "Fournisseur",
        "Prestataire",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_currency_rate_update_wizard__provider",
        ],
    ),
    (
        "Readiness Summary",
        "synthèse de l'état de préparation",
        "Synthèse de l’état de préparation",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_account_closing_period__readiness_summary",
        ],
    ),
    (
        "Select a matched journal item and use Action → Unreconcile to undo its full or partial reconciliation.",
        "Sélectionnez un lignes d’écriture correspondant et utilisez Action → Annuler le rapprochement pour annuler son rapprochement complet ou partiel.",
        "Sélectionnez une ligne comptable lettrée, puis utilisez Action → Annuler le lettrage pour annuler son lettrage complet ou partiel.",
        "help",
        [
            "rebuild_account_migration.action_rebuild_account_matched_items",
        ],
    ),
    (
        "Technical Summary",
        "synthèse technique",
        "Synthèse technique",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_account_closing_control_definition__technical_summary",
            "rebuild_account_migration.field_rebuild_account_configurable_definition_mixin__technical_summary",
            "rebuild_account_migration.field_rebuild_account_declaration_rule__technical_summary",
            "rebuild_account_migration.field_rebuild_account_report_definition__technical_summary",
        ],
    ),
    (
        "USL Accounting Closing Workspace",
        "espaces de clôture comptable USL",
        "Espace de clôture comptable USL",
        "name",
        [
            "rebuild_account_migration.model_rebuild_account_closing_period",
        ],
    ),
    (
        "Validation Summary",
        "synthèse de validation",
        "Synthèse de validation",
        "field_description",
        [
            "rebuild_account_migration.field_rebuild_account_declaration__validation_summary",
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
