"""Native owner rules keep their identity through SQL and record access paths."""

import itertools
import json
import logging
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.fields import Domain
from odoo.tests import HttpCase, tagged
from odoo.tools import SQL

from ..controllers.json2 import UslAgentJson2Controller
from ..models.agent_credential import UslAgentKeyWizard


_logger = logging.getLogger(__name__)


@tagged("post_install", "-at_install", "usl_delegated_owner_domains")
class TestDelegatedOwnerDomains(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env["res.company"].create({"name": "[QA owner domains] Other"})
        cls.owner = cls.env["res.users"].with_context(
            no_reset_password=True, usl_governed_identity_provisioning=True,
        ).create({
            "name": "[QA owner domains] Owner", "login": "qa.owner.domains",
            "email": "qa.owner.domains@example.test", "company_id": cls.company.id,
            "company_ids": [Command.set((cls.company | cls.other_company).ids)],
            "group_ids": [Command.set(cls.env.ref("project.group_project_user").ids)],
            "usl_identity_classification": "active",
        })
        cls.agent = cls.env["usl.agent"].with_user(cls.owner).create({
            "name": "[QA owner domains] Reader", "purpose": "Read on native owner authority",
            "company_id": cls.company.id, "company_ids": [Command.set(cls.company.ids)],
        })
        cls.agent_user = cls.agent.user_id
        cls.department = cls.env["hr.department"].create({"name": "[QA owner domains] Parent"})
        cls.child = cls.env["hr.department"].create({
            "name": "[QA owner domains] Child", "parent_id": cls.department.id,
        })
        cls.outside_department = cls.env["hr.department"].create({"name": "[QA owner domains] Outside"})
        cls.employees = cls.env["hr.employee"].create([
            {"name": "[QA owner domains] Personal", "user_id": cls.owner.id,
             "company_id": cls.company.id, "department_id": cls.department.id},
            {"name": "[QA owner domains] Subordinate", "company_id": cls.company.id,
             "department_id": cls.child.id},
            {"name": "[QA owner domains] Outside", "company_id": cls.company.id,
             "department_id": cls.outside_department.id},
        ])
        cls.skill_type = cls.env["hr.skill.type"].create({"name": "[QA owner domains] Type"})
        cls.skill = cls.env["hr.skill"].create({"name": "[QA owner domains] Skill", "skill_type_id": cls.skill_type.id})
        cls.level = cls.env["hr.skill.level"].create({
            "name": "[QA owner domains] Level", "skill_type_id": cls.skill_type.id, "level_progress": 50,
        })
        cls._add_skills(cls.employees)
        cls.project = cls.env["project.project"].create({
            "name": "[QA owner domains] Visible", "privacy_visibility": "followers",
            "company_id": cls.company.id,
        })
        cls.hidden_project = cls.env["project.project"].create({
            "name": "[QA owner domains] Private", "privacy_visibility": "followers",
            "company_id": cls.company.id,
        })
        cls.project.message_subscribe(partner_ids=cls.owner.partner_id.ids)
        cls.tasks = cls.env["project.task"].create([
            {"name": f"[QA owner domains] Task {i}", "project_id": cls.project.id}
            for i in range(12)
        ])
        cls.hidden_task = cls.env["project.task"].create({
            "name": "[QA owner domains] Private task", "project_id": cls.hidden_project.id,
        })
        cls.env.flush_all()

    @classmethod
    def _add_skills(cls, employees):
        return cls.env["hr.employee.skill"].create([
            {"employee_id": employee.id, "skill_type_id": cls.skill_type.id,
             "skill_id": cls.skill.id, "skill_level_id": cls.level.id}
            for employee in employees
        ])

    def _report(self, user=None, companies=None):
        return self.env["hr.employee.skill.report"].with_user(user or self.agent_user).with_context(
            allowed_company_ids=(companies or self.company).ids,
        )

    def _counts(self, model, employees=None):
        domain = [("employee_id", "in", (employees or self.employees).ids)]
        groups = model.formatted_read_grouping_sets(domain, [[]], ["__count"])
        return model.search_count(domain), groups[0][0]["__count"]

    def _writer(self):
        agent = self.env["usl.agent"].with_user(self.owner).create({
            "name": "[QA owner domains] Writer", "purpose": "Native operation tests",
            "company_id": self.company.id, "company_ids": [Command.set(self.company.ids)],
            "access_mode": "read_write",
            "delegated_group_ids": [Command.set(self.env.ref("project.group_project_user").ids)],
        })
        return agent, agent.user_id

    def _scope(self, agent, operation):
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent, model_name="project.task", method_name=operation, kwargs={},
        )
        return UslAgentJson2Controller._agent_call_context(
            context={}, agent=agent, model_name="project.task", method_name=operation, access=access,
        )

    def _key(self, agent=None):
        wizard = self.env["usl.agent.key.wizard"].with_user(self.owner).create({
            "agent_id": (agent or self.agent).id, "name": "[QA owner domains] Fresh HTTP",
        })
        return UslAgentKeyWizard.action_generate.__wrapped__(wizard)["context"]["default_key"]

    def _call(self, key, method, *, model="hr.employee.skill.report", **kwargs):
        return self.url_open(
            f"/json/2/{model}/{method}", data=json.dumps(kwargs),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                     "X-Odoo-Database": self.env.cr.dbname},
        )

    def test_personal_stage_structured_read_matches_native_owner_visibility(self):
        model = "project.task.stage.personal"
        task = self.env["project.task"].create({
            "name": "[QA] Personal stage lookup",
            "user_ids": [Command.set((self.owner | self.env.user).ids)],
        })
        self.env.flush_all()
        self.env.cr.precommit.run()
        stages = self.env[model].search([("task_id", "=", task.id)])
        personal = stages.filtered(lambda row: row.user_id == self.owner)
        unrelated = stages.filtered(lambda row: row.user_id == self.env.user)
        self.assertEqual((len(personal), len(unrelated)), (1, 1))
        domain = [("id", "in", (personal | unrelated).ids)]
        expected = self.env[model].with_user(self.owner).search(domain)
        self.assertEqual(expected, personal.with_user(self.owner))
        writer, _ = self._writer()
        for agent in (self.agent, writer):
            with self.subTest(agent=agent.name):
                key = self._key(agent)
                response = self._call(
                    key, "web_search_read", model=model, domain=domain,
                    specification={"id": {}}, limit=5,
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"length": 1, "records": [{"id": personal.id}]})

    def test_personal_native_search_group_and_record_access(self):
        self.assertFalse(self.owner.has_group("hr.group_hr_user"))
        self.assertEqual(self._counts(self._report(self.owner)), (1, 1))
        self.assertEqual(self._counts(self._report()), (1, 1))
        personal = self._report(self.owner).search([("employee_id", "=", self.employees[0].id)])
        self.assertTrue(personal.with_user(self.agent_user).has_access("read"))
        self.assertEqual(personal.with_user(self.agent_user).read(["employee_id"])[0]["employee_id"][0], self.employees[0].id)
        self.assertEqual(self._counts(self._report()), (1, 1))
        self.assertEqual(self._report().search_count([("id", "=", 0)]), 0)

    def test_native_manager_hierarchy_and_current_reduction(self):
        self.department.manager_id = self.employees[0]
        self.env.flush_all()
        self.assertEqual(self._counts(self._report(self.owner)), (2, 2))
        self.assertEqual(self._counts(self._report()), (2, 2))
        self.department.manager_id = False
        self.env.flush_all()
        self.assertEqual(self._counts(self._report()), (1, 1))

    def test_nested_computed_rule_and_explicit_caller_identity(self):
        self.employees[1].parent_id = self.employees[0]
        self.env.flush_all()

        def nested_rule(records, operator, value):
            return Domain("employee_id.user_id", "=", records.env.uid) | Domain(
                "employee_id", "any", Domain("is_subordinate", "=", True),
            )

        # Test-only outer adaptation around the real native subordinate search.
        with patch.object(type(self._report()), "_search_has_department_manager_access", nested_rule):
            self.assertEqual(self._counts(self._report(self.owner)), (2, 2))
            self.assertEqual(self._counts(self._report()), (2, 2))
        # Explicit caller predicates retain their own native identity contract.
        self.department.manager_id = self.employees[0]
        self.env.flush_all()
        explicit = [("employee_id.is_subordinate", "=", True)]
        self.assertEqual(self._report(self.owner).search_count(explicit), 1)
        self.assertEqual(self._report().search_count(explicit), 0)

    def test_separate_native_hr_user_read_all(self):
        self.owner.group_ids = [Command.link(self.env.ref("hr.group_hr_user").id)]
        self.agent.with_user(self.owner).action_grant_all_read()
        self.assertEqual(self._counts(self._report(self.owner)), (3, 3))
        self.assertEqual(self._counts(self._report()), (3, 3))

    def test_company_subsets_and_current_owner_reduction(self):
        foreign = self.env["hr.employee"].create({
            "name": "[QA owner domains] Foreign personal", "user_id": self.owner.id,
            "company_id": self.other_company.id,
        })
        self._add_skills(foreign)
        employees = self.employees | foreign
        self.agent.with_user(self.owner).write({"company_ids": [Command.set((self.company | self.other_company).ids)]})
        self.env.flush_all()
        # Generate all nonempty selected-company subsets: native human result is
        # an independent oracle; singleton expected counts prevent vacuity.
        companies = self.company | self.other_company
        for size in (1, 2):
            for selected in itertools.combinations(companies.ids, size):
                with self.subTest(selected=selected):
                    scope = companies.browse(selected)
                    expected = len(selected)
                    self.assertEqual(self._counts(self._report(self.owner, scope), employees), (expected, expected))
                    self.assertEqual(self._counts(self._report(companies=scope), employees), (expected, expected))
        self.owner.company_ids = [Command.set(self.company.ids)]
        self.assertEqual(self._counts(self._report(companies=companies), employees), (1, 1))
        with self.assertRaises(AccessError):
            self._report(companies=self.other_company).search_count([])

    def test_generated_small_hierarchy_owner_ceiling(self):
        # Generate eight small valid forests. Visibility follows ancestry from
        # the managed root; this oracle does not call the rule being tested.
        for edges in itertools.product((False, True), repeat=3):
            parent = self.department
            descendants = []
            reachable = True
            for index, linked in enumerate(edges):
                if not linked:
                    parent = self.outside_department
                    reachable = False
                parent = self.env["hr.department"].create({
                    "name": f"[QA owner domains] Generated {index}", "parent_id": parent.id,
                })
                employee = self.env["hr.employee"].create({
                    "name": f"[QA owner domains] Generated {index}",
                    "company_id": self.company.id, "department_id": parent.id,
                })
                self._add_skills(employee)
                descendants.append((employee, reachable))
            employees = self.employees | self.env["hr.employee"].concat(*(e for e, _ in descendants))
            for manager in (False, True):
                self.department.manager_id = self.employees[0] if manager else False
                self.env.flush_all()
                expected = 1 + (1 + sum(reachable for _, reachable in descendants) if manager else 0)
                with self.subTest(edges=edges, manager=manager):
                    self.assertEqual(self._counts(self._report(self.owner), employees), (expected, expected))
                    self.assertEqual(self._counts(self._report(), employees), (expected, expected))

    def test_private_scope_field_authority_and_readonly_denial(self):
        model = self.env["project.task"].with_user(self.agent_user)
        domain = [("id", "in", (self.tasks | self.hidden_task).ids)]
        self.assertEqual(model.search(domain), self.tasks)
        with self.assertRaises(AccessError):
            self.hidden_task.with_user(self.agent_user).read(["name"])
        with self.assertRaises(AccessError):
            self.tasks.with_user(self.agent_user).write({"name": "Forbidden"})
        field = self.employees._fields["private_email"]
        self.assertFalse(self.employees.with_user(self.owner)._has_field_access(field, "read"))
        self.assertFalse(self.employees.with_user(self.agent_user)._has_field_access(field, "read"))
        with self.assertRaises(AccessError):
            self.employees[:1].with_user(self.agent_user).read(["private_email"])
        self.project.message_unsubscribe(partner_ids=self.owner.partner_id.ids)
        self.assertFalse(model.search(domain))

    def test_agent_sees_union_of_owner_and_own_access(self):
        shared = self.env["project.project"].create({
            "name": "[QA owner domains] Shared with the Agent", "privacy_visibility": "followers",
            "company_id": self.company.id,
        })
        shared_task = self.env["project.task"].create({
            "name": "[QA owner domains] Shared task", "project_id": shared.id,
        })
        shared.message_subscribe(partner_ids=self.agent_user.partner_id.ids)
        self.env.flush_all()
        self.assertFalse(shared.with_user(self.owner).has_access("read"))
        projects = (self.project | self.hidden_project | shared).ids
        self.assertEqual(
            set(self.env["project.project"].with_user(self.agent_user).search([("id", "in", projects)]).ids),
            set((self.project | shared).ids),
        )
        tasks = (self.tasks | self.hidden_task | shared_task).ids
        self.assertEqual(
            set(self.env["project.task"].with_user(self.agent_user).search([("id", "in", tasks)]).ids),
            set((self.tasks | shared_task).ids),
        )
        self.assertEqual(
            shared_task.with_user(self.agent_user).read(["name"])[0]["name"],
            "[QA owner domains] Shared task",
        )
        with self.assertRaises(AccessError):
            self.hidden_task.with_user(self.agent_user).read(["name"])
        with self.assertRaises(AccessError):
            shared_task.with_user(self.agent_user).write({"name": "Forbidden"})

    def test_agent_own_access_keeps_the_company_ceiling(self):
        # Native partner rules let any internal user read internal-user
        # partners whatever their company; the Agent's companies still bind.
        colleague = self.env["res.users"].with_context(
            no_reset_password=True, usl_governed_identity_provisioning=True,
        ).create({
            "name": "[QA owner domains] Other-company colleague", "login": "qa.owner.domains.other",
            "company_id": self.other_company.id, "company_ids": [Command.set(self.other_company.ids)],
            "usl_identity_classification": "active",
        })
        colleague.partner_id.company_id = self.other_company
        self.env.flush_all()
        partners =self.env["res.partner"].with_user(self.agent_user).with_context(
            allowed_company_ids=self.company.ids,
        )
        self.assertFalse(partners.search([("id", "=", colleague.partner_id.id)]))
        # Partner reads stay open inside the ceiling, so the refusal is real.
        self.assertTrue(partners.search([("id", "=", self.owner.partner_id.id)]))
        native = self.env["ir.rule"].with_user(self.agent_user).with_context(
            allowed_company_ids=self.company.ids,
        )._compute_domain("res.partner", "read")
        self.assertTrue(
            self.env["res.partner"].search_count(native & Domain("id", "=", colleague.partner_id.id)),
            "The native rule must reach the partner, or this test proves nothing.",
        )

    def _two_company_agent(self):
        # The owner's default company is A, the Agent's user defaults to B,
        # and both belong to A and B.
        both = self.company | self.other_company
        agent = self.env["usl.agent"].with_user(self.owner).create({
            "name": "[QA owner domains] Two companies", "purpose": "Assign tasks",
            "company_id": self.other_company.id, "company_ids": [Command.set(both.ids)],
            "access_mode": "read_write",
            "delegated_group_ids": [Command.set(self.env.ref("project.group_project_user").ids)],
        })
        self.assertEqual(agent.user_id.company_id, self.other_company)
        self.assertEqual(self.owner.company_id, self.company)
        self.assertEqual(agent.user_id.company_ids, both)
        return agent

    def test_agent_scoped_to_one_company_sees_the_users_who_belong_to_it(self):
        user = self._two_company_agent().user_id
        people = self.owner | user
        for company in (self.company, self.other_company):
            with self.subTest(company=company.id):
                users = self.env["res.users"].with_user(user).with_context(
                    allowed_company_ids=company.ids,
                )
                self.assertEqual(users.search([("id", "in", people.ids)]), people)
                people.with_user(user).with_context(allowed_company_ids=company.ids).check_access("read")

    def test_agent_assigns_users_on_a_task_of_the_scoped_company(self):
        agent = self._two_company_agent()
        user = agent.user_id
        people = self.owner | user
        for company in (self.company, self.other_company):
            with self.subTest(company=company.id):
                access = UslAgentJson2Controller._check_agent_call(
                    agent=agent, model_name="project.task", method_name="write", kwargs={},
                )
                context = UslAgentJson2Controller._agent_call_context(
                    context={"allowed_company_ids": company.ids}, agent=agent,
                    model_name="project.task", method_name="write", access=access,
                )
                project = self.env["project.project"].create({
                    "name": f"[QA owner domains] Assign {company.id}", "company_id": company.id,
                })
                task = self.env["project.task"].create({
                    "name": f"[QA owner domains] Assign {company.id}", "project_id": project.id,
                })
                project.message_subscribe(partner_ids=people.partner_id.ids)
                self.env.flush_all()
                task.with_user(user).with_context(context).write({
                    "user_ids": [Command.set(people.ids)],
                })
                self.assertEqual(task.sudo().user_ids, people)

    def _scoped_context(self, agent, company, model_name, method_name):
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent, model_name=model_name, method_name=method_name, kwargs={},
        )
        return UslAgentJson2Controller._agent_call_context(
            context={"allowed_company_ids": company.ids}, agent=agent,
            model_name=model_name, method_name=method_name, access=access,
        )

    def _make_user(self, login, companies, partner_company):
        user = self.env["res.users"].with_context(
            no_reset_password=True, usl_governed_identity_provisioning=True,
        ).create({
            "name": f"[QA owner domains] {login}", "login": f"qa.owner.domains.{login}",
            "company_id": companies[:1].id, "company_ids": [Command.set(companies.ids)],
            "group_ids": [Command.set(self.env.ref("project.group_project_user").ids)],
            "usl_identity_classification": "active",
        })
        user.partner_id.company_id = partner_company
        return user

    def _as_the_request_identity(self, user):
        # A request opens its first environment as the caller, and the ORM
        # checks the access to the records of a relation as that identity.
        # A test opens its first environment as the superuser, which hides it.
        transaction = self.env.transaction
        previous = transaction.default_env
        transaction.default_env = self.env(user=user)
        self.addCleanup(setattr, transaction, "default_env", previous)

    def test_agent_assigns_a_user_whose_contact_sits_in_another_company(self):
        # The owner belongs to A and B and their contact defaults to A. The
        # Agent call is scoped to B, where the task lives.
        agent = self._two_company_agent()
        both = self.company | self.other_company
        self.owner.partner_id.company_id = self.company
        colleague = self._make_user("colleague", both, self.company)
        only_a = self._make_user("only.a", self.company, self.company)
        self.env.flush_all()
        context = self._scoped_context(agent, self.other_company, "project.task", "create")
        project = self.env["project.project"].create({
            "name": "[QA owner domains] Second company project",
            "company_id": self.other_company.id,
        })
        assignees = self.owner | colleague
        self._as_the_request_identity(agent.user_id)
        task = self.env["project.task"].with_user(agent.user_id).with_context(context).create({
            "name": "[QA owner domains] Assigned", "project_id": project.id,
            "description": "<p>Details for the owner</p>",
            "user_ids": [Command.set(assignees.ids)],
        })
        self.assertEqual(task.sudo().user_ids, assignees)
        assignment = self.env["mail.message"].sudo().search([
            ("model", "=", "project.task"), ("res_id", "=", task.id),
            ("message_type", "=", "user_notification"),
        ])
        self.assertEqual(assignment.partner_ids, assignees.partner_id)
        partners = self.env["res.partner"].with_user(agent.user_id).with_context(context)
        self.assertEqual(partners.search([("id", "in", assignees.partner_id.ids)]), assignees.partner_id)
        # The colleague who belongs only to the other company stays refused,
        # whatever the company their contact carries.
        self.assertFalse(partners.search([("id", "=", only_a.partner_id.id)]))
        with self.assertRaises(AccessError) as refused:
            only_a.partner_id.with_user(agent.user_id).with_context(context).check_access("read")
        self.assertIn("res.partner", str(refused.exception))
        with self.assertRaises(AccessError) as refused:
            self.env["project.task"].with_user(agent.user_id).with_context(context).create({
                "name": "[QA owner domains] Refused", "project_id": project.id,
                "user_ids": [Command.set(only_a.ids)],
            })
        # The refusal names the field, the person and the company to add. This
        # Agent also works in that company, so it may read the name.
        self.assertIn("Failed to write field project.task.user_ids", str(refused.exception))
        self.assertIn(f"{only_a.name} (res.users, ID {only_a.id})", str(refused.exception))
        self.assertIn(self.company.name, str(refused.exception))

    def test_agent_assigns_a_user_through_the_other_chatter_paths(self):
        agent = self._two_company_agent()
        self.owner.partner_id.company_id = self.company
        self.env.flush_all()
        context = self._scoped_context(agent, self.other_company, "project.task", "write")
        project = self.env["project.project"].create({
            "name": "[QA owner domains] Chatter project", "company_id": self.other_company.id,
        })
        task = self.env["project.task"].create({
            "name": "[QA owner domains] Chatter", "project_id": project.id,
        })
        self._as_the_request_identity(agent.user_id)
        scoped = task.with_user(agent.user_id).with_context(context)
        scoped.message_subscribe(partner_ids=self.owner.partner_id.ids)
        self.assertIn(self.owner.partner_id, task.sudo().message_partner_ids)
        scoped.message_post(
            body="<p>Hello</p>", partner_ids=self.owner.partner_id.ids,
            message_type="comment", subtype_xmlid="mail.mt_comment",
        )
        scoped.activity_schedule(
            "mail.mail_activity_data_todo", summary="[QA owner domains] Follow up",
            user_id=self.owner.id,
        )
        self.assertTrue(task.sudo().activity_ids.filtered(lambda a: a.user_id == self.owner))

    def test_agent_still_cannot_see_a_user_outside_the_scoped_company(self):
        user = self._two_company_agent().user_id
        outsider = self.env["res.users"].with_context(
            no_reset_password=True, usl_governed_identity_provisioning=True,
        ).create({
            "name": "[QA owner domains] Outsider", "login": "qa.owner.domains.outsider",
            "company_id": self.other_company.id, "company_ids": [Command.set(self.other_company.ids)],
            "usl_identity_classification": "active",
        })
        self.env.flush_all()
        users = self.env["res.users"].with_user(user)
        scoped_a = users.with_context(allowed_company_ids=self.company.ids)
        self.assertFalse(scoped_a.search([("id", "=", outsider.id)]))
        with self.assertRaises(AccessError):
            outsider.with_user(user).with_context(allowed_company_ids=self.company.ids).check_access("read")
        scoped_b = users.with_context(allowed_company_ids=self.other_company.ids)
        self.assertEqual(scoped_b.search([("id", "=", outsider.id)]), outsider)

    def test_writable_agent_writes_union_of_owner_and_own_access(self):
        writer, user = self._writer()
        shared = self.env["project.project"].create({
            "name": "[QA owner domains] Shared with the writer", "privacy_visibility": "followers",
            "company_id": self.company.id,
        })
        shared_task = self.env["project.task"].create({
            "name": "[QA owner domains] Writer shared task", "project_id": shared.id,
        })
        shared.message_subscribe(partner_ids=user.partner_id.ids)
        self.env.flush_all()
        self.assertFalse(shared_task.with_user(self.owner).has_access("write"))
        context = self._scope(writer, "write")
        shared_task.with_user(user).with_context(context).write({"description": "[QA owner domains] Shared"})
        self.assertIn("Shared", shared_task.sudo().description)
        self.tasks[:1].with_user(user).with_context(context).write({"description": "[QA owner domains] Owner"})
        self.assertIn("Owner", self.tasks[:1].sudo().description)
        with self.assertRaises(AccessError):
            self.hidden_task.with_user(user).with_context(context).write({"description": "Forbidden"})

    def test_native_create_write_unlink_relations_and_owner_acl_loss(self):
        writer, user = self._writer()
        Task = self.env["project.task"].with_user(user)
        created = Task.with_context(self._scope(writer, "create")).create({
            "name": "[QA owner domains] Created", "project_id": self.project.id,
        })
        context = self._scope(writer, "write")
        self.tasks.with_user(user).with_context(context).write({"description": "[QA owner domains] Updated"})
        self.assertTrue(all("Updated" in task.description for task in self.tasks))
        created.with_context(context).write({"parent_id": self.tasks[0].id})
        self.assertEqual(created.sudo().parent_id, self.tasks[0])
        with self.assertRaises(AccessError):
            self.hidden_task.with_user(user).with_context(context).write({"description": "Forbidden"})
        # Task deletion already has an independent protected-action boundary.
        self.assertTrue(created.with_user(self.owner).has_access("unlink"))
        with self.assertRaises(AccessError):
            self._scope(writer, "unlink")
        with self.assertRaises(AccessError):
            created.unlink()
        self.assertTrue(created.sudo().exists())
        created.with_env(self.env).unlink()
        self.assertFalse(created.sudo().exists())
        self.owner.group_ids = [Command.set(self.env.ref("base.group_user").ids)]
        self.assertFalse(self.tasks.with_user(self.owner).has_access("write"))
        self.assertFalse(self.tasks.with_user(user).with_context(context).has_access("write"))

    def test_empty_record_native_access_operator_and_true_false(self):
        Rules = type(self.env["ir.rule"])
        original = Rules._compute_domain

        def rule(records, model_name, mode="read"):
            # The Agent sees the union of both identities, so both must refuse.
            if model_name == "hr.employee.skill.report" and records.env.uid in (
                self.owner.id, self.agent_user.id,
            ):
                return Domain("employee_id", "access", "write")
            return original(records, model_name, mode)

        with patch.object(Rules, "_compute_domain", rule):
            self.env.invalidate_all()
            self.assertFalse(self._report(self.owner).has_access("read"))
            self.assertFalse(self._report().has_access("read"))
        self.assertFalse(self.env["ir.config_parameter"].with_user(self.agent_user).has_access("read"))
        self.assertTrue(self.env["project.task"].with_user(self.agent_user).has_access("read"))

    def test_bounded_native_mail_context(self):
        from odoo.addons.mail.models import mail_activity, mail_scheduled_message

        self.env["mail.activity"].with_context(mail_activity_quick_update=True).create([
            {"res_model_id": self.env["ir.model"]._get("project.task").id,
             "res_id": self.tasks[0].id, "user_id": self.owner.id,
             "activity_type_id": self.env.ref("mail.mail_activity_data_todo").id,
             "summary": "[QA owner domains] Activity"}
            for _ in range(2)
        ])
        domain = [("res_model", "=", "project.task"), ("res_id", "=", self.tasks[0].id)]
        with patch.object(mail_activity, "MAX_SEARCH_LIMIT", 2):
            self.assertEqual(self.env["mail.activity"].with_user(self.owner).search_count(domain), 2)
            self.assertEqual(self.env["mail.activity"].with_user(self.agent_user).search_count(domain), 2)
        message = self.tasks[0].message_post(body="[QA owner domains] Message")
        self.assertEqual(self.env["mail.message"].with_user(self.agent_user).search([("id", "=", message.id)]), message)
        scheduled = self.env["mail.scheduled.message"].create([
            {"model": "project.task", "res_id": task.id,
             "body": "[QA owner domains] Scheduled", "author_id": self.owner.partner_id.id,
             "scheduled_date": "2099-01-01 12:00:00"}
            for task in (self.tasks[0], self.tasks[0], self.tasks[1])
        ])
        domain = [("model", "=", "project.task"), ("res_id", "=", self.tasks[0].id)]
        with patch.object(mail_scheduled_message, "MAX_SEARCH_LIMIT", 3):
            self.assertEqual(self.env["mail.scheduled.message"].with_user(self.owner).search_count(domain), 2)
            self.assertEqual(self.env["mail.scheduled.message"].with_user(self.agent_user).search_count(domain), 2)
        self.assertEqual(len(scheduled), 3)

    def test_record_access_batching(self):
        writer, user = self._writer()
        contexts = ((self.agent_user, "read", {}), (user, "write", self._scope(writer, "write")))
        for actor, operation, context in contexts:
            records = self.tasks.with_user(actor).with_context(context)
            self.env.invalidate_all()
            records[:1].has_access(operation)
            self.env._access_cache.clear()
            start = self.cr.sql_log_count
            self.assertTrue(records[:2].has_access(operation))
            small = self.cr.sql_log_count - start
            self.env._access_cache.clear()
            start = self.cr.sql_log_count
            self.assertTrue(records.has_access(operation))
            large = self.cr.sql_log_count - start
            _logger.info("Native owner %s batching: 2 records=%s queries, 12 records=%s queries", operation, small, large)
            with self.subTest(operation=operation):
                self.assertLessEqual(large, small + 3, (small, large))

    def _business_fingerprints(self):
        self.env.flush_all()
        result = {}
        for table in ("account_move", "account_move_line", "account_partial_reconcile",
                      "account_full_reconcile", "ir_attachment", "mail_message",
                      "project_task", "hr_employee", "hr_employee_skill", "hr_department"):
            self.cr.execute(SQL(
                "SELECT md5(COALESCE(string_agg(to_jsonb(t)::text, '' ORDER BY id), '')) FROM %s t",
                SQL.identifier(table),
            ))
            result[table] = self.cr.fetchone()[0]
        return result

    def test_fresh_key_native_http_personal_search_and_group(self):
        key = self._key()
        domain = [("employee_id", "in", self.employees.ids)]
        before = self._business_fingerprints()
        response = self._call(key, "search_count", domain=domain)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), 1)
        groups = self._call(key, "formatted_read_grouping_sets", domain=domain, grouping_sets=[[]], aggregates=["__count"])
        self.assertEqual(groups.status_code, 200, groups.text)
        self.assertEqual(groups.json()[0][0]["__count"], 1)
        forged = self._call(key, "search_count", domain=domain, context={"allowed_company_ids": self.other_company.ids})
        self.assertEqual(forged.status_code, 403, forged.text)
        denied = self._call(key, "write", ids=[], vals={"name": "Forbidden"})
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(self._business_fingerprints(), before)

    def test_native_notification_render_keeps_authorship_and_owner_ceiling(self):
        writer, user = self._writer()
        recipient = self.env["res.partner"].create({
            "name": "[QA owner domains] Recipient", "email": "recipient.owner.domains@example.test",
        })
        task = self.tasks[0]
        notification = task.with_user(user).message_notify(
            body="[QA owner domains] Agent notification", partner_ids=recipient.ids, force_send=False,
        )
        stored = notification.with_env(self.env)
        self.assertEqual(stored.author_id, user.partner_id)
        self.assertEqual(stored.create_uid, user)
        self.assertEqual(stored.partner_ids, recipient)
        self.assertEqual(stored.message_type, "user_notification")
        self.assertEqual((stored.model, stored.res_id), (task._name, task.id))
        mail = self.env["mail.mail"].search([("mail_message_id", "=", stored.id)])
        self.assertTrue(mail)
        self.assertIn("Agent notification", mail.body_html)
        # Native author/creator access includes the actor's own notification;
        # document access alone does not expose another actor's notification.
        self.env._access_cache.clear()
        ordinary = self.env["mail.message"].with_user(user).browse(stored.id)
        self.assertTrue(ordinary.has_access("read"))
        self.assertIn("Agent notification", ordinary.read(["body"])[0]["body"])
        private = self.hidden_task.message_post(body="[QA owner domains] Unrelated private")
        with self.assertRaises(AccessError):
            self.env["mail.message"].with_user(user).browse(private.id).read(["body"])
        human = task.with_user(self.owner).message_notify(
            body="[QA owner domains] Human notification", partner_ids=recipient.ids, force_send=False,
        )
        self.assertEqual(human.author_id, self.owner.partner_id)
        self.assertEqual(human.create_uid, self.owner)
        self.assertIn("Human notification", human.body)
        self.assertEqual(human.partner_ids, recipient)
        with self.assertRaises(AccessError):
            human.with_user(user).read(["body"])
        self.assertIn("Human notification", self.env["mail.mail"].search([
            ("mail_message_id", "=", human.id),
        ]).body_html)

    def test_notification_render_boundary_context_and_values(self):
        from odoo.addons.mail.models.mail_thread import MailThread as NativeMailThread
        from ..models.agent_policy_tokens import AGENT_COLLABORATION_CONTEXT_KEY

        writer, user = self._writer()
        records = self.tasks[0].with_user(user)
        scoped = records._usl_agent_collaboration(operation="write")
        message = self.tasks[0].message_post(body="[QA owner domains] Render").with_user(user)
        supplied = {"message": message, "record": records, "lang": "fr_FR"}
        snapshots = []

        def native_render(record, msg, recipients_group, msg_vals=False, render_values=None):
            snapshots.append((record, msg, recipients_group, msg_vals, render_values))
            return "native rendered layout"

        recipients = {"notification_group_name": "customer"}
        msg_vals = {"email_layout_xmlid": "mail.mail_notification_light"}
        with patch.object(NativeMailThread, "_notify_by_email_render_layout", native_render):
            self.assertEqual(scoped._notify_by_email_render_layout(
                message, recipients, msg_vals=msg_vals, render_values=supplied,
            ), "native rendered layout")
            record, rendered, actual_recipients, actual_vals, values = snapshots[-1]
            self.assertFalse(record.env.su)
            self.assertTrue(rendered.env.su)
            self.assertEqual(rendered.env.uid, user.id)
            self.assertIs(values["message"], rendered)
            self.assertIs(values["record"], records)
            self.assertEqual(values["lang"], "fr_FR")
            self.assertIs(actual_recipients, recipients)
            self.assertIs(actual_vals, msg_vals)
            self.assertIs(supplied["message"], message)
            self.assertFalse(message.env.su)
            scoped._notify_by_email_render_layout(message, recipients)
            self.assertTrue(snapshots[-1][-1]["message"].env.su)
            # A serializable marker cannot enable the private technical scope.
            forged = records.with_context(**{AGENT_COLLABORATION_CONTEXT_KEY: True})
            forged._notify_by_email_render_layout(message, recipients, render_values=supplied)
            self.assertIs(snapshots[-1][1], message)
            self.assertIs(snapshots[-1][-1], supplied)
            records.with_user(self.owner)._notify_by_email_render_layout(
                message, recipients, render_values=supplied,
            )
            self.assertIs(snapshots[-1][1], message)
            self.assertIs(snapshots[-1][-1], supplied)
