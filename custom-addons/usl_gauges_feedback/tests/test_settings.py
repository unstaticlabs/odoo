"""P1: a person opens the entry point, with complete settings."""
from odoo.exceptions import ValidationError
from odoo.modules.module import get_module_path
from odoo.tests import TransactionCase, tagged

from .common import IntakeFixture
from odoo.addons.usl_gauges_feedback.models.intake_settings import ENABLED_KEY


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestSettings(IntakeFixture, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prepare_intake()

    def save(self, **values):
        self.env["res.config.settings"].create(values).set_values()

    def test_the_settings_choose_the_only_board(self):
        self.save(gauges_feedback_board_id=self.other_board.id, gauges_feedback_total_day=7)
        self.assertTrue(self.other_board.usl_gauges_feedback_board)
        self.assertFalse(self.board.usl_gauges_feedback_board)
        policy = self.env["usl.gauges.feedback.receipt"]._policy()
        self.assertEqual((policy.project_id, policy.total_day), (self.other_board.id, 7))
        self.assertEqual(self.env["res.config.settings"].create({}).gauges_feedback_board_id, self.other_board)

    def test_it_cannot_open_without_a_board_or_a_firebase_project(self):
        for values in ({"gauges_feedback_board_id": False}, {"gauges_feedback_firebase_project": False},
                       {"gauges_feedback_firebase_project": "Not A Project"}):
            with self.subTest(values), self.assertRaises(ValidationError):
                self.save(gauges_feedback_enabled=True, **values)

    def test_caps_are_positive(self):
        for name in ("gauges_feedback_account_hour", "gauges_feedback_account_day", "gauges_feedback_total_day"):
            for value in (0, -1):
                with self.subTest(name), self.assertRaises(ValidationError):
                    self.save(**{name: value})

    def test_a_board_of_a_company_the_service_cannot_reach_is_refused(self):
        company = self.env["res.company"].create({"name": "Synthetic other company"})
        self.other_board.company_id = company
        with self.assertRaises(ValidationError):
            self.save(gauges_feedback_board_id=self.other_board.id)

    def test_a_copy_of_production_starts_closed(self):
        with open(get_module_path("usl_gauges_feedback") + "/data/neutralize.sql", encoding="utf-8") as script:
            self.env.cr.execute(script.read())
        self.env.registry.clear_cache("stable")
        self.assertFalse(self.parameters.get_bool(ENABLED_KEY))
        self.assertFalse(self.env["usl.gauges.feedback.receipt"]._policy())
