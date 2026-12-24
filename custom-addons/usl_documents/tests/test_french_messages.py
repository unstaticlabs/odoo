from odoo.tests.common import TransactionCase, tagged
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
                "usl_docs",
                "The user guide is available to internal users only.",
                "Le guide d’utilisation est réservé aux utilisateurs internes.",
            ),
        ):
            with self.subTest(module=module, source=source):
                terms = code_translations.get_python_translations(module, "fr_FR")
                self.assertEqual(terms.get(source), expected)

    def test_messages_of_the_browser_load_in_french(self):
        for module, source, expected in (
            ("usl_documents", "Created", "Créé"),
            ("usl_documents", "Unclassified", "Non classé"),
            ("usl_documents", "Not reported", "Non renseigné"),
            ("usl_documents", "Choose a date…", "Choisir une date…"),
            ("usl_docs", "Help", "Aide"),
        ):
            with self.subTest(module=module, source=source):
                messages = code_translations.get_web_translations(module, "fr_FR")
                terms = {item["id"]: item["string"] for item in messages["messages"]}
                self.assertEqual(terms.get(source), expected)
