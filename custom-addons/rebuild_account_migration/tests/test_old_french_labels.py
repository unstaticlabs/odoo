from pathlib import Path
from runpy import run_path

from odoo.tests import TransactionCase, tagged

LANG = "fr_FR"


@tagged("post_install", "-at_install")
class TestOldFrenchLabels(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang(LANG)
        cls.migration = run_path(
            Path(__file__).parents[1]
            / "migrations"
            / "saas~19.3.1.13.60"
            / "post-old-french-labels.py",
        )
        cls.labels = [
            (cls.env.ref(xmlid), field_name, source, old, new)
            for source, old, new, field_name, xmlids in cls.migration["LABELS"]
            for xmlid in xmlids
        ]

    def _deliver(self, record, field_name, source, value):
        by_term = callable(record._fields[field_name].translate)
        record.update_field_translations(
            field_name, {LANG: {source: value} if by_term else value},
        )

    def _shown(self, record, field_name, source):
        translations, _context = record.get_field_translations(field_name, [LANG])
        return {t["value"] for t in translations if t["source"] == source}

    def _migrate(self):
        self.env.flush_all()
        self.migration["migrate"](self.env.cr, None)
        self.env.invalidate_all()

    def test_old_delivered_text_is_replaced_once(self):
        for record, field_name, source, old, _new in self.labels:
            self._deliver(record, field_name, source, old)
        self._migrate()
        for record, field_name, source, _old, new in self.labels:
            with self.subTest(source=source, record=record):
                self.assertEqual(self._shown(record, field_name, source), {new})
        stored = [record.get_field_translations(name) for record, name, *_rest in self.labels]
        self._migrate()
        self.assertEqual(
            [record.get_field_translations(name) for record, name, *_rest in self.labels],
            stored,
            "a second run must change nothing",
        )

    def test_text_changed_by_a_person_is_kept(self):
        for record, field_name, source, _old, _new in self.labels:
            self._deliver(record, field_name, source, "Texte choisi")
        self._migrate()
        for record, field_name, source, _old, _new in self.labels:
            with self.subTest(source=source, record=record):
                self.assertEqual(self._shown(record, field_name, source), {"Texte choisi"})
