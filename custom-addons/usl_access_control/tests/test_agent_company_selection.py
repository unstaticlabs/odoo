"""A new Agent receives exactly the companies the person selected."""

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install", "agent_company_selection")
class TestAgentCompanySelection(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a, cls.company_b, cls.company_c, cls.foreign_company = cls.env[
            "res.company"
        ].create([{"name": f"[QA company choice] {name}"} for name in ("A", "B", "C", "Foreign")])
        cls.owned = cls.company_a | cls.company_b | cls.company_c
        cls.owner = cls._create_user("owner", cls.owned)
        cls.admin = cls._create_user(
            "admin", cls.owned | cls.foreign_company, cls.env.ref("base.group_system"),
        )

    @classmethod
    def _create_user(cls, login, companies, group=None):
        return cls.env["res.users"].with_context(
            no_reset_password=True, usl_governed_identity_provisioning=True,
        ).create({
            "name": f"[QA company choice] {login}", "login": f"qa.company.choice.{login}",
            "company_id": companies[0].id, "company_ids": [Command.set(companies.ids)],
            "group_ids": [Command.set((group or cls.env.ref("base.group_user")).ids)],
            "usl_identity_classification": "active",
        })

    def _create_agent(self, user=None, **values):
        return self.env["usl.agent"].with_user(user or self.owner).with_context(
            allowed_company_ids=self.owned.ids,
        ).create({"name": "[QA company choice] Agent", "purpose": "Company choice", **values})

    def _assert_companies(self, agent, companies):
        # The backing user is the identity that access rules evaluate.
        self.assertEqual(agent.company_ids, companies)
        self.assertEqual(agent.user_id.sudo().company_ids, companies)

    def test_linked_companies_are_the_exact_selection(self):
        # The web form sends one link command for each selected company.
        for companies in (self.company_b, self.company_a | self.company_c, self.owned):
            with self.subTest(companies=companies.mapped("name")):
                agent = self._create_agent(
                    company_id=companies[0].id,
                    company_ids=[Command.link(company.id) for company in companies],
                )
                self._assert_companies(agent, companies)

    def test_set_companies_are_the_exact_selection(self):
        agent = self._create_agent(
            company_id=self.company_b.id, company_ids=[Command.set(self.company_b.ids)],
        )
        self._assert_companies(agent, self.company_b)

    def test_removed_companies_are_not_granted(self):
        agent = self._create_agent(
            company_id=self.company_a.id,
            company_ids=[
                Command.link(self.company_a.id),
                Command.link(self.company_b.id),
                Command.unlink(self.company_b.id),
            ],
        )
        self._assert_companies(agent, self.company_a)

    def test_omitted_companies_keep_the_owner_default(self):
        self._assert_companies(self._create_agent(), self.owned)

    def test_an_explicit_empty_selection_grants_nothing(self):
        for commands in ([], False, [Command.clear()], [Command.set([])]):
            with self.subTest(commands=commands), self.assertRaises(ValidationError):
                self._create_agent(company_id=self.company_a.id, company_ids=commands)

    def test_selection_never_exceeds_the_owner(self):
        for user in (self.owner, self.admin):
            for command in (
                Command.link(self.foreign_company.id),
                Command.set((self.company_a | self.foreign_company).ids),
            ):
                with (
                    self.subTest(user=user.login, command=command),
                    self.assertRaises(ValidationError),
                ):
                    self._create_agent(
                        user, owner_id=self.owner.id, company_id=self.company_a.id,
                        company_ids=[Command.link(self.company_a.id), command],
                    )

    def test_administrator_selects_a_subset_for_another_owner(self):
        agent = self._create_agent(
            self.admin, owner_id=self.owner.id, company_id=self.company_c.id,
            company_ids=[Command.link(self.company_c.id)],
        )
        self.assertEqual(agent.owner_id, self.owner)
        self._assert_companies(agent, self.company_c)

    def test_batch_creation_keeps_each_selection(self):
        agents = self.env["usl.agent"].with_user(self.owner).create([
            {
                "name": company.name, "purpose": "Company choice", "company_id": company.id,
                "company_ids": [Command.link(company.id)],
            }
            for company in self.company_a | self.company_b
        ])
        self._assert_companies(agents[0], self.company_a)
        self._assert_companies(agents[1], self.company_b)

    def test_form_keeps_the_single_selected_company(self):
        form = Form(self.env["usl.agent"].with_user(self.owner).with_context(
            allowed_company_ids=self.owned.ids,
        ))
        form.name = "[QA company choice] Form"
        form.purpose = "Company choice"
        self.assertEqual(form.company_id, self.company_a)
        form.company_ids.remove(id=self.company_a.id)
        form.company_ids.remove(id=self.company_c.id)
        # The default company follows, so that the form can be saved.
        self.assertEqual(form.company_id, self.company_b)
        agent = form.save()
        self._assert_companies(agent, self.company_b)
        self.assertEqual(agent.company_id, self.company_b)

    def test_edit_still_adds_and_removes_one_company(self):
        agent = self._create_agent(
            company_id=self.company_a.id, company_ids=[Command.set(self.company_a.ids)],
        )
        agent.write({"company_ids": [Command.link(self.company_b.id)]})
        self._assert_companies(agent, self.company_a | self.company_b)
        agent.write({"company_ids": [Command.unlink(self.company_b.id)]})
        self._assert_companies(agent, self.company_a)
