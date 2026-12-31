"""P12 and P8 under real concurrency: separate PostgreSQL transactions that commit.

The shared cursor of the test framework cannot show a race, so these tests use
real cursors on synthetic records and remove them at the end.
"""
import json
import threading
from unittest.mock import patch

from odoo import SUPERUSER_ID, Command, api
from odoo.http.retrying import retrying
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import release_test_lock

from .common import feedback
from odoo.addons.usl_gauges_feedback.models.intake_settings import _create_service_identity, service_identity
from odoo.addons.usl_gauges_feedback.models.receipt import Policy
from odoo.addons.usl_gauges_feedback.services import submission

CONTEXT = {"tracking_disable": True, "mail_create_nolog": True}


@tagged("post_install", "-at_install", "usl_gauges_feedback")
class TestReceiptRace(TransactionCase):
    def setUp(self):
        super().setUp()
        with self.registry._db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, CONTEXT)
            board = env["project.project"].create({
                "name": "[QA] Gauges race", "company_id": False, "user_id": False,
                "type_ids": [Command.create({"name": "[QA] Race inbox"})],
            })
            # The unique index allows one board; restore any configured one later.
            self.previous = env["project.project"].search([("usl_gauges_feedback_board", "=", True)]).ids
            env["project.project"].browse(self.previous).usl_gauges_feedback_board = False
            env.flush_all()
            board.usl_gauges_feedback_board = True
            self.board_id = board.id
            self.new_service_id = False
            if not service_identity(env):
                self.new_service_id = _create_service_identity(env).id
            self.stage_ids = board.type_ids.ids
            env.flush_all()
            cr.commit()
        self.references = []
        self.addCleanup(self._remove_fixture)

    def _remove_fixture(self):
        with self.registry._db.cursor() as cr:
            env = api.Environment(cr, SUPERUSER_ID, CONTEXT)
            board = env["project.project"].browse(self.board_id)
            env["project.task"].search([("project_id", "=", board.id)]).unlink()
            board.unlink()
            env["project.task.type"].browse(self.stage_ids).exists().unlink()
            env["usl.gauges.feedback.receipt"].search([("reference", "in", self.references)]).unlink()
            env["usl.gauges.feedback.usage"].search([]).unlink()
            env["usl.gauges.feedback.day"].search([]).unlink()
            service = env["res.users"].browse(self.new_service_id or [])
            partner = service.partner_id
            service.unlink()
            partner.unlink()
            env.flush_all()
            env["project.project"].browse(self.previous).usl_gauges_feedback_board = True
            env.flush_all()
            cr.commit()

    def _race(self, bodies, account_hour=100, total_day=100, fail_first=False):
        """Run every body at the same instant, each in its own transaction."""
        self.references += [body["reference"] for body in bodies]
        policy = Policy(self.board_id, account_hour, 100, total_day)
        gate = threading.Barrier(len(bodies))
        answers, tries = [None] * len(bodies), []

        def attempt(position, body):
            with self.registry._db.cursor() as cr:
                env = api.Environment(cr, SUPERUSER_ID, {})
                first = [True]

                def receive():
                    tries.append(position)
                    # Take the snapshot first, so that no request can see another one.
                    env["usl.gauges.feedback.receipt"].search_count([])
                    if first.pop() if first else False:
                        gate.wait(10)
                    status = env["usl.gauges.feedback.receipt"]._receive(
                        submission.parse(json.dumps(body).encode()), "race-account", policy)
                    if fail_first and position == 0:
                        raise RuntimeError("stop before the commit")
                    return status

                try:
                    answers[position] = retrying(receive, env)
                except RuntimeError as error:
                    cr.rollback()
                    answers[position] = str(error)

        with self.enter_registry_test_mode(), release_test_lock(), patch("odoo.http.retrying.time.sleep"):
            threads = [threading.Thread(target=attempt, args=item, daemon=True) for item in enumerate(bodies)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(15)
        with self.registry._db.cursor() as cr:
            cr.execute("SELECT count(*) FROM project_task WHERE project_id = %s", [self.board_id])
            return answers, cr.fetchone()[0], tries

    def test_two_identical_requests_at_once_make_one_card(self):
        body = feedback()
        answers, cards, tries = self._race([body, body])
        self.assertEqual(sorted(answers), ["created", "duplicate"])
        self.assertEqual(cards, 1)
        self.assertGreater(len(tries), 2, "The two transactions did not meet")

    def test_the_second_makes_the_card_when_the_first_fails(self):
        body = feedback()
        answers, cards, _tries = self._race([body, body], fail_first=True)
        self.assertEqual(answers[1], "created")
        self.assertEqual(cards, 1)

    def test_the_caps_hold_at_the_same_instant(self):
        answers, cards, _tries = self._race([feedback(), feedback(), feedback()], total_day=1)
        self.assertEqual(sorted(answers), ["created", "too_many", "too_many"])
        self.assertEqual(cards, 1)
        answers, _cards, _tries = self._race([feedback(), feedback()], account_hour=2)
        self.assertEqual(sorted(answers), ["created", "too_many"])
