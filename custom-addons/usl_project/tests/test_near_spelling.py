from pathlib import Path
from runpy import run_path
from unittest.mock import patch

from odoo.modules.db import has_trigram
from odoo.tests import TransactionCase, tagged

SCRIPTS = Path(__file__).parents[1] / "migrations" / "saas~19.3.1.0.28"


@tagged("usl_project", "post_install", "-at_install")
class TestNearSpelling(TransactionCase):
    def indexes(self):
        self.env.cr.execute("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema AND indexdef LIKE '%gin_trgm_ops%'")
        return {name for (name,) in self.env.cr.fetchall()}

    def test_a_database_without_the_extension_gets_it_and_its_indexes(self):
        # Those of the fields. A few models build others when their module is loaded.
        native = {name for name in self.indexes() if name.endswith("_index")}
        self.assertTrue(native)
        self.env.cr.execute("DROP EXTENSION pg_trgm CASCADE")
        self.assertFalse(has_trigram(self.env.cr) or self.indexes())
        with patch.object(self.env.registry, "has_trigram", False):
            run_path(SCRIPTS / "pre-near-spelling.py")["migrate"](self.env.cr, "saas~19.3.1.0.27")
            self.assertTrue(self.env.registry.has_trigram)
            # What the modules do when they are loaded.
            self.env["project.task"].init()
            run_path(SCRIPTS / "end-near-spelling.py")["migrate"](self.env.cr, "saas~19.3.1.0.27")
        self.assertGreaterEqual(self.indexes(), native | {"usl_task_search_fragment_title_idx", "usl_task_search_fragment_substring_idx"})
        self.env.cr.execute("SELECT strict_word_similarity('emaillge', 'emaillage') > 0.45")
        self.assertTrue(self.env.cr.fetchone()[0])
