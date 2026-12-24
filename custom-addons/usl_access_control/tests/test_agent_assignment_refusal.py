"""A refused assignment says who or which rule is concerned, and the correction."""

from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged

from ..controllers.json2 import UslAgentJson2Controller


@tagged("post_install", "-at_install", "agent_assignment_refusal")
class TestAgentAssignmentRefusal(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.company_a, cls.company_b, cls.company_c = cls.env["res.company"].create(
            [{"name": f"[QA refusal] Company {name}"} for name in ("A", "B", "C")],
        )
        cls.group = cls.env.ref("project.group_project_user")
        # The owner reaches the three companies; the Agent only A and B.
        cls.owner = cls._create_user("Owner", cls.company_a | cls.company_b | cls.company_c)
        cls.colleague = cls._create_user("Colleague", cls.company_a)
        cls.other_call = cls._create_user("Other call", cls.company_b | cls.company_c)
        cls.outsider = cls._create_user("Outsider", cls.company_c)
        cls.agent = cls._create_agent()
        cls.project = cls.env["project.project"].create({
            "name": "[QA refusal] Project", "company_id": cls.company_a.id,
        })
        cls.task = cls.env["project.task"].create({
            "name": "[QA refusal] Task", "project_id": cls.project.id,
        })

    @classmethod
    def _create_user(cls, name, companies):
        user = cls.env["res.users"].with_context(
            no_reset_password=True, usl_governed_identity_provisioning=True,
        ).create({
            "name": f"[QA refusal] {name}", "login": f"qa.refusal.{name.lower().replace(' ', '.')}",
            "company_id": companies[0].id, "company_ids": [Command.set(companies.ids)],
            "group_ids": [Command.set(cls.group.ids)],
            "usl_identity_classification": "active",
        })
        user.partner_id.company_id = companies[0]
        return user

    @classmethod
    def _create_agent(cls):
        return cls.env["usl.agent"].with_user(cls.owner).create({
            "name": "[QA refusal] Agent", "purpose": "Assign tasks",
            "company_id": cls.company_a.id,
            "company_ids": [Command.set((cls.company_a | cls.company_b).ids)],
            "access_mode": "read_write", "delegated_group_ids": [Command.set(cls.group.ids)],
        })

    def _refusal(self, values, *, lang=None):
        agent = self.agent
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent, model_name="project.task", method_name="write", kwargs={},
        )
        context = UslAgentJson2Controller._agent_call_context(
            context={"allowed_company_ids": self.company_a.ids, "lang": lang},
            agent=agent, model_name="project.task", method_name="write", access=access,
        )
        self.env.flush_all()
        self.env.invalidate_all()
        # A request opens its first environment as the caller; a test as the
        # superuser, which would hide the access check of a relation.
        transaction = self.env.transaction
        previous = transaction.default_env
        transaction.default_env = self.env(user=agent.user_id)
        try:
            with self.assertRaises(AccessError) as refused, self.env.cr.savepoint():
                self.task.with_user(agent.user_id).with_context(context).write(values)
        finally:
            transaction.default_env = previous
        self.assertFalse(self.task.user_ids & (self.other_call | self.outsider))
        return str(refused.exception)

    def test_readable_user_is_named_with_the_company_to_add_to_the_call(self):
        message = self._refusal({"user_ids": [Command.set(self.other_call.ids)]})
        self.assertIn(self.other_call.name, message)
        self.assertIn(f"(res.users, ID {self.other_call.id})", message)
        self.assertIn(self.company_a.name, message)
        self.assertIn(self.company_b.name, message)
        self.assertIn("Add this company to the call", message)
        # The user also belongs to C, which the Agent may not know.
        self.assertNotIn(self.company_c.name, message)

    def test_unreadable_user_is_identified_only_by_the_id_the_caller_sent(self):
        message = self._refusal({"user_ids": [Command.link(self.outsider.id)]})
        self.assertIn(f"ID {self.outsider.id} (res.users)", message)
        self.assertIn("no company that this Agent may use", message)
        self.assertIn("The owner of the Agent or an administrator", message)
        self.assertIn(self.company_a.name, message)
        for private in (
            self.outsider.name, self.outsider.login, self.company_c.name, self.owner.name,
        ):
            self.assertNotIn(private, message)

    def test_developer_mode_does_not_give_the_name_either(self):
        # The native refusal lists record names in developer mode.
        users = type(self.env["res.users"])
        has_group = users.has_group

        def developer_mode(user, group):
            return group == "base.group_no_one" or has_group(user, group)

        with patch.object(users, "has_group", developer_mode):
            message = self._refusal({"user_ids": [Command.link(self.outsider.id)]})
        self.assertIn(f"ID {self.outsider.id}", message)
        self.assertNotIn(self.outsider.name, message)
        self.assertNotIn(self.company_c.name, message)

    def test_only_the_refused_users_are_listed(self):
        message = self._refusal({"user_ids": [Command.set(
            (self.colleague | self.other_call | self.outsider).ids,
        )]})
        self.assertNotIn(self.colleague.name, message)
        self.assertNotIn(f"ID {self.colleague.id} (", message)
        self.assertIn(f"ID {self.other_call.id})", message)
        self.assertIn(f"ID {self.outsider.id} (", message)

    def test_long_list_is_cut_and_counted(self):
        users = self.env["res.users"].union(
            *(self._create_user(f"Many {index}", self.company_c) for index in range(8)),
        )
        message = self._refusal({"user_ids": [Command.set(users.ids)]})
        self.assertEqual(message.count("(res.users)"), 6)
        self.assertIn("2 more", message)

    def test_refused_contact_is_explained(self):
        partner = self.env["res.partner"].create({
            "name": "[QA refusal] Private contact", "company_id": self.company_c.id,
        })
        contact = partner.with_user(self.agent.user_id).with_context(
            allowed_company_ids=self.company_a.ids,
        )
        with self.assertRaises(AccessError) as refused:
            contact.check_access("read")
        self.assertIn(f"ID {partner.id} (res.partner)", str(refused.exception))
        self.assertNotIn(partner.name, str(refused.exception))
        self.assertNotIn(self.company_c.name, str(refused.exception))
        partner.company_id = self.company_b
        self.env.invalidate_all()
        with self.assertRaises(AccessError) as refused:
            contact.check_access("read")
        self.assertIn(partner.name, str(refused.exception))
        self.assertIn(self.company_b.name, str(refused.exception))

    def test_french_message(self):
        message = self._refusal({"user_ids": [Command.link(self.outsider.id)]}, lang="fr_FR")
        self.assertIn(f"ID {self.outsider.id} (res.users)", message)
        self.assertIn("aucune société que cet agent peut utiliser", message)
        self.assertIn("Le propriétaire de l'agent ou un administrateur", message)
        self.assertNotIn(self.outsider.name, message)
        message = self._refusal({"user_ids": [Command.link(self.other_call.id)]}, lang="fr_FR")
        self.assertIn("Ajoutez cette société à l'appel", message)

    def test_the_stated_corrections_work(self):
        context = {"allowed_company_ids": self.company_a.ids}
        users = self.env["res.users"].with_user(self.agent.user_id).with_context(context)
        self.assertFalse(users.browse(self.other_call.id).has_access("read"))
        self.assertTrue(users.with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids,
        ).browse(self.other_call.id).has_access("read"))
        self.agent.with_user(self.owner).write({"company_ids": [Command.link(self.company_c.id)]})
        self.env.invalidate_all()
        self.assertTrue(users.with_context(
            allowed_company_ids=(self.company_a | self.company_c).ids,
        ).browse(self.outsider.id).has_access("read"))

    def test_the_refusal_leaves_no_readable_copy(self):
        users = self.env["res.users"].with_user(self.agent.user_id).with_context(
            allowed_company_ids=self.company_a.ids,
        )
        for user in (self.other_call, self.outsider):
            with self.assertRaises(AccessError):
                users.browse(user.id).check_access("read")
            with self.assertRaises(AccessError):
                users.browse(user.id).read(["name"])

    def test_human_keeps_the_native_message(self):
        portal = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "[QA refusal] Portal", "login": "qa.refusal.portal",
            "company_id": self.company_c.id, "company_ids": [Command.set(self.company_c.ids)],
            "group_ids": [Command.set(self.env.ref("base.group_portal").ids)],
        })
        with self.assertRaises(AccessError) as refused:
            portal.with_user(self.colleague).with_context(
                allowed_company_ids=self.company_a.ids,
            ).check_access("read")
        self.assertNotIn("Agent", str(refused.exception))
