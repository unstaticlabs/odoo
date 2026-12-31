"""P1: a person opens the entry point, with complete settings."""
from odoo.exceptions import AccessError, ValidationError
from odoo.modules.module import get_module_path
from odoo.tests import TransactionCase, new_test_user, tagged

from .common import IntakeFixture
from odoo.addons.usl_gauges_feedback.models.intake_settings import ENABLED_KEY, service_identity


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

    def test_only_the_opening_creates_the_service_identity(self):
        self.service.unlink()
        users = self.env["res.users"].with_context(active_test=False)
        before = users.search([])
        receipt = self.env["usl.gauges.feedback.receipt"]
        self.assertFalse(receipt._policy())
        self.save(gauges_feedback_enabled=False)
        self.assertEqual(users.search([]), before)
        self.save(gauges_feedback_enabled=True)
        service = service_identity(self.env)
        self.assertEqual(users.search([]) - before, service)
        self.assertFalse(service.active)
        self.assertEqual(service.company_ids, self.env.ref("base.main_company"))
        self.assertEqual(service.all_group_ids, self.env.ref("usl_gauges_feedback.group_intake"))
        self.assertTrue(receipt._policy())
        self.save(gauges_feedback_enabled=False)
        self.save(gauges_feedback_enabled=True)
        self.assertEqual(users.search([]) - before, service)

    def test_the_opening_needs_the_irreversible_actions_right(self):
        capability = self.env.ref("usl_access_control.group_irreversible_actions", raise_if_not_found=False)
        if not capability:
            self.skipTest("usl_access_control is not installed")
        self.service.unlink()
        administrator = new_test_user(
            self.env, "gauges.administrator", groups="base.group_system,project.group_project_manager")
        Settings = self.env["res.config.settings"].with_user(administrator)
        with self.assertRaises(AccessError):
            Settings.create({"gauges_feedback_enabled": True}).set_values()
        self.assertFalse(service_identity(self.env))
        administrator.group_ids += capability
        Settings.create({"gauges_feedback_enabled": True}).set_values()
        service = service_identity(self.env)
        self.assertTrue(service)
        self.assertFalse(service.active)
        self.assertTrue(self.env["usl.gauges.feedback.receipt"]._policy())
        # The product protects each stored setting, so the closing needs the right too.
        administrator.group_ids -= capability
        with self.assertRaises(AccessError):
            Settings.create({"gauges_feedback_enabled": False}).set_values()

    def test_an_upgrade_keeps_the_service_identity(self):
        record = self.env["ir.model.data"].search([("module", "=", "usl_gauges_feedback"), ("name", "=", "user_intake")])
        self.assertEqual(record.res_id, self.service.id)
        self.assertTrue(record.noupdate)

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
