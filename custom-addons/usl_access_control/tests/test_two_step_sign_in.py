from odoo import Command
from odoo.tests import tagged

from odoo.addons.usl_pocketid.tests.test_two_step_sign_in import TwoStepSignInCommon


@tagged("post_install", "-at_install")
class TestAgentTwoStepSignIn(TwoStepSignInCommon):
    """The Agent flag is part of the account of the first step."""

    def test_account_that_becomes_an_agent(self):
        agent_group = self.env.ref("usl_access_control.group_ai_agent")
        for step in ("code", "trusted device"):
            with self.subTest(step=step):
                self._first_step()
                page = self._second_step()
                self.user.sudo().write({"group_ids": [Command.link(agent_group.id)]})
                self.env.flush_all()
                self.assertTrue(self.user.usl_is_ai_agent)
                if step == "code":
                    response = self._submit_code(page)
                else:
                    self._trust_this_browser()
                    response = self.url_open("/web/login/totp", allow_redirects=False)
                self.assertStartsAgain(response)
            self.user.sudo().write({"group_ids": [Command.unlink(agent_group.id)]})
            self.env.flush_all()
