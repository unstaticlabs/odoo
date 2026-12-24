import json
import re
from pathlib import Path

from odoo.tests.common import TransactionCase, tagged
from odoo.tools import file_path
from odoo.tools.translate import code_translations


@tagged("post_install", "-at_install")
class TestFrenchMessages(TransactionCase):
    """A catalogue entry without its reference exists, but Odoo never loads it."""

    def test_messages_of_the_server_load_in_french(self):
        for module, source, expected in (
            ("usl_documents", "Failed", "Échec"),
            ("usl_documents", "Keep in Documents", "Conserver dans Documents"),
            (
                "usl_documents_accounting",
                "Bank statement %(period)s",
                "Relevé bancaire %(period)s",
            ),
            (
                "usl_documents",
                "This file stays on its record: Documents has no copy of it that you "
                "can attach again. Ask a Documents administrator.",
                "Ce fichier reste sur son enregistrement\u00a0: Documents n’en a aucune "
                "copie que vous pouvez joindre à nouveau. Adressez-vous à un "
                "administrateur de Documents.",
            ),
            (
                "usl_documents_accounting",
                "Documents does not follow this upload any more. Choose Retry "
                "Documents to send the official statement again.",
                "Documents ne suit plus cet envoi. Choisissez «\u00a0Réessayer dans "
                "Documents\u00a0» pour envoyer à nouveau le relevé officiel.",
            ),
            (
                "usl_docs",
                "The user guide is available to internal users only.",
                "Le guide d’utilisation est réservé aux utilisateurs internes.",
            ),
        ):
            with self.subTest(module=module, source=source):
                terms = code_translations.get_python_translations(module, "fr_FR")
                self.assertEqual(terms.get(source), expected)

    def test_every_message_in_the_browser_code_has_a_french_text(self):
        messages = code_translations.get_web_translations("usl_documents", "fr_FR")
        loaded = {item["id"] for item in messages["messages"] if item["string"]}
        for path in Path(file_path("usl_documents/static/src")).glob("*.js"):
            sources = re.findall(
                r'\b_t\(\s*("(?:[^"\\]|\\.)*")', path.read_text(encoding="utf-8"),
            )
            missing = {json.loads(source) for source in sources} - loaded
            self.assertFalse(missing, path.name)

    def test_messages_of_the_browser_load_in_french(self):
        for module, source, expected in (
            ("usl_documents", "Created", "Créé"),
            ("usl_documents", "Evidence files:", "Fichiers justificatifs\u00a0:"),
            ("usl_documents", "Unclassified", "Non classé"),
            ("usl_documents", "Not reported", "Non renseigné"),
            ("usl_documents", "Choose a date…", "Choisir une date…"),
            ("usl_documents", "Restore this document?", "Restaurer ce document ?"),
            ("usl_documents", "Restore as current", "Restaurer comme actuel"),
            ("usl_documents", "Unknown correspondent", "Correspondant inconnu"),
            ("usl_documents", "No date", "Sans date"),
            ("usl_documents", "Moved on", "Déplacé le"),
            ("usl_documents", "Review state", "Vérification"),
            ("usl_documents", "Linked record: %s", "Enregistrement lié : %s"),
            (
                "usl_documents",
                "The preview could not be displayed.",
                "L’aperçu n’a pas pu être affiché.",
            ),
            ("usl_docs", "Help", "Aide"),
        ):
            with self.subTest(module=module, source=source):
                messages = code_translations.get_web_translations(module, "fr_FR")
                terms = {item["id"]: item["string"] for item in messages["messages"]}
                self.assertEqual(terms.get(source), expected)

    def test_the_failure_label_of_each_record_is_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["usl_documents"], ["fr_FR"])
        for name in (
            "account_payment_form_documents",
            "hr_employee_form_documents",
            "hr_expense_view_form_documents",
            "project_project_form_documents",
            "project_task_form_documents",
            "res_company_form_documents",
            "res_partner_form_documents",
            "view_move_form_documents",
            "view_usl_document_intake_form",
        ):
            with self.subTest(view=name):
                view = self.env.ref(f"usl_documents.{name}")
                arch = view.with_context(lang="fr_FR").arch_db
                self.assertIn("Attention requise", arch)
                self.assertNotIn("Needs attention", arch)
