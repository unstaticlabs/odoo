"""P4: the identity behind the entry point can only add a card to one board."""
import json
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessDenied, AccessError
from odoo.tests import TransactionCase, new_test_user, tagged

from .common import IntakeFixture, feedback
from odoo.addons.usl_gauges_feedback.models.receipt import Policy
from odoo.addons.usl_gauges_feedback.services import submission


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestServiceIdentity(IntakeFixture, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prepare_intake()
        cls.as_service = cls.env(user=cls.service.id, su=False)

    def test_nobody_can_sign_in_as_the_service(self):
        self.assertFalse(self.service.active)
        self.assertTrue(self.service.share)
        self.assertEqual(self.service.all_group_ids, self.env.ref("usl_gauges_feedback.group_intake"))
        with self.assertRaises(AccessDenied):
            self.env["res.users"].authenticate(
                {"type": "password", "login": self.service.login, "password": ""}, {"interactive": True})

    def test_it_creates_cards_only_on_the_board(self):
        Task = self.as_service["project.task"]
        card = Task.create({"name": "Allowed", "project_id": self.board.id, "stage_id": self.inbox.id})
        self.assertEqual(card.create_uid, self.service)
        for project in (self.other_board.id, False):
            with self.assertRaises(AccessError):
                Task.create({"name": "Refused", "project_id": project})

    def test_access_rules_stop_a_card_for_another_board(self):
        received = submission.parse(json.dumps(feedback()).encode())
        with self.assertRaises(AccessError):
            self.env["usl.gauges.feedback.receipt"]._create_card(
                received, "account", None, Policy(self.other_board.id, 3, 10, 50))
        self.assertFalse(self.other_board.task_ids)

    def test_it_reads_only_its_own_cards_and_changes_none(self):
        foreign = self.env["project.task"].create({"name": "Foreign", "project_id": self.board.id})
        own = self.as_service["project.task"].create({"name": "Own", "project_id": self.board.id, "stage_id": self.inbox.id})
        self.assertEqual(self.as_service["project.task"].search([]), own)
        with self.assertRaises(AccessError):
            foreign.with_env(self.as_service).read(["name"])
        for change in (lambda: own.with_env(self.as_service).write({"name": "x"}), own.with_env(self.as_service).unlink):
            with self.assertRaises(AccessError):
                change()

    def test_it_reaches_nothing_else(self):
        for name in ("res.partner", "res.users", "res.company", "ir.attachment", "ir.config_parameter", "mail.message",
                     "usl.gauges.feedback.receipt", "usl.gauges.feedback.usage", "usl.gauges.feedback.day",
                     "account.move", "hr.employee", "res.partner.bank"):
            if name not in self.env:
                continue
            model = self.as_service[name]
            for operation in ("read", "write", "create", "unlink"):
                with self.subTest(f"{name} {operation}"):
                    self.assertFalse(model.has_access(operation))
            with self.subTest(name), self.assertRaises(AccessError):
                model.create({})

    def test_employees_cannot_read_or_forge_the_register(self):
        employee = new_test_user(self.env, "gauges.reader", groups="base.group_user,project.group_project_manager")
        for name in ("usl.gauges.feedback.receipt", "usl.gauges.feedback.usage", "usl.gauges.feedback.day"):
            with self.subTest(name), self.assertRaises(AccessError):
                self.env[name].with_user(employee).search([])
        with self.assertRaises(AccessError):
            self.other_board.with_user(employee).write({"usl_gauges_feedback_board": True})

    def test_account_counters_disappear(self):
        Usage = self.env["usl.gauges.feedback.usage"]
        old, recent = Usage.create([{"account_key": "old"}, {"account_key": "recent"}])
        self.env.cr.execute("UPDATE usl_gauges_feedback_usage SET create_date = %s WHERE id = %s",
                            [fields.Datetime.now() - timedelta(hours=25), old.id])
        self.env.invalidate_all()
        Usage._gc_usage()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
