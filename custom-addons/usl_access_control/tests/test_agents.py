import contextlib
import datetime
import inspect
from types import MethodType, SimpleNamespace
from unittest.mock import patch

from lxml import etree
from psycopg2 import errors as pgerrors

from odoo import SUPERUSER_ID, Command, api, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.models import get_public_method
from odoo.http.requestlib import Request, _request_stack
from odoo.sql_db import db_connect
from odoo.tests import TransactionCase, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..controllers.json2 import UslAgentJson2Controller
from ..controllers import json2 as json2_module
from ..exceptions import AgentAuthenticationError, AgentPolicyAccessError
from ..models import agent as agent_model_module
from ..models import agent_credential as agent_credential_module
from ..models import agent_feedback as agent_feedback_module
from ..models.action_policy import load_agent_readonly_policy
from ..models.agent import (
    _AGENT_CREDENTIAL_TOUCH_LOCK_NAMESPACE,
    _agent_key_path_allowed,
)
from ..models.agent_credential import (
    UslAgentCredential,
    UslAgentKeyWizard,
    UslAgentTransferWizard,
)
from ..models.agent_policy_tokens import (
    AGENT_OPERATION_SCOPE_CONTEXT_KEY,
    create_agent_operation_scope,
    get_agent_operation_scope,
)
from ..models.agent_secrets import is_agent_secret_field, sanitize_agent_payload
from ..models.api_doc_scope import api_doc_index_lookup, api_doc_index_scope


@tagged("post_install", "-at_install", "usl_access_control")
class TestAutonomousAgents(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env["res.company"].create({"name": "Agent Other Company"})
        cls.group_user = cls.env.ref("base.group_user")
        cls.group_settings = cls.env.ref("base.group_system")
        cls.group_agent = cls.env.ref("usl_access_control.group_ai_agent")
        cls.group_irreversible = cls.env.ref("usl_access_control.group_irreversible_actions")
        cls.group_distribution_admin = cls.env.ref(
            "usl_access_control.group_distribution_administrator",
        )
        cls.owner = cls._create_user(
            "agent.owner",
            cls.group_settings,
            cls.env.ref("account.group_account_manager"),
            cls.env.ref("base.group_partner_manager"),
            cls.env.ref("hr.group_hr_manager"),
            cls.env.ref("hr_expense.group_hr_expense_manager"),
            cls.env.ref("mrp.group_mrp_manager"),
            cls.env.ref("project.group_project_manager"),
            cls.env.ref("purchase.group_purchase_manager"),
            cls.env.ref("sales_team.group_sale_manager"),
            cls.env.ref("stock.group_stock_manager"),
            cls.env.ref("usl_b2c.group_b2c_manager"),
            cls.env.ref("usl_document_templates.group_document_letter_manager"),
            cls.env.ref("usl_documents.group_documents_manager"),
            cls.env.ref("usl_platform_billing.group_platform_billing_manager"),
            cls.env.ref("usl_sign.group_sign_template_manager"),
            companies=cls.company | cls.other_company,
        )
        cls.other_user = cls._create_user("agent.other", cls.group_user)
        cls.portal = cls._create_user("agent.portal", cls.env.ref("base.group_portal"), share=True)

    @classmethod
    def _create_user(cls, login, *groups, companies=None, share=False):
        companies = companies or cls.company
        return cls.env["res.users"].with_user(SUPERUSER_ID).with_context(
            no_reset_password=True,
            usl_governed_identity_provisioning=True,
        ).create(
            {
                "name": login,
                "login": login,
                "email": f"{login}@example.test",
                "share": share,
                "company_id": companies[0].id,
                "company_ids": [Command.set(companies.ids)],
                "group_ids": [Command.set([group.id for group in groups])],
                "usl_identity_classification": "portal" if share else "active",
                "usl_pocketid_access": share,
                "usl_pocketid_email_link": share,
            },
        )

    def _create_agent(self):
        return self.env["usl.agent"].with_user(self.owner).create(
            {
                "name": "ChatGPT – Test Agent",
                "purpose": "Exercise the governed MCP identity contract.",
                "owner_id": self.owner.id,
                "company_id": self.company.id,
                "company_ids": [Command.set((self.company | self.other_company).ids)],
                "delegated_group_ids": [Command.set([self.group_settings.id])],
                "access_mode": "read_write",
            },
        )

    def test_owner_creates_distinct_noninteractive_settings_agent(self):
        agent = self._create_agent()
        self.assertEqual(agent.owner_id, self.owner)
        self.assertNotEqual(agent.user_id, self.owner)
        self.assertTrue(agent.user_id.usl_is_ai_agent)
        self.assertTrue(agent.user_id.has_group("base.group_system"))
        self.assertFalse(agent.user_id.usl_has_irreversible_actions)
        self.assertFalse(agent.user_id.usl_pocketid_access)
        self.assertEqual(agent.user_id.usl_identity_classification, "agent")
        self.assertEqual(agent.user_id._get_auth_methods(), [])
        self.assertEqual(agent.user_id.company_ids, self.company | self.other_company)

    def test_agent_creation_does_not_create_human_onboarding_task(self):
        agent = self._create_agent()
        onboarding_tasks = self.env["project.task"].with_user(SUPERUSER_ID).search(
            [("user_ids", "in", agent.user_id.ids), ("name", "ilike", "Welcome")],
        )
        self.assertFalse(onboarding_tasks)

    def test_agent_identity_is_confirmed_without_invitation_or_fake_login(self):
        agent = self._create_agent()
        user = agent.user_id.with_context(active_test=False)

        self.assertEqual(user.state, "active")
        self.assertFalse(user.log_ids)
        self.assertFalse(user.partner_id.signup_type)
        self.assertNotIn(user, self.env["res.users"].search([("state", "in", ["new"])]))
        self.assertIn(user, self.env["res.users"].search([("state", "in", ["active"])]))
        with self.assertRaises(AccessError):
            user._action_reset_password(signup_type="signup")
        with self.assertRaises(AccessError):
            user.get_reset_password_link()

    def test_agent_identity_is_exempt_from_human_pocketid_classification(self):
        agent = self._create_agent()

        exempt = self.env["res.users"]._usl_pocketid_policy_exempt_users()

        self.assertIn(agent.user_id, exempt)
        self.assertNotIn(self.other_user, exempt)

    def test_only_internal_humans_create_owned_agents(self):
        owned = self.env["usl.agent"].with_user(self.other_user).create(
            {
                "name": "Owned basic Agent",
                "purpose": "Prove any active internal human can create an Agent.",
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
            },
        )
        self.assertEqual(owned.owner_id, self.other_user)
        with self.assertRaises(AccessError):
            self.env["usl.agent"].with_user(self.other_user).create(
                {
                    "name": "Not owned",
                    "purpose": "Must be rejected.",
                    "owner_id": self.owner.id,
                    "company_id": self.company.id,
                    "company_ids": [Command.set([self.company.id])],
                },
            )
        with self.assertRaises(AccessError):
            self.env["usl.agent"].with_user(self.portal).create(
                {
                    "name": "Portal Agent",
                    "purpose": "Must be rejected.",
                    "owner_id": self.portal.id,
                    "company_id": self.company.id,
                    "company_ids": [Command.set([self.company.id])],
                },
            )
        with self.assertRaises(AccessError):
            self.env["usl.agent"].with_user(owned.user_id).create(
                {
                    "name": "Nested Agent",
                    "purpose": "Agents cannot own Agents.",
                    "company_id": self.company.id,
                    "company_ids": [Command.set([self.company.id])],
                },
            )

    def test_authority_cannot_exceed_owner_or_platform_policy(self):
        with self.assertRaises(ValidationError):
            self.env["usl.agent"].with_user(self.owner).create(
                {
                    "name": "Unsafe Agent",
                    "purpose": "Must be rejected.",
                    "company_id": self.company.id,
                    "company_ids": [Command.set([self.company.id])],
                    "delegated_group_ids": [Command.set([self.group_irreversible.id])],
                },
            )
        with self.assertRaises(ValidationError):
            self.env["usl.agent"].with_user(self.other_user).create(
                {
                    "name": "Escalated Agent",
                    "purpose": "Must be rejected.",
                    "company_id": self.company.id,
                    "company_ids": [Command.set([self.company.id])],
                    "delegated_group_ids": [Command.set([self.group_settings.id])],
                },
            )

    def test_composite_role_cannot_imply_irreversible_access(self):
        unsafe_composite = self.env["res.groups"].create(
            {
                "name": "Unsafe Agent delegation probe",
                "implied_ids": [
                    Command.set(
                        [
                            self.group_distribution_admin.id,
                            self.group_irreversible.id,
                        ],
                    ),
                ],
            },
        )
        owner = self._create_user("agent.distribution.owner", unsafe_composite)
        with self.assertRaises(ValidationError):
            self.env["usl.agent"].with_user(owner).create(
                {
                    "name": "Indirectly unsafe Agent",
                    "purpose": "Must be rejected.",
                    "company_id": self.company.id,
                    "company_ids": [Command.set([self.company.id])],
                    "delegated_group_ids": [Command.set([unsafe_composite.id])],
                },
            )

    def test_bulk_read_access_uses_every_safe_owner_group_with_runtime_readonly_mode(self):
        agent = self._create_agent()
        expected = agent._profile_groups_for_owner(self.owner)

        result = agent.with_user(self.owner).action_grant_all_read()

        self.assertEqual(agent.delegated_group_ids, expected)
        self.assertEqual(agent.read_only_group_ids, expected)
        self.assertEqual(agent.access_mode, "read_only")
        self.assertEqual(result["tag"], "display_notification")
        self.assertEqual(result["params"]["type"], "success")
        self.assertIn(str(len(expected)), result["params"]["message"])
        self.assertEqual(result["params"]["next"]["tag"], "soft_reload")
        self.assertIn(self.group_settings, agent.delegated_group_ids)
        self.assertEqual(agent.settings_access, "read_only")
        self.assertNotIn(self.group_irreversible, agent.user_id.all_group_ids)
        self.assertEqual(agent.company_ids, self.company | self.other_company)

        self.assertIn("usl_agent_settings", agent.view_group_hierarchy["privileges"])

    def test_new_agent_defaults_to_universal_readonly_profile(self):
        agent = self.env["usl.agent"].with_user(self.owner).create(
            {
                "name": "Default read-only Agent",
                "purpose": "Verify safe universal visibility by default.",
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
            },
        )
        self.assertEqual(agent.access_mode, "read_only")
        self.assertEqual(
            agent.delegated_group_ids,
            agent._profile_groups_for_owner(self.owner),
        )
        self.assertEqual(agent.read_only_group_ids, agent.delegated_group_ids)

    def test_access_editor_owns_unsaved_bulk_shortcuts(self):
        architecture = etree.fromstring(
            self.env.ref("usl_access_control.view_usl_agent_form").arch_db.encode(),
        )
        fields = architecture.xpath(
            "//field[@name='delegated_group_ids' and @widget='usl_agent_access']",
        )
        self.assertEqual(len(fields), 1)
        self.assertFalse(architecture.xpath("//button[@name='action_grant_all_read']"))
        self.assertFalse(architecture.xpath("//button[@name='action_grant_all_read_write']"))
        self.assertNotIn("New owner access is available", "".join(architecture.itertext()))

    def test_bulk_read_write_selects_highest_safe_owner_levels_and_settings(self):
        agent = self._create_agent()

        result = agent.with_user(self.owner).action_grant_all_read_write()

        hierarchy = self.env["res.groups"]._get_view_group_hierarchy()
        forbidden = agent._forbidden_delegated_groups()
        for privilege in hierarchy["privileges"].values():
            candidates = self.env["res.groups"].browse(privilege["group_ids"]).filtered(
                lambda group: group in self.owner.all_group_ids
                and not group.all_implied_ids & forbidden,
            )
            if candidates:
                self.assertIn(candidates[-1], agent.delegated_group_ids)
        self.assertIn(self.group_settings, agent.delegated_group_ids)
        self.assertEqual(agent.access_mode, "read_write")
        self.assertFalse(agent.read_only_group_ids)
        self.assertEqual(agent.settings_access, "read_write")
        self.assertNotIn(self.group_irreversible, agent.user_id.all_group_ids)
        self.assertEqual(agent.company_ids, self.company | self.other_company)
        self.assertEqual(result["tag"], "display_notification")
        self.assertEqual(result["params"]["next"]["tag"], "soft_reload")

    def test_bulk_access_is_idempotent_and_owner_only(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        first_group_ids = agent.delegated_group_ids.ids
        agent.with_user(self.owner).action_grant_all_read()
        self.assertEqual(set(agent.delegated_group_ids.ids), set(first_group_ids))
        with self.assertRaises(AccessError):
            agent.with_user(self.other_user).action_grant_all_read_write()
        with self.assertRaises(AccessError):
            agent.with_user(self.portal).action_grant_all_read_write()
        with self.assertRaises(AccessError):
            agent.with_user(agent.user_id).action_grant_all_read_write()
        with self.assertRaises(ValidationError):
            agent.with_user(self.owner).write({"access_mode": "read_only"})

    def test_application_access_can_mix_read_only_and_read_write(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        accounting_manager = self.env.ref("account.group_account_manager")
        groups = project_manager | accounting_manager

        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(groups.ids)],
                "read_only_group_ids": [Command.set(project_manager.ids)],
            },
        )

        self.assertEqual(agent.access_mode, "mixed")
        self.assertTrue(agent._allows_model_operation("project.task", "read"))
        self.assertFalse(agent._allows_model_operation("project.task", "write"))
        self.assertTrue(agent._allows_model_operation("account.move", "write"))
        project_model = self.env["project.task"].with_user(agent.user_id)
        accounting_model = self.env["account.move"].with_user(agent.user_id)
        self.assertFalse(project_model._api_doc_access()["write"])
        self.assertFalse(project_model._api_doc_public_method_allowed("write"))
        self.assertTrue(accounting_model._api_doc_access()["write"])
        self.assertTrue(accounting_model._api_doc_public_method_allowed("write"))
        with self.assertRaises(AccessError):
            self.env["project.task"].with_user(agent.user_id).create({"name": "Denied"})

    def test_read_write_application_access_allows_ordinary_crud(self):
        agent = self._create_agent()

        partner = self.env["res.partner"].with_user(agent.user_id).create(
            {"name": "Agent-created contact"},
        )
        partner.with_user(agent.user_id).write({"name": "Agent-updated contact"})

        message = self.env["mail.message"].with_user(agent.user_id).create(
            {"body": "Native message creation follows delegated human access."},
        )
        self.assertEqual(message.author_id, agent.user_id.partner_id)

        self.assertEqual(partner.name, "Agent-updated contact")
        audit_operations = self.env["usl.audit.event"].sudo().search(
            [
                ("agent_id", "=", agent.id),
                ("model_name", "=", "res.partner"),
                ("record_ids", "ilike", str(partner.id)),
            ],
        ).mapped("operation")
        self.assertIn("create", audit_operations)
        self.assertIn("write", audit_operations)

    def test_json2_write_accepts_the_canonical_vals_keyword(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(project_manager.ids)],
                "read_only_group_ids": [Command.clear()],
            },
        )
        project = self.env["project.project"].create({"name": "JSON-2 write project"})
        task = self.env["project.task"].create(
            {"name": "Before JSON-2 write", "project_id": project.id},
        )
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent,
            model_name="project.task",
            method_name="write",
            kwargs={"vals": {"name": "After JSON-2 write"}},
        )
        context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=agent,
            model_name="project.task",
            method_name="write",
            access=access,
        )

        kwargs = UslAgentJson2Controller._normalize_orm_payload_kwargs(
            env=self.env,
            model_name="project.task",
            method_name="write",
            kwargs={"vals": {"name": "After JSON-2 write"}},
        )
        updated = task.with_user(agent.user_id).with_context(context).write(
            **kwargs,
        )

        self.assertTrue(updated)
        self.assertEqual(task.name, "After JSON-2 write")

    def test_json2_preserves_canonical_orm_payload_names(self):
        def write(model, vals):
            pass

        def create(model, vals_list):
            pass

        for method_name, method, kwargs in (
            ("write", write, {"vals": {"name": "Renamed"}}),
            ("create", create, {"vals_list": [{"name": "Created"}]}),
        ):
            with self.subTest(method=method_name), patch(
                "odoo.addons.usl_access_control.controllers.json2.get_public_method",
                return_value=method,
            ):
                self.assertIs(
                    UslAgentJson2Controller._normalize_orm_payload_kwargs(
                        env=self.env,
                        model_name="project.project",
                        method_name=method_name,
                        kwargs=kwargs,
                    ),
                    kwargs,
                )

    def test_json2_never_overwrites_an_explicit_legacy_payload(self):
        kwargs = {
            "vals": {"name": "Canonical"},
            "values": {"name": "Legacy"},
        }
        self.assertIs(
            UslAgentJson2Controller._normalize_orm_payload_kwargs(
                env=self.env,
                model_name="project.task",
                method_name="write",
                kwargs=kwargs,
            ),
            kwargs,
        )

    def test_json2_canonical_orm_payloads_bind_across_the_registry(self):
        payloads = {
            "create": {"vals_list": []},
            "write": {"vals": {}},
        }
        for model_name in self.env.registry:
            model = self.env[model_name]
            for method_name, kwargs in payloads.items():
                with self.subTest(model=model_name, method=method_name):
                    try:
                        method = get_public_method(model, method_name)
                    except AccessError:
                        # Private ORM overrides remain inaccessible to JSON-2.
                        self.assertTrue(any(
                            getattr(getattr(cls, method_name, None), "_api_private", False)
                            for cls in type(model).mro()
                        ))
                        continue
                    normalized = UslAgentJson2Controller._normalize_orm_payload_kwargs(
                        env=self.env,
                        model_name=model_name,
                        method_name=method_name,
                        kwargs=kwargs,
                    )
                    inspect.signature(method).bind(model, **normalized)

    def test_highest_access_still_excludes_irreversible_actions(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read_write()

        self.assertNotIn(self.group_irreversible, agent.delegated_group_ids)
        self.assertNotIn(self.group_irreversible, agent.user_id.all_group_ids)
        self.assertFalse(
            agent.user_id.with_user(agent.user_id)._usl_actor_may_perform_irreversible_actions(),
        )
        hierarchy_group_ids = {
            group_id
            for privilege in agent.view_group_hierarchy["privileges"].values()
            for group_id in privilege["group_ids"]
        }
        self.assertNotIn(self.group_irreversible.id, hierarchy_group_ids)
        with self.assertRaises(ValidationError):
            agent.with_user(self.owner).write(
                {
                    "delegated_group_ids": [
                        Command.link(self.group_irreversible.id),
                    ],
                },
            )
        with self.assertRaises(ValidationError):
            agent.user_id.with_user(SUPERUSER_ID).with_context(
                usl_agent_provisioning=True,
                usl_governed_identity_provisioning=True,
            ).write({"group_ids": [Command.link(self.group_irreversible.id)]})

    def test_new_owner_access_requires_explicit_read_profile_reapplication(self):
        project_manager = self.env.ref("project.group_project_manager")
        if project_manager in self.owner.all_group_ids:
            self.skipTest("Owner already has the project manager group")
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()

        self.owner.with_user(SUPERUSER_ID).with_context(
            usl_agent_provisioning=True,
        ).write({"group_ids": [Command.link(project_manager.id)]})

        self.assertNotIn(project_manager, agent.delegated_group_ids)
        self.assertTrue(agent.read_profile_update_available)
        agent.with_user(self.owner).action_grant_all_read()
        self.assertIn(project_manager, agent.delegated_group_ids)
        self.assertFalse(agent.read_profile_update_available)

    def test_read_profile_preserves_chatter_capability_on_readable_records(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        recipient = self.env["res.partner"].create(
            {"name": "Agent chatter recipient", "email": "agent-chatter@example.test"},
        )

        # Native read-only Chatter access permits users to follow themselves;
        # adding unrelated followers remains a business-record write operation.
        move.with_user(agent.user_id).message_subscribe(
            partner_ids=agent.user_id.partner_id.ids,
        )
        activity = move.with_user(agent.user_id).activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=agent.user_id.id,
            summary="Review Agent finding",
        )
        mail_count = self.env["mail.mail"].sudo().search_count([])
        message = move.with_user(agent.user_id).with_context(
            mail_notify_force_send=False,
        ).message_post(
            body="Agent review note",
            message_type="comment",
            subtype_xmlid="mail.mt_comment",
            partner_ids=recipient.ids,
        )

        self.assertEqual(message.author_id, agent.user_id.partner_id)
        self.assertIn("Agent review note", message.body)
        self.assertEqual(activity.create_uid, agent.user_id)
        self.assertTrue(
            self.env["mail.followers"].sudo().search_count(
                [
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", move.id),
                    ("partner_id", "=", agent.user_id.partner_id.id),
                ],
            ),
        )
        self.assertGreater(self.env["mail.mail"].sudo().search_count([]), mail_count)

    def _agent_note(self, agent, record, body, body_is_html=True):
        return record.with_user(agent.user_id).with_context(
            mail_notify_force_send=False,
        ).message_post(
            body=body,
            body_is_html=body_is_html,
            subtype_xmlid="mail.mt_note",
        )

    def test_agent_repairs_a_body_it_stored_as_escaped_markup(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        # The MCP bug this repairs: HTML sent as plain text is escaped, so the
        # reader sees the tags instead of the formatting.
        mangled = self._agent_note(
            agent,
            move,
            "&lt;p&gt;&lt;strong&gt;Nouveau&lt;/strong&gt;&lt;/p&gt;",
        )
        self.assertIn("&lt;p&gt;&lt;strong&gt;Nouveau&lt;/strong&gt;", mangled.body)

        result = move.with_user(agent.user_id).mcp_revise_own_message(
            mangled.id,
            "<p><strong>Nouveau</strong></p>",
            body_is_html=True,
        )

        self.assertEqual(result["message_id"], mangled.id)
        self.assertEqual(result["res_id"], move.id)
        self.assertIn("<strong>Nouveau</strong>", mangled.body)
        self.assertNotIn("&lt;strong&gt;", mangled.body)
        self.assertIn("o-mail-Message-edited", mangled.body)

    def test_agent_revision_escapes_plain_text_and_keeps_line_breaks(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        message = self._agent_note(agent, move, "<p>first</p>")

        move.with_user(agent.user_id).mcp_revise_own_message(
            message.id,
            "Marge < 5% & en baisse\nRevoir vendredi",
        )

        self.assertIn("Marge &lt; 5% &amp; en baisse", message.body)
        self.assertIn("<br>Revoir vendredi", message.body)
        self.assertIn("o-mail-Message-edited", message.body)

    def test_agent_revision_records_an_audit_event_with_the_original_body(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        message = self._agent_note(agent, move, "<p>original</p>")

        move.with_user(agent.user_id).mcp_revise_own_message(
            message.id,
            "<p>corrected</p>",
            body_is_html=True,
        )

        event = self.env["usl.audit.event"].sudo().search(
            [
                ("model_name", "=", "mail.message"),
                ("operation", "=", "write"),
                ("agent_id", "=", agent.id),
            ],
            order="id desc",
            limit=1,
        )
        self.assertTrue(event)
        self.assertIn("original", event.changes_json)
        self.assertIn("corrected", message.body)

    def test_agent_cannot_revise_a_message_another_identity_wrote(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        owner_message = move.with_user(self.owner).with_context(
            mail_notify_force_send=False,
        ).message_post(body="Owner note", subtype_xmlid="mail.mt_note")

        with self.assertRaises(AccessError):
            move.with_user(agent.user_id).mcp_revise_own_message(
                owner_message.id,
                "<p>rewritten</p>",
                body_is_html=True,
            )
        self.assertIn("Owner note", owner_message.body)

    def test_agent_cannot_revise_a_message_on_another_record(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        moves = self.env["account.move"].with_user(self.owner).create(
            [
                {"move_type": "entry", "date": fields.Date.today()},
                {"move_type": "entry", "date": fields.Date.today()},
            ],
        )
        message = self._agent_note(agent, moves[0], "<p>first</p>")

        with self.assertRaises(UserError):
            moves[1].with_user(agent.user_id).mcp_revise_own_message(
                message.id,
                "<p>rewritten</p>",
                body_is_html=True,
            )
        self.assertIn("first", message.body)

    def test_agent_cannot_revise_a_tracking_message(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        message = self._agent_note(agent, move, "<p>note</p>")
        message.sudo().write({"message_type": "tracking"})

        with self.assertRaises(UserError):
            move.with_user(agent.user_id).mcp_revise_own_message(
                message.id,
                "<p>rewritten</p>",
                body_is_html=True,
            )

    def test_agent_cannot_rewrite_history_after_the_revision_window(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        message = self._agent_note(agent, move, "<p>note</p>")
        self.env.cr.execute(
            "UPDATE mail_message SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - datetime.timedelta(days=2), message.id),
        )
        message.invalidate_recordset(["create_date"])

        with self.assertRaises(UserError):
            move.with_user(agent.user_id).mcp_revise_own_message(
                message.id,
                "<p>rewritten</p>",
                body_is_html=True,
            )
        self.assertIn("note", message.body)

    def test_agent_revision_refuses_an_empty_or_oversized_body(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        message = self._agent_note(agent, move, "<p>note</p>")

        for body in ("   ", "x" * 50_001):
            with self.assertRaises(ValidationError):
                move.with_user(agent.user_id).mcp_revise_own_message(message.id, body)

    def test_agent_without_read_access_cannot_revise_its_own_message(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        move = self.env["account.move"].with_user(self.owner).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        message = self._agent_note(agent, move, "<p>note</p>")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(self.group_user.ids)],
                "read_only_group_ids": [Command.set(self.group_user.ids)],
            },
        )

        with self.assertRaises(AgentPolicyAccessError) as denied:
            move.with_user(agent.user_id).mcp_revise_own_message(
                message.id,
                "<p>rewritten</p>",
                body_is_html=True,
            )
        self.assertEqual(
            denied.exception.context["usl_code"],
            "agent_read_only_action_denied",
        )

    def test_readonly_agent_denies_crud_and_sudo_retaining_agent_actor(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        partner = self.env["res.partner"].create({"name": "Read-only boundary"})

        self.assertEqual(
            partner.with_user(agent.user_id).read(["name"])[0]["name"],
            "Read-only boundary",
        )
        for operation in (
            lambda: self.env["res.partner"].with_user(agent.user_id).create(
                {"name": "Denied"},
            ),
            lambda: partner.with_user(agent.user_id).write({"name": "Denied"}),
            lambda: partner.with_user(agent.user_id).unlink(),
            lambda: partner.with_user(agent.user_id).sudo().write({"name": "Denied sudo"}),
        ):
            with self.assertRaises(AgentPolicyAccessError) as denied:
                operation()
            self.assertEqual(
                denied.exception.context["usl_code"],
                "agent_read_only_action_denied",
            )

    def test_readonly_profile_exposes_every_owner_application(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()

        for model_name in (
            "account.bank.statement",
            "account.move",
            "hr.employee",
            "hr.expense",
            "project.project",
            "purchase.order",
            "res.config.settings",
            "res.partner",
            "sale.order",
            "stock.picking",
            "usl.document",
            "usl.document.letter",
        ):
            with self.subTest(model_name=model_name):
                model = self.env[model_name].with_user(agent.user_id)
                model.check_access("read")
                model.search([], limit=1)

    def test_readonly_scope_uses_owner_private_project_and_assignment_rules(self):
        project_user = self.env.ref("project.group_project_user")
        scoped_owner = self._create_user("agent.scoped.owner", project_user)
        agent = self.env["usl.agent"].with_user(scoped_owner).create(
            {
                "name": "Scoped project Agent",
                "purpose": "Exercise owner-specific project visibility.",
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
            },
        )
        followed_project = self.env["project.project"].create(
            {
                "name": "Owner-followed private project",
                "privacy_visibility": "followers",
                "company_id": self.company.id,
            },
        )
        followed_project.message_subscribe(partner_ids=scoped_owner.partner_id.ids)
        hidden_project = self.env["project.project"].create(
            {
                "name": "Unrelated private project",
                "privacy_visibility": "followers",
                "company_id": self.company.id,
            },
        )
        assigned_task = self.env["project.task"].create(
            {
                "name": "Owner-assigned standalone task",
                "user_ids": [Command.set(scoped_owner.ids)],
            },
        )

        visible_projects = self.env["project.project"].with_user(agent.user_id).search(
            [("id", "in", (followed_project | hidden_project).ids)],
        )
        visible_tasks = self.env["project.task"].with_user(agent.user_id).search(
            [("id", "=", assigned_task.id)],
        )

        self.assertEqual(visible_projects, followed_project)
        self.assertEqual(visible_tasks, assigned_task)

    def test_readonly_agent_scope_intersects_selected_companies(self):
        agent = self._create_agent()
        agent.with_user(self.owner).write(
            {
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
            },
        )
        agent.with_user(self.owner).action_grant_all_read()
        own_move = self.env["account.move"].with_company(self.company).create(
            {"move_type": "entry", "date": fields.Date.today()},
        )
        other_journal = self.env["account.journal"].with_company(
            self.other_company,
        ).create(
            {
                "name": "Agent other-company operations",
                "code": "AOTH",
                "type": "general",
                "company_id": self.other_company.id,
            },
        )
        other_move = self.env["account.move"].with_company(self.other_company).create(
            {
                "move_type": "entry",
                "date": fields.Date.today(),
                "journal_id": other_journal.id,
            },
        )
        visible = self.env["account.move"].with_user(agent.user_id).search(
            [("id", "in", [own_move.id, other_move.id])],
        )
        self.assertEqual(visible, own_move)
        foreign_context = self.env["account.move"].with_user(agent.user_id).with_context(
            allowed_company_ids=[self.other_company.id],
        )
        with self.assertRaisesRegex(AccessError, "unauthorized or invalid companies"):
            foreign_context.search([("id", "in", [own_move.id, other_move.id])])

    def test_agent_secret_fields_and_nested_payloads_are_redacted(self):
        self.assertTrue(is_agent_secret_field("smtp_password"))
        self.assertTrue(is_agent_secret_field("access_token"))
        self.assertTrue(is_agent_secret_field("invitation_token_sha256"))
        self.assertTrue(is_agent_secret_field("server_id/smtp_password"))
        self.assertTrue(is_agent_secret_field("provider.client_secret"))
        self.assertTrue(
            is_agent_secret_field(
                "private_key_id",
                model_name="account_edi_proxy_client.user",
            ),
        )
        self.assertTrue(
            is_agent_secret_field("content", model_name="certificate.certificate"),
        )
        self.assertFalse(is_agent_secret_field("content", model_name="usl.document"))
        self.assertFalse(is_agent_secret_field("token_expiration_date"))
        self.assertEqual(
            sanitize_agent_payload(
                {
                    "configured": True,
                    "smtp_password": "never-return",
                    "invitation_token_sha256": "never-return",
                    "nested": {"access_token": "never-return", "status": "ready"},
                },
            ),
            {"configured": True, "nested": {"status": "ready"}},
        )
        self.assertEqual(
            sanitize_agent_payload(
                {
                    "usl_document_renderer_private_key_path": "/run/secret/key.pem",
                    "usl_document_renderer_status": "healthy",
                },
                model_name="res.config.settings",
            ),
            {"usl_document_renderer_status": "healthy"},
        )
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        mail_server_fields = self.env["ir.mail_server"].with_user(
            agent.user_id,
        ).fields_get()
        self.assertNotIn("smtp_pass", mail_server_fields)
        self.assertIn("smtp_host", mail_server_fields)

    def test_agent_key_transport_is_json2_and_api_documentation_only(self):
        for path in (
            "/json/2/res.partner/search_read",
            "/doc-bearer/index.json",
            "/doc-bearer/res.partner.json",
        ):
            self.assertTrue(_agent_key_path_allowed(path))
        for path in (
            "/xmlrpc/2/object",
            "/jsonrpc",
            "/web/session/authenticate",
            "/mail/plugin/authenticate",
        ):
            self.assertFalse(_agent_key_path_allowed(path))

    def test_readonly_json2_policy_denies_unknown_mutations_and_secrets(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        self.assertEqual(
            UslAgentJson2Controller._check_agent_call(
                agent=agent,
                model_name="res.partner",
                method_name="search_read",
                kwargs={"fields": ["name", "email"]},
            ),
            "read_only",
        )
        for model_name, method_name, kwargs in (
            ("res.partner", "write", {}),
            # Joining a canvas returns a pass that edits it.
            ("usl.knowledge.canvas", "open_session", {}),
            ("ir.config_parameter", "search_read", {}),
            ("res.config.settings", "read", {"fields": ["smtp_password"]}),
            (
                "res.config.settings",
                "read",
                {"fields": ["usl_document_renderer_private_key_path"]},
            ),
        ):
            with self.assertRaises(AgentPolicyAccessError) as denied:
                UslAgentJson2Controller._check_agent_call(
                    agent=agent,
                    model_name=model_name,
                    method_name=method_name,
                    kwargs=kwargs,
                )
            self.assertEqual(
                denied.exception.context["usl_code"],
                "agent_read_only_action_denied",
            )

    def test_agent_json2_operation_scope_is_unforgeable_and_mutation_only(self):
        agent = self._create_agent()
        read_context = UslAgentJson2Controller._agent_call_context(
            context={AGENT_OPERATION_SCOPE_CONTEXT_KEY: "forged", "lang": "en_US"},
            agent=agent,
            model_name="res.partner",
            method_name="search_read",
            access="read_only",
        )
        self.assertEqual(read_context, {"lang": "en_US"})

        write_context = UslAgentJson2Controller._agent_call_context(
            context={AGENT_OPERATION_SCOPE_CONTEXT_KEY: {"forged": True}},
            agent=agent,
            model_name="res.partner",
            method_name="write",
            access="write",
        )
        scope = get_agent_operation_scope(
            write_context,
            agent_user_id=agent.user_id.id,
        )
        self.assertEqual(scope.root_model, "res.partner")
        self.assertEqual(scope.root_method, "write")
        self.assertEqual(scope.access, "write")
        self.assertIsNone(
            get_agent_operation_scope(
                write_context,
                agent_user_id=self.other_user.id,
            ),
        )
        self.assertIsNone(
            get_agent_operation_scope(
                {AGENT_OPERATION_SCOPE_CONTEXT_KEY: {"forged": True}},
                agent_user_id=agent.user_id.id,
            ),
        )
        for values in (
            {
                "agent_user_id": agent.user_id.id,
                "root_model": "res.partner",
                "root_method": "search_read",
                "access": "read_only",
            },
            {
                "agent_user_id": 0,
                "root_model": "res.partner",
                "root_method": "write",
                "access": "write",
            },
        ):
            with self.assertRaises(ValueError):
                create_agent_operation_scope(**values)

    def test_agent_operation_scope_allows_only_governed_sudo_side_effects(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(project_manager.ids)],
                "read_only_group_ids": [Command.clear()],
            },
        )
        operation_context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=agent,
            model_name="project.task",
            method_name="write",
            access="write",
        )
        bus_values = {
            "channel": '"agent-operation-scope-test"',
            "message": '{"type":"test","payload":{}}',
        }

        with self.assertRaises(AgentPolicyAccessError):
            self.env["bus.bus"].with_user(agent.user_id).sudo().create(bus_values)
        with self.assertRaises(AgentPolicyAccessError):
            self.env["bus.bus"].with_user(agent.user_id).with_context(
                **{AGENT_OPERATION_SCOPE_CONTEXT_KEY: "forged"},
            ).sudo().create(bus_values)
        task = self.env["project.task"].create({"name": "[QA] Guarded sudo target"})
        with self.assertRaises(AgentPolicyAccessError):
            task.with_user(agent.user_id).sudo().write({"name": "Forbidden"})
        self.assertEqual(task.name, "[QA] Guarded sudo target")
        message = self.env["mail.message"].with_user(agent.user_id).with_context(
            operation_context,
        ).create({"body": "Native non-sudo message creation keeps its actor."})
        self.assertEqual(message.author_id, agent.user_id.partner_id)

        notification_message = self.env["mail.message"].sudo().create(
            {"body": "Direct technical mutation probe"},
        )
        technical_probes = {
            "bus.bus": {},
            "ir.attachment": {},
            "mail.activity": {},
            "mail.followers": {},
            "mail.mail": {},
            "mail.message": {},
            "mail.notification": {
                "mail_message_id": notification_message.id,
                "notification_type": "inbox",
                "res_partner_id": agent.user_id.partner_id.id,
            },
        }
        for technical_model, values in technical_probes.items():
            with self.subTest(technical_model=technical_model):
                with self.assertRaises(AgentPolicyAccessError):
                    self.env[technical_model].with_user(agent.user_id).sudo().create(values)

        bus = self.env["bus.bus"].with_user(agent.user_id).with_context(
            operation_context,
        ).sudo().create(bus_values)
        self.assertTrue(bus)

        with self.assertRaises(AgentPolicyAccessError):
            self.env["res.groups"].with_user(agent.user_id).with_context(
                operation_context,
            ).sudo().create({"name": "Scoped identity escalation"})

    def test_project_agent_write_keeps_all_automatic_side_effects(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(project_manager.ids)],
                "read_only_group_ids": [Command.clear()],
            },
        )
        project = self.env["project.project"].create(
            {"name": "Agent side-effect project", "company_id": self.company.id},
        )
        task = self.env["project.task"].create(
            {"name": "Agent side-effect task", "project_id": project.id},
        )
        operation_context = UslAgentJson2Controller._agent_call_context(
            context={"mail_notify_force_send": False},
            agent=agent,
            model_name="project.task",
            method_name="write",
            access="write",
        )
        message_count = self.env["mail.message"].sudo().search_count([])
        follower_count = self.env["mail.followers"].sudo().search_count([])
        bus_count = self.env["bus.bus"].sudo().search_count([])

        task.with_user(agent.user_id).with_context(operation_context).write(
            {
                "name": "Agent side-effect task updated",
                "user_ids": [Command.set(self.owner.ids)],
            },
        )
        self.env.flush_all()
        self.env.cr.precommit.run()

        self.assertEqual(task.name, "Agent side-effect task updated")
        self.assertGreater(self.env["mail.message"].sudo().search_count([]), message_count)
        self.assertGreater(
            self.env["mail.followers"].sudo().search_count([]),
            follower_count,
        )
        self.assertGreater(self.env["bus.bus"].sudo().search_count([]), bus_count)

        task.with_user(agent.user_id).with_context(
            operation_context,
            tracking_disable=True,
        ).write({"user_ids": [Command.set(agent.user_id.ids)]})
        self.env.flush_all()
        self.env.cr.precommit.run()
        self.assertEqual(task.user_ids, agent.user_id)

    def test_json2_request_environment_preserves_scope_for_html_notifications(self):
        agent = self._create_agent()
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(self.env.ref("project.group_project_manager").ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "Request scope project"})
        task = self.env["project.task"].create({"name": "Request scope task", "project_id": project.id})
        self.env.flush_all()
        self.env.cr.precommit.run()
        before = self.env["bus.bus"].sudo().search_count([])
        initial_env = self.env(user=agent.user_id, context={})
        request_state = SimpleNamespace(
            env=initial_env, db=self.env.cr.dbname, registry=self.env.registry,
            httprequest=SimpleNamespace(headers={}, remote_addr="127.0.0.1", user_agent=SimpleNamespace(string="test")),
        )
        request_state.update_env = MethodType(Request.update_env, request_state)
        previous_default_env = self.env.transaction.default_env
        controller = UslAgentJson2Controller()
        dispatch = controller.web_json_2_rpc.__wrapped__
        # The separate audit transaction cannot see this test's uncommitted
        # identities. Check its attribution at the boundary instead.
        audit_patch = patch.object(controller, "_record_agent_api_call")
        audit = audit_patch.start()
        _request_stack.push(request_state)
        try:
            self.assertTrue(dispatch(
                controller, "project.task", "write", ids=task.ids,
                vals={"description": "<p>Authorized HTML update</p>"},
            ))
            self.assertIsNotNone(get_agent_operation_scope(
                request_state.env.context, agent_user_id=agent.user_id.id,
            ))
            self.assertFalse(request_state.env.su)
            self.assertEqual(audit.call_args.kwargs["outcome"], "succeeded")
            self.assertEqual(audit.call_args.kwargs["model_name"], "project.task")
            self.env.flush_all()
            self.env.cr.precommit.run()
            self.assertGreater(self.env["bus.bus"].sudo().search_count([]), before)
            self.assertIn("Authorized HTML update", task.description)

            # Each HTTP request starts without its predecessor's scope.
            request_state.update_env(context={})
            with self.assertRaises(AgentPolicyAccessError):
                dispatch(controller, "bus.bus", "create", vals_list=[{}])
            self.assertEqual(audit.call_args.kwargs["outcome"], "denied")
            self.assertNotIn(AGENT_OPERATION_SCOPE_CONTEXT_KEY, request_state.env.context)
            dispatch(
                controller, "project.task", "read", ids=task.ids, fields=["name"],
                context={AGENT_OPERATION_SCOPE_CONTEXT_KEY: {"access": "write"}},
            )
            self.assertNotIn(AGENT_OPERATION_SCOPE_CONTEXT_KEY, request_state.env.context)
        finally:
            _request_stack.pop()
            audit_patch.stop()
            self.env.transaction.default_env = previous_default_env

    def test_operation_scope_covers_every_installed_product_family(self):
        agent = self._create_agent()
        families = (
            ("contacts and crm", ("base.group_partner_manager",), "res.partner"),
            ("hr", ("hr.group_hr_manager",), "hr.employee"),
            ("projects", ("project.group_project_manager",), "project.task"),
            ("accounting", ("account.group_account_manager",), "account.move"),
            ("expenses", ("hr_expense.group_hr_expense_manager",), "hr.expense"),
            ("sales", ("sales_team.group_sale_manager",), "sale.order"),
            ("purchase", ("purchase.group_purchase_manager",), "purchase.order"),
            ("inventory", ("stock.group_stock_manager",), "stock.picking"),
            ("manufacturing", ("mrp.group_mrp_manager",), "mrp.production"),
            ("documents", ("usl_documents.group_documents_manager",), "usl.document"),
            (
                "document templates",
                ("usl_document_templates.group_document_letter_manager",),
                "usl.document.letter",
            ),
            (
                "sign",
                ("usl_sign.group_sign_template_manager",),
                "sign.oca.template",
            ),
            ("b2c", ("usl_b2c.group_b2c_manager",), "b2c.order"),
            (
                "platform billing",
                ("usl_platform_billing.group_platform_billing_manager",),
                "usl.platform.billing.session",
            ),
            (
                "tese payroll",
                ("hr.group_hr_manager", "account.group_account_manager"),
                "usl.tese.payslip",
            ),
            ("safe administration", ("base.group_system",), "ir.sequence"),
        )

        for family, group_xmlids, model_name in families:
            with self.subTest(family=family, model_name=model_name):
                groups = self.env["res.groups"].browse(
                    [self.env.ref(xmlid).id for xmlid in group_xmlids],
                )
                agent.with_user(self.owner).write(
                    {
                        "delegated_group_ids": [Command.set(groups.ids)],
                        "read_only_group_ids": [Command.clear()],
                    },
                )
                access = UslAgentJson2Controller._check_agent_call(
                    agent=agent,
                    model_name=model_name,
                    method_name="write",
                    kwargs={},
                )
                self.assertEqual(access, "write")
                operation_context = UslAgentJson2Controller._agent_call_context(
                    context={},
                    agent=agent,
                    model_name=model_name,
                    method_name="write",
                    access=access,
                )
                self.env["bus.bus"].with_user(agent.user_id).with_context(
                    operation_context,
                ).sudo().create(
                    {
                        "channel": f'"agent-{family}"',
                        "message": '{"type":"test","payload":{}}',
                    },
                )

    def test_writable_agent_collaboration_propagates_technical_authority(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(project_manager.ids)],
                "read_only_group_ids": [Command.clear()],
            },
        )
        project = self.env["project.project"].create(
            {"name": "Writable Agent collaboration project"},
        )
        task = self.env["project.task"].create(
            {
                "name": "Writable Agent collaboration",
                "project_id": project.id,
                "user_ids": [Command.set(agent.user_id.ids)],
            },
        )
        recipient = self.env["res.partner"].create(
            {"name": "Writable Agent recipient", "email": "recipient@example.test"},
        )
        message_count = self.env["mail.message"].sudo().search_count([])
        mail_count = self.env["mail.mail"].sudo().search_count([])

        task.with_user(agent.user_id).message_subscribe(
            partner_ids=agent.user_id.partner_id.ids,
        )
        activity = task.with_user(agent.user_id).activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=agent.user_id.id,
            summary="Review writable Agent result",
        )
        message = task.with_user(agent.user_id).with_context(
            mail_notify_force_send=False,
        ).message_post(
            body="Writable Agent review note",
            message_type="comment",
            subtype_xmlid="mail.mt_comment",
            partner_ids=recipient.ids,
        )
        notification = task.with_user(agent.user_id).message_notify(
            body="Writable Agent direct notification",
            partner_ids=recipient.ids,
            force_send=False,
        )
        task.with_user(agent.user_id).message_unsubscribe(
            partner_ids=agent.user_id.partner_id.ids,
        )
        self.env.flush_all()
        self.env.cr.precommit.run()

        self.assertEqual(message.author_id, agent.user_id.partner_id)
        self.assertTrue(notification)
        self.assertEqual(activity.create_uid, agent.user_id)
        self.assertGreater(self.env["mail.message"].sudo().search_count([]), message_count)
        self.assertGreater(self.env["mail.mail"].sudo().search_count([]), mail_count)

    def test_project_agent_completes_activity_through_business_record_authority(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(project_manager.ids)],
                "read_only_group_ids": [Command.clear()],
            },
        )
        project = self.env["project.project"].create({"name": "Agent activity project"})
        task = self.env["project.task"].create(
            {"name": "Agent activity task", "project_id": project.id},
        )
        activity = task.activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=agent.user_id.id,
            summary="Complete through Agent",
        )
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent,
            model_name="mail.activity",
            method_name="action_feedback",
            kwargs={},
        )
        self.assertEqual(access, "collaboration")
        context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=agent,
            model_name="mail.activity",
            method_name="action_feedback",
            access=access,
        )

        activity.with_user(agent.user_id).with_context(context).action_feedback(
            feedback="Completed by governed Agent",
        )

        self.assertFalse(activity.active)
        self.assertTrue(activity.date_done)
        self.assertTrue(
            self.env["mail.message"].sudo().search_count(
                [("model", "=", "project.task"), ("res_id", "=", task.id)],
            ),
        )

    def test_project_agent_completes_owner_activity(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "[QA] Delegated activities"})
        task = self.env["project.task"].create({"name": "[QA] Owner follow-up", "project_id": project.id})
        activity = task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        activity.with_user(agent.user_id).action_done()
        self.assertFalse(activity.active)
        self.assertTrue(activity.date_done)
        completed = task.message_ids.filtered(lambda message: message.mail_activity_type_id)
        self.assertEqual(completed.author_id, agent.user_id.partner_id)

    def test_project_agent_completes_owner_and_own_activities_on_same_task(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "[QA] Shared activity target"})
        task = self.env["project.task"].create({"name": "[QA] Two owner follow-ups", "project_id": project.id})
        activities = task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        activities |= task.activity_schedule("mail.mail_activity_data_todo", user_id=agent.user_id.id)
        activities.with_user(agent.user_id).action_done()
        self.assertFalse(any(activities.mapped("active")))
        self.assertTrue(all(activities.mapped("date_done")))
        completed = task.message_ids.filtered(lambda message: message.mail_activity_type_id)
        self.assertEqual(len(completed), 2)
        self.assertEqual(completed.author_id, agent.user_id.partner_id)

    def test_project_agent_activity_batch_checks_every_parent_before_completion(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
            "company_ids": [Command.set(self.company.ids)],
        })
        project = self.env["project.project"].create({"name": "[QA] Activity boundaries", "company_id": self.company.id})
        other_project = self.env["project.project"].create({"name": "[QA] Other company activities", "company_id": self.other_company.id})
        task = self.env["project.task"].create({"name": "[QA] Allowed follow-up", "project_id": project.id})
        other_task = self.env["project.task"].create({"name": "[QA] Outside delegation", "project_id": other_project.id})
        allowed = task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        denied = other_task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        original_messages = task.message_ids | other_task.message_ids
        with self.assertRaises(AccessError), self.cr.savepoint():
            (allowed | denied).with_user(agent.user_id).with_context(allowed_company_ids=self.company.ids).action_done()
        self.assertTrue(allowed.active and denied.active)
        self.assertEqual(task.message_ids | other_task.message_ids, original_messages)
        agent.with_user(self.owner).write({"read_only_group_ids": [Command.set(group.ids)]})
        with self.assertRaises(AgentPolicyAccessError), self.cr.savepoint():
            allowed.with_user(agent.user_id).action_done()
        self.assertTrue(allowed.active)

    def test_project_agent_activity_completion_rejects_missing_parent(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "[QA] Missing activity target"})
        task = self.env["project.task"].create({"name": "[QA] Stale follow-up", "project_id": project.id})
        activity = task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        # Deliberately seed a dangling pseudo-reference in this disposable fixture.
        # Native writes would recompute the missing parent's display name first.
        self.env.flush_all()
        self.cr.execute("UPDATE mail_activity SET res_id = %s WHERE id = %s", [2147483647, activity.id])
        activity.invalidate_recordset(["res_id"])
        with self.assertRaisesRegex(AccessError, "business record is unavailable"), self.cr.savepoint():
            activity.with_user(agent.user_id).action_done()
        self.assertTrue(activity.active)

    def test_project_agent_edits_one_activity_without_completing_it(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "[QA] Activity editing"})
        task = self.env["project.task"].create({"name": "[QA] Follow up", "project_id": project.id})
        activity = task.activity_schedule("mail.mail_activity_data_todo", user_id=agent.user_id.id)
        unrelated = task.activity_schedule("mail.mail_activity_data_todo", user_id=agent.user_id.id)
        deadline = fields.Date.today() + datetime.timedelta(days=7)
        original_messages = task.message_ids.ids
        values = {"date_deadline": str(deadline), "summary": "Updated follow up", "note": "<p>New context</p>", "user_id": self.owner.id}
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent, model_name="project.task", method_name="mcp_update_activity", kwargs={},
        )
        self.assertEqual(access, "write")
        task.with_user(agent.user_id).mcp_update_activity(activity.id, values)
        self.assertEqual(activity.date_deadline, deadline)
        self.assertEqual(activity.summary, values["summary"])
        self.assertEqual(activity.user_id, self.owner)
        self.assertTrue(activity.active)
        self.assertFalse(activity.date_done)
        self.assertEqual(task.message_ids.ids, original_messages)
        self.assertNotEqual(unrelated.summary, values["summary"])
        with self.assertRaises(AccessError):
            task.with_user(agent.user_id).mcp_update_activity(activity.id, {"res_id": unrelated.res_id})
        with self.assertRaises(AgentPolicyAccessError):
            activity.with_user(agent.user_id).unlink()
        agent.with_user(self.owner).write({"read_only_group_ids": [Command.set(group.ids)]})
        with self.assertRaises(AgentPolicyAccessError):
            task.with_user(agent.user_id).mcp_update_activity(activity.id, {"summary": "Denied"})

    def test_project_agent_archive_is_reversible_and_preserves_history(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "[QA] Archive project"})
        task = self.env["project.task"].create({"name": "[QA] Archive task", "project_id": project.id})
        task.message_post(body="Synthetic history retained")
        messages = task.message_ids.ids
        child = self.env["project.task"].create({
            "name": "[QA] Hidden subtask", "parent_id": task.id,
            "project_id": project.id, "display_in_project": False,
        })
        attachment = self.env["ir.attachment"].create({
            "name": "[QA] Synthetic history.txt", "res_model": "project.task", "res_id": task.id,
            "raw": b"SYNTHETIC\n", "mimetype": "text/plain",
        })
        self.assertEqual(attachment.raw.content, b"SYNTHETIC\n")
        self.assertTrue(attachment.checksum)
        checksum = attachment.checksum
        for record in (task, project):
            access = UslAgentJson2Controller._check_agent_call(
                agent=agent, model_name=record._name, method_name="action_archive", kwargs={},
            )
            self.assertEqual(access, "write")
            record.with_user(agent.user_id).action_archive()
            self.assertFalse(record.active)
            self.assertFalse(child.active)
            record.with_user(agent.user_id).action_unarchive()
            self.assertTrue(record.active)
        child.with_user(agent.user_id).action_unarchive()
        self.assertTrue(child.active)
        self.assertTrue(attachment.exists())
        attachment.invalidate_recordset(["raw", "checksum"])
        self.assertEqual(attachment.checksum, checksum)
        self.assertEqual(attachment.raw.content, b"SYNTHETIC\n")
        self.assertEqual(attachment.res_id, task.id)
        self.assertEqual(task.message_ids.ids, messages)

    def test_agent_activity_edit_refuses_other_tasks_and_companies(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "[QA] Activity boundary", "company_id": self.company.id})
        task = self.env["project.task"].create({"name": "[QA] Accessible", "project_id": project.id})
        other_task = task.copy({"name": "[QA] Other task"})
        activity = other_task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        with self.assertRaises(AccessError):
            task.with_user(agent.user_id).mcp_update_activity(activity.id, {"summary": "Wrong task"})
        foreign_project = self.env["project.project"].with_company(self.other_company).create({
            "name": "[QA] Other company", "company_id": self.other_company.id,
        })
        foreign_task = self.env["project.task"].with_company(self.other_company).create({
            "name": "[QA] Company boundary", "project_id": foreign_project.id,
        })
        foreign_activity = foreign_task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        with self.assertRaises(AccessError):
            foreign_task.with_user(agent.user_id).with_context(allowed_company_ids=self.company.ids).mcp_update_activity(
                foreign_activity.id, {"summary": "Wrong company"},
            )
        with self.assertRaises(AccessError):
            foreign_project.with_user(agent.user_id).with_context(allowed_company_ids=self.company.ids).action_archive()
        self.assertTrue(foreign_project.active)
        self.assertNotEqual(activity.summary, "Wrong task")
        self.assertNotEqual(foreign_activity.summary, "Wrong company")
        agent.with_user(self.owner).write({"read_only_group_ids": [Command.set(group.ids)]})
        with self.assertRaises(AgentPolicyAccessError):
            UslAgentJson2Controller._check_agent_call(
                agent=agent, model_name="project.task", method_name="action_archive", kwargs={},
            )

    def test_project_agent_reschedules_activity_through_business_record_authority(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(project_manager.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].create({"name": "Agent reschedule project"})
        task = self.env["project.task"].create({"name": "Agent reschedule task", "project_id": project.id})
        other_task = task.copy({"name": "Unrelated activity task"})
        activity = task.activity_schedule("mail.mail_activity_data_call", user_id=agent.user_id.id)
        unrelated = other_task.activity_schedule("mail.mail_activity_data_call", user_id=agent.user_id.id)
        before = unrelated.date_deadline
        deadline = fields.Date.today() + datetime.timedelta(days=7)
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent, model_name="project.task", method_name="activity_reschedule", kwargs={},
        )
        self.assertEqual(access, "write")
        context = UslAgentJson2Controller._agent_call_context(
            context={}, agent=agent, model_name="project.task", method_name="activity_reschedule", access=access,
        )
        result = task.with_user(agent.user_id).with_context(context).activity_reschedule(
            ["mail.mail_activity_data_call"], date_deadline=deadline, new_user_id=self.owner.id,
        )
        self.env.flush_all()
        self.env.cr.precommit.run()
        self.assertEqual(result.ids, activity.ids)
        self.assertEqual(activity.date_deadline, deadline)
        self.assertEqual(activity.user_id, self.owner)
        self.assertEqual(unrelated.date_deadline, before)
        self.assertEqual(unrelated.user_id, agent.user_id)

        agent.with_user(self.owner).write({"read_only_group_ids": [Command.set(project_manager.ids)]})
        with self.assertRaises(AgentPolicyAccessError):
            task.with_user(agent.user_id).activity_reschedule(
                ["mail.mail_activity_data_call"], date_deadline=deadline,
            )

    def _writable_project_agent(self):
        agent = self._create_agent()
        group = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        return agent, group

    def _agent_web_save(self, agent, activity, values):
        """Replay the MCP's odoo_update_records call: JSON-2 gate, then web_save."""
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent, model_name="mail.activity", method_name="web_save", kwargs={},
        )
        context = UslAgentJson2Controller._agent_call_context(
            context={"allowed_company_ids": self.company.ids},
            agent=agent, model_name="mail.activity", method_name="web_save", access=access,
        )
        return activity.with_user(agent.user_id).with_context(context).web_save(
            values,
            specification={"summary": {}, "note": {}, "date_deadline": {}, "user_id": {}},
        )

    def test_agent_edits_its_own_and_its_owner_activities_natively(self):
        agent, _group = self._writable_project_agent()
        project = self.env["project.project"].create({"name": "[QA] Native activity edit"})
        task = self.env["project.task"].create({"name": "[QA] Registre", "project_id": project.id})
        own = task.with_user(agent.user_id).with_context(
            allowed_company_ids=self.company.ids,
        ).activity_schedule("mail.mail_activity_data_todo", user_id=agent.user_id.id, summary="Agent")
        owners = task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id, summary="Owner")
        self.assertEqual(own.create_uid, agent.user_id)
        deadline = fields.Date.today() + datetime.timedelta(days=3)
        result = self._agent_web_save(agent, own, {
            "date_deadline": str(deadline), "summary": "Moved earlier", "note": "<p>Relevé</p>",
        })
        self.assertEqual(result[0]["summary"], "Moved earlier")
        self.assertEqual(own.date_deadline, deadline)
        self.assertIn("Relevé", str(own.note))
        self.assertTrue(own.active)
        self.assertFalse(own.date_done)
        self._agent_web_save(agent, owners, {"date_deadline": str(deadline), "user_id": agent.user_id.id})
        self.assertEqual(owners.date_deadline, deadline)
        self.assertEqual(owners.user_id, agent.user_id)
        self.assertEqual(owners.create_uid, self.env.user)

    def test_agent_native_activity_edit_keeps_business_record_authority(self):
        agent, group = self._writable_project_agent()
        project = self.env["project.project"].create({"name": "[QA] Activity authority"})
        task = self.env["project.task"].create({"name": "[QA] Accessible", "project_id": project.id})
        activity = task.activity_schedule("mail.mail_activity_data_todo", user_id=agent.user_id.id)
        foreign_project = self.env["project.project"].with_company(self.other_company).create({
            "name": "[QA] Other company", "company_id": self.other_company.id,
        })
        foreign_task = self.env["project.task"].with_company(self.other_company).create({
            "name": "[QA] Other company task", "project_id": foreign_project.id,
        })
        foreign = foreign_task.activity_schedule("mail.mail_activity_data_todo", user_id=agent.user_id.id)
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._agent_web_save(agent, foreign, {"summary": "Wrong company"})
        self.assertNotEqual(foreign.summary, "Wrong company")
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._agent_web_save(agent, activity, {"res_id": foreign_task.id})
        self.assertEqual(activity.res_id, task.id)
        partner_activity = self.owner.partner_id.activity_schedule(
            "mail.mail_activity_data_todo", user_id=agent.user_id.id,
        )
        with self.assertRaises(AgentPolicyAccessError), self.cr.savepoint():
            self._agent_web_save(agent, partner_activity, {"summary": "No contact delegation"})
        with self.assertRaises(AgentPolicyAccessError), self.cr.savepoint():
            activity.with_user(agent.user_id).unlink()
        evidence = self.env["ir.attachment"].create({
            "name": "[QA] Other app evidence.txt", "res_model": "res.partner",
            "res_id": self.owner.partner_id.id, "raw": b"SYNTHETIC\n", "mimetype": "text/plain",
        })
        for values in (
            {"attachment_ids": [Command.update(evidence.id, {"public": True, "raw": b"FORGED\n"})]},
            {"attachment_ids": [Command.create({"name": "[QA] Nested.txt", "raw": b"X"})]},
            {"attachment_ids": [Command.link(evidence.id)]},
        ):
            with self.subTest(values=list(values)), self.assertRaises(AgentPolicyAccessError), self.cr.savepoint():
                self._agent_web_save(agent, activity, {"summary": "Nested write", **values})
        evidence.invalidate_recordset(["public", "raw"])
        self.assertFalse(evidence.public)
        self.assertEqual(evidence.raw.content, b"SYNTHETIC\n")
        self.assertFalse(activity.attachment_ids)
        self.assertNotEqual(activity.summary, "Nested write")
        contacts = self.env.ref("base.group_partner_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set((group | contacts).ids)],
            "read_only_group_ids": [Command.set(group.ids)],
        })
        with self.assertRaises(AgentPolicyAccessError), self.cr.savepoint():
            self._agent_web_save(agent, activity, {"summary": "Writable elsewhere only"})
        self.assertNotEqual(activity.summary, "Writable elsewhere only")
        owners = task.activity_schedule("mail.mail_activity_data_todo", user_id=self.owner.id)
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["ir.attachment"].with_user(agent.user_id).with_context(
                allowed_company_ids=self.company.ids,
            ).create({
                "name": "[QA] Not on this activity.txt", "res_model": "mail.activity",
                "res_id": owners.id, "raw": b"SYNTHETIC\n", "mimetype": "text/plain",
            })
        self.assertFalse(self.env["ir.attachment"].search_count([
            ("res_model", "=", "mail.activity"), ("res_id", "=", owners.id),
        ]))
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(group.ids)],
            "read_only_group_ids": [Command.set(group.ids)],
        })
        with self.assertRaises(AgentPolicyAccessError), self.cr.savepoint():
            self._agent_web_save(agent, activity, {"summary": "Read-only Agent"})
        self.assertNotEqual(activity.summary, "Read-only Agent")

    def test_agent_activity_reschedule_requires_access_to_business_record(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write({
            "delegated_group_ids": [Command.set(project_manager.ids)],
            "read_only_group_ids": [Command.clear()],
        })
        project = self.env["project.project"].with_company(self.other_company).create({
            "name": "Other company reschedule", "company_id": self.other_company.id,
        })
        task = self.env["project.task"].with_company(self.other_company).create({
            "name": "Other company task", "project_id": project.id,
        })
        with self.assertRaises(AccessError):
            task.with_user(agent.user_id).with_context(allowed_company_ids=self.company.ids).activity_reschedule(
                ["mail.mail_activity_data_call"], date_deadline=fields.Date.today(),
            )

    def test_project_agent_creates_task_with_followers_and_personal_stage(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        agent.with_user(self.owner).write(
            {
                "delegated_group_ids": [Command.set(project_manager.ids)],
                "read_only_group_ids": [Command.clear()],
            },
        )
        project = self.env["project.project"].create({"name": "Agent create project"})
        access = UslAgentJson2Controller._check_agent_call(
            agent=agent,
            model_name="project.task",
            method_name="create",
            kwargs={},
        )
        context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=agent,
            model_name="project.task",
            method_name="create",
            access=access,
        )

        task = self.env["project.task"].with_user(agent.user_id).with_context(
            context,
        ).create(
            {
                "name": "Created by governed Agent",
                "project_id": project.id,
                "user_ids": [Command.set(agent.user_id.ids)],
            },
        )
        self.env.flush_all()
        self.env.cr.precommit.run()

        self.assertEqual(task.create_uid, agent.user_id)
        self.assertTrue(task.message_follower_ids)
        self.assertTrue(
            self.env["project.task.stage.personal"].sudo().search_count(
                [("user_id", "=", agent.user_id.id), ("task_id", "=", task.id)],
            ),
        )

    def test_activity_completion_denies_agent_without_business_write(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        project = self.env["project.project"].create({"name": "Read-only activity project"})
        task = self.env["project.task"].create(
            {"name": "Read-only activity task", "project_id": project.id},
        )
        activity = task.activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=agent.user_id.id,
        )
        context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=agent,
            model_name="mail.activity",
            method_name="action_feedback",
            access="collaboration",
        )

        with self.assertRaises(AgentPolicyAccessError):
            activity.with_user(agent.user_id).with_context(context).action_feedback()
        self.assertTrue(activity.exists())

    def test_active_agent_submits_atomic_low_trust_feedback(self):
        agent = self._create_agent()
        project = self.env["project.project"].create({"name": "[QA] Feedback board"})
        stage = self.env["project.task.type"].create(
            {"name": "Inbox", "sequence": 0, "project_ids": [Command.set(project.ids)]},
        )
        self.env["project.tags"].create({"name": "MCP"})
        self.env["project.tags"].create({"name": "Agent Feedback"})
        self.env["project.tags"].create({"name": "Bug"})
        context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=agent,
            model_name="usl.agent",
            method_name="submit_mcp_feedback",
            access="collaboration",
        )
        values = {
            "category": "bug",
            "impact": "major",
            "title": "Escaped <feedback>",
            "summary": "A structured failure was observed.",
            "affected_tool": "odoo_call_method",
            "expected_behavior": "The action succeeds.",
            "actual_behavior": "The action was denied.",
            "reproduction_steps": ["Call the tool", "Observe the denial"],
            "workaround": "Use a human session.",
            "correlation_id": "corr-test",
        }
        environment = {
            "USL_MCP_FEEDBACK_PROJECT_ID": str(project.id),
            "USL_MCP_FEEDBACK_STAGE_ID": str(stage.id),
            "USL_RELEASE_COMMIT": "c" * 40,
        }
        with patch.object(agent_feedback_module.os, "getenv", side_effect=environment.get):
            result = self.env["usl.agent"].with_user(agent.user_id).with_context(
                context,
            ).submit_mcp_feedback(
                values,
                {
                    "mcp_server_version": "1.1.0",
                    "mcp_commit": "a" * 40,
                    "gitops_commit": "b" * 40,
                },
            )

        task = self.env["project.task"].sudo().browse(result["task_id"])
        self.assertEqual(task.project_id, project)
        self.assertEqual(task.stage_id, stage)
        self.assertEqual(task.name, "[Agent feedback] Escaped <feedback>")
        self.assertIn("[agent-feedback]", task.description)
        self.assertIn("a" * 40, task.description)
        self.assertIn("b" * 40, task.description)
        self.assertIn("c" * 40, task.description)
        self.assertEqual(set(task.tag_ids.mapped("name")), {"MCP", "Agent Feedback", "Bug"})
        self.assertTrue(task.message_ids.filtered(lambda message: "[agent-feedback]" in message.body))

    def test_feedback_rejects_suspended_agent_and_incomplete_bug(self):
        agent = self._create_agent()
        with self.assertRaises(ValidationError):
            self.env["usl.agent"].with_user(agent.user_id).submit_mcp_feedback(
                {
                    "category": "bug",
                    "impact": "major",
                    "title": "Incomplete",
                    "summary": "Missing reproduction details",
                },
            )
        agent.with_user(self.owner).action_suspend()
        with self.assertRaises(AgentPolicyAccessError):
            self.env["usl.agent"].with_user(agent.user_id).submit_mcp_feedback(
                {
                    "category": "feature_request",
                    "impact": "suggestion",
                    "title": "No longer active",
                    "summary": "Suspended Agents cannot submit.",
                },
            )

    def _submit_feedback(self, agent, project, stage, *, call_context=None, **values):
        context = UslAgentJson2Controller._agent_call_context(
            context=call_context or {},
            agent=agent,
            model_name="usl.agent",
            method_name="submit_mcp_feedback",
            access="collaboration",
        )
        environment = {
            "USL_MCP_FEEDBACK_PROJECT_ID": str(project),
            "USL_MCP_FEEDBACK_STAGE_ID": str(stage),
        }
        with patch.object(agent_feedback_module.os, "getenv", side_effect=lambda name, default=None: environment.get(name, default)):
            return self.env["usl.agent"].with_user(agent.user_id).with_context(context).submit_mcp_feedback({
                "category": "usability",
                "impact": "minor",
                "title": "Synthetic feedback",
                "summary": "A made-up observation.",
                **values,
            })

    def test_feedback_destination_follows_ids_when_names_and_company_change(self):
        agent = self._create_agent()
        company = self.env["res.company"].create({"name": "Feedback Board Company"})
        # The Agent has no access to this company or to this private board.
        project = self.env["project.project"].create({
            "name": "[QA] Feedback board",
            "company_id": company.id,
            "privacy_visibility": "followers",
        })
        stage = self.env["project.task.type"].create(
            {"name": "Inbox", "project_ids": [Command.set(project.ids)]},
        )
        self.assertNotIn(company, agent.user_id.company_ids)
        self._submit_feedback(agent, project.id, stage.id)
        project.name = "[QA] Renamed board"
        stage.name = "New"
        result = self._submit_feedback(agent, project.id, stage.id)
        task = self.env["project.task"].browse(result["task_id"])
        self.assertEqual((task.project_id, task.stage_id), (project, stage))
        # The submission opens nothing else: the board stays closed to the Agent.
        with self.assertRaises(AccessError):
            project.with_user(agent.user_id).check_access("read")
        with self.assertRaises(AccessError):
            task.with_user(agent.user_id).check_access("read")

    def test_feedback_leaves_a_private_board_of_the_same_company_closed(self):
        # An Agent also sees what its owner sees, so this owner manages no project.
        project_user = self.env.ref("project.group_project_user")
        owner = self._create_user("agent.project.owner", self.group_user, project_user)
        agent = self.env["usl.agent"].with_user(self.owner).create({
            "name": "Project Agent",
            "purpose": "Exercise feedback without access to the board.",
            "owner_id": owner.id,
            "company_id": self.company.id,
            "company_ids": [Command.set(self.company.ids)],
            "delegated_group_ids": [Command.set(project_user.ids)],
            "access_mode": "read_write",
        })
        project = self.env["project.project"].create({
            "name": "[QA] Private board",
            "company_id": self.company.id,
            "privacy_visibility": "followers",
        })
        stage = self.env["project.task.type"].create(
            {"name": "Inbox", "project_ids": [Command.set(project.ids)]},
        )
        partner = agent.user_id.partner_id
        parent = self.env["project.task"].create({"name": "[QA] Parent", "project_id": project.id})
        self.assertTrue(
            self.env["project.task"].with_user(agent.user_id).has_access("read"),
            "The Agent needs the model access, or the next checks prove nothing.",
        )
        self.assertFalse(project.with_user(agent.user_id).has_access("read"))
        # A real Agent user is committed long before its call: leave no computed
        # value of the new user pending, or the call would write it as the Agent.
        self.env.flush_all()
        for call_context in (
            {},
            # The caller sends the RPC context. It must change nothing.
            {
                "default_user_ids": agent.user_id.ids,
                "default_parent_id": parent.id,
                "usl_feedback_direct_create": True,
            },
        ):
            with self.subTest(call_context=call_context):
                result = self._submit_feedback(agent, project.id, stage.id, call_context=call_context)
                task = self.env["project.task"].browse(result["task_id"])
                self.assertEqual((task.project_id, task.stage_id), (project, stage))
                self.assertFalse(task.parent_id)
                for record in (project, task):
                    with self.assertRaises(AccessError):
                        record.with_user(agent.user_id).check_access("read")
                self.assertFalse(task.user_ids)
                self.assertNotIn(partner, task.message_partner_ids | project.message_partner_ids)

    def _feedback_board(self):
        board = self.env.ref("usl_feedback.project_product_feedback", raise_if_not_found=False)
        if not board:
            self.skipTest("usl_feedback is not installed")
        return board

    def test_feedback_reaches_the_product_feedback_board_for_each_category(self):
        board = self._feedback_board()
        agent = self._create_agent()
        runs = self.env["usl.feedback.agent.run"]
        before = runs.search_count([])
        bug = {
            "expected_behavior": "The action succeeds.",
            "actual_behavior": "The action was denied.",
            "reproduction_steps": ["Call the tool"],
        }
        for stage_xmlid in ("stage_feedback_new", "stage_feedback_triaged"):
            stage = self.env.ref(f"usl_feedback.{stage_xmlid}")
            for category, card_category, details in (
                ("bug", "bug", bug),
                ("feature_request", "improvement", {}),
                ("documentation_gap", "improvement", {}),
                ("usability", "ux", {}),
            ):
                with self.subTest(stage=stage_xmlid, category=category):
                    result = self._submit_feedback(
                        agent, board.id, stage.id, category=category, **details,
                    )
                    self.assertEqual((result["project_id"], result["stage_id"]), (board.id, stage.id))
                    task = self.env["project.task"].browse(result["task_id"])
                    self.assertEqual((task.project_id, task.stage_id), (board, stage))
                    self.assertEqual(task.usl_feedback_category, card_category)
                    self.assertEqual(task.usl_feedback_reporter_id, agent.user_id)
                    self.assertEqual(task.usl_feedback_company_id, agent.company_id)
                    self.assertEqual(task.usl_feedback_agent_state, "triaged")
                    self.assertFalse(task.usl_feedback_context_included)
                    self.assertFalse(task.company_id)
                    self.assertFalse(task.user_ids)
                    # The native path subscribes the reporter, and nobody else.
                    self.assertEqual(task.message_partner_ids, agent.user_id.partner_id)
                    self.assertIn("Low-trust report", task.description)
                    self.assertTrue(task.message_ids.filtered(
                        lambda message: "[agent-feedback]" in message.body,
                    ))
        self.assertEqual(runs.search_count([]), before, "The feedback assistant must not start.")

    def test_feedback_refuses_another_feedback_board(self):
        shipped = self._feedback_board()
        agent = self._create_agent()
        board = self.env["project.project"].create(
            {"name": "[QA] Second feedback board", "usl_feedback_project": True},
        )
        stage = self.env["project.task.type"].create(
            {"name": "Inbox", "project_ids": [Command.set((board | shipped).ids)]},
        )
        tasks = self.env["project.task"].with_context(active_test=False)
        before = tasks.search_count([])
        with self.assertRaisesRegex(UserError, "Product Feedback"):
            self._submit_feedback(agent, board.id, stage.id)
        self.assertEqual(tasks.search_count([]), before)

    def test_feedback_refuses_a_destination_the_operator_did_not_configure(self):
        agent = self._create_agent()
        projects = self.env["project.project"].create([
            {"name": "[QA] Feedback board"},
            {"name": "[QA] Other board"},
        ])
        stage, other_stage, loose_stage = self.env["project.task.type"].create([
            {"name": "Inbox", "project_ids": [Command.set(projects[0].ids)]},
            {"name": "Inbox", "project_ids": [Command.set(projects[1].ids)]},
            {"name": "Inbox", "project_ids": False, "user_id": False},
        ])
        before = self.env["project.task"].with_context(active_test=False).search_count([])
        for project_id, stage_id in (
            ("", ""),
            (projects[0].id, ""),
            ("\u00b2", stage.id),
            (projects[0].id, "\u00b2"),
            (projects[0].id, other_stage.id),
            (projects[0].id, loose_stage.id),
        ):
            with self.subTest(project=project_id, stage=stage_id), self.assertRaises(UserError):
                self._submit_feedback(agent, project_id, stage_id)
        # The caller has no field to name a destination.
        for field in ("project_id", "stage_id"):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self._submit_feedback(agent, projects[0].id, stage.id, **{field: projects[1].id})
        projects[0].active = False
        with self.assertRaises(UserError):
            self._submit_feedback(agent, projects[0].id, stage.id)
        self.assertEqual(
            self.env["project.task"].with_context(active_test=False).search_count([]), before,
        )

    def test_feedback_requires_authenticated_root_scope_and_strict_fields(self):
        agent = self._create_agent()
        project = self.env["project.project"].create({"name": "[QA] Feedback board"})
        stage = self.env["project.task.type"].create(
            {"name": "Inbox", "sequence": 0, "project_ids": [Command.set(project.ids)]},
        )
        feedback = {
            "category": "feature_request",
            "impact": "suggestion",
            "title": "Strict feedback",
            "summary": "Reject fields outside the public contract.",
        }
        environment = {
            "USL_MCP_FEEDBACK_PROJECT_ID": str(project.id),
            "USL_MCP_FEEDBACK_STAGE_ID": str(stage.id),
        }
        with patch.object(agent_feedback_module.os, "getenv", side_effect=environment.get):
            with self.assertRaises(AgentPolicyAccessError):
                self.env["usl.agent"].with_user(agent.user_id).submit_mcp_feedback(feedback)
            context = UslAgentJson2Controller._agent_call_context(
                context={},
                agent=agent,
                model_name="usl.agent",
                method_name="submit_mcp_feedback",
                access="collaboration",
            )
            with self.assertRaises(ValidationError):
                self.env["usl.agent"].with_user(agent.user_id).with_context(
                    context,
                ).submit_mcp_feedback({**feedback, "unexpected": "rejected"})
            with self.assertRaises(ValidationError):
                self.env["usl.agent"].with_user(agent.user_id).with_context(
                    context,
                ).submit_mcp_feedback(feedback, {"unexpected": "rejected"})

    def test_every_collaboration_action_uses_a_governed_shared_primitive(self):
        policy = load_agent_readonly_policy()
        parsed = {
            action_key.removeprefix("rpc:").rsplit(".", 1)[1]
            for action_key in policy.collaboration_actions
        }
        models = {
            action_key.removeprefix("rpc:").rsplit(".", 1)[0]
            for action_key in policy.collaboration_actions
        }
        self.assertTrue(policy.collaboration_actions)
        self.assertTrue(models)
        self.assertEqual(
            parsed,
            {
                "activity_schedule",
                "action_done_schedule_next",
                "action_feedback",
                "action_feedback_schedule_next",
                "mcp_create_download_grant",
                "mcp_revise_own_message",
                "mcp_revoke_download_grant",
                "message_post",
                "message_subscribe",
                "message_unsubscribe",
                "report_client_load",
                "report_client_toggle_group",
                "report_client_export",
                "submit_mcp_feedback",
            },
        )
        for action_key in policy.collaboration_actions:
            model_name, method_name = action_key.removeprefix("rpc:").rsplit(".", 1)
            with self.subTest(action_key=action_key):
                self.assertIn(model_name, self.env)
                self.assertTrue(hasattr(self.env[model_name], method_name))

        message_notify_actions = {
            action_key
            for action_key in policy.write_actions
            if action_key.endswith(".message_notify")
        }
        self.assertTrue(message_notify_actions)
        self.assertTrue(message_notify_actions.isdisjoint(policy.collaboration_actions))
        for action_key in message_notify_actions:
            model_name = action_key.removeprefix("rpc:").rsplit(".", 1)[0]
            with self.subTest(action_key=action_key):
                self.assertIn(model_name, self.env)
                self.assertTrue(hasattr(self.env[model_name], "message_notify"))

    def test_agent_cannot_administer_identities_or_irreversible_actions(self):
        agent = self._create_agent()
        with self.assertRaises(AgentPolicyAccessError) as denied:
            self.other_user.with_user(agent.user_id).write({"name": "Escalated"})
        self.assertEqual(denied.exception.context["usl_code"], "agent_irreversible_action_denied")
        with self.assertRaises(AgentPolicyAccessError) as denied:
            self.env["res.groups"].with_user(agent.user_id).create({"name": "Escalation"})
        self.assertEqual(denied.exception.context["usl_code"], "approval_required")
        with self.assertRaises(AgentPolicyAccessError) as denied:
            self.env["ir.model.access"].with_user(agent.user_id).create(
                {
                    "name": "Escalated model access",
                    "model_id": self.env["ir.model"]._get_id("res.users"),
                    "perm_read": True,
                },
            )
        self.assertEqual(denied.exception.context["usl_code"], "approval_required")

    def test_owner_loss_shrinks_and_never_reexpands_agent(self):
        agent = self._create_agent()
        self.owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write(
            {"group_ids": [Command.set([self.group_user.id])]},
        )
        self.assertNotIn(self.group_settings, agent.delegated_group_ids)
        self.assertFalse(agent.user_id.has_group("base.group_system"))
        self.assertTrue(agent.authority_reduced_at)
        identity = self.env["usl.agent"].with_user(agent.user_id).current_identity()
        self.assertTrue(identity["agent"]["authority_reduced"])
        self.owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write(
            {"group_ids": [Command.set([self.group_settings.id])]},
        )
        self.assertNotIn(self.group_settings, agent.delegated_group_ids)
        agent.with_user(self.owner).action_acknowledge_authority_reduction()
        self.assertFalse(agent.authority_reduced_at)

    def test_partial_owner_loss_keeps_operations_inside_reduced_scope(self):
        agent = self._create_agent()
        project_manager = self.env.ref("project.group_project_manager")
        accounting_manager = self.env.ref("account.group_account_manager")
        agent.with_user(self.owner).write(
            {"delegated_group_ids": [Command.set((project_manager | accounting_manager).ids)]},
        )

        self.owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write(
            {"group_ids": [Command.set((self.group_user | accounting_manager).ids)]},
        )

        identity = self.env["usl.agent"].with_user(agent.user_id).current_identity()
        self.assertTrue(identity["agent"]["authority_reduced"])
        self.assertNotIn(project_manager, agent.delegated_group_ids)
        self.assertIn(accounting_manager, agent.delegated_group_ids)
        with self.assertRaises(AccessError):
            self.env["project.task"].with_user(agent.user_id).create({"name": "Denied"})
        self.env["account.move"].with_user(agent.user_id).search([], limit=1)

    def test_agent_api_document_policy_reports_effective_access(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        partner_model = self.env["res.partner"].with_user(agent.user_id)
        access = partner_model._api_doc_access()
        self.assertTrue(access["read"])
        self.assertFalse(access["create"])
        self.assertFalse(access["write"])
        self.assertFalse(access["unlink"])
        self.assertTrue(partner_model._api_doc_public_method_allowed("message_post"))
        self.assertFalse(partner_model._api_doc_public_method_allowed("write"))

    def test_agent_api_index_scope_saves_queries_without_changing_decisions(self):
        agent = self._create_agent()
        agent.with_user(self.owner).action_grant_all_read()
        partner_model = self.env["res.partner"].with_user(agent.user_id)
        methods = ("message_post", "write") * 10
        cr = self.env.cr
        self.env.flush_all()
        # Warm the ORM caches first, otherwise the second measured loop wins
        # on cache hits alone and the comparison proves nothing.
        for method in methods:
            partner_model._api_doc_public_method_allowed(method)

        before = cr.sql_log_count
        unscoped = [partner_model._api_doc_public_method_allowed(m) for m in methods]
        unscoped_queries = cr.sql_log_count - before

        before = cr.sql_log_count
        with api_doc_index_scope():
            scoped = [partner_model._api_doc_public_method_allowed(m) for m in methods]
        scoped_queries = cr.sql_log_count - before

        self.assertEqual(scoped, unscoped)
        self.assertLess(scoped_queries, unscoped_queries)

    def test_agent_api_index_scope_does_not_outlive_the_build(self):
        calls = []

        def lookup():
            calls.append(1)
            return len(calls)

        with api_doc_index_scope():
            self.assertEqual(api_doc_index_lookup("key", lookup), 1)
            self.assertEqual(api_doc_index_lookup("key", lookup), 1)
        self.assertEqual(api_doc_index_lookup("key", lookup), 2)
        self.assertEqual(api_doc_index_lookup("key", lookup), 3)

    def test_agent_api_document_cache_varies_by_access_and_company(self):
        agent = self._create_agent()
        partner_model = self.env["res.partner"].with_user(agent.user_id)
        initial = partner_model._api_doc_cache_vary()
        agent.with_context(usl_agent_profile_change=True).write(
            {"read_only_group_ids": [Command.set(agent.delegated_group_ids.ids)]},
        )
        read_only = partner_model._api_doc_cache_vary()
        self.assertNotEqual(initial, read_only)
        agent.with_user(self.owner).write({"company_ids": [Command.set([self.company.id])]})
        self.assertNotEqual(read_only, partner_model._api_doc_cache_vary())

    def test_agent_and_audit_searches_respect_active_companies(self):
        local_agent = self._create_agent()
        foreign_agent = self.env["usl.agent"].with_user(self.owner).create(
            {
                "name": "Other-company Agent",
                "purpose": "Prove the global company boundary.",
                "owner_id": self.owner.id,
                "company_id": self.other_company.id,
                "company_ids": [Command.set([self.other_company.id])],
            },
        )
        local_key = self._generate_key(local_agent)
        foreign_key = self._generate_key(foreign_agent)
        local_credential = local_agent.credential_ids
        foreign_credential = foreign_agent.credential_ids
        local_event = self.env["usl.audit.event"]._record_event(
            {
                "actor_id": self.owner.id,
                "actor_is_agent": False,
                "owner_id": self.owner.id,
                "company_id": self.company.id,
                "event_type": "api_call",
                "model_name": "res.partner",
                "operation": "read",
                "action_name": "Local read",
                "origin": "test",
            },
        )
        foreign_event = self.env["usl.audit.event"]._record_event(
            {
                "actor_id": self.owner.id,
                "actor_is_agent": False,
                "owner_id": self.owner.id,
                "company_id": self.other_company.id,
                "event_type": "api_call",
                "model_name": "res.partner",
                "operation": "read",
                "action_name": "Foreign read",
                "origin": "test",
            },
        )
        owner_env = self.env(user=self.owner, context={"allowed_company_ids": [self.company.id]})

        visible_agents = owner_env["usl.agent"].search(
            [("id", "in", (local_agent | foreign_agent).ids)],
        )
        visible_events = owner_env["usl.audit.event"].search(
            [("id", "in", (local_event | foreign_event).ids)],
        )
        visible_credentials = owner_env["usl.agent.credential"].search(
            [("id", "in", (local_credential | foreign_credential).ids)],
        )

        self.assertEqual(visible_agents, local_agent)
        self.assertEqual(visible_events, local_event)
        self.assertEqual(visible_credentials, local_credential)
        self.assertTrue(local_key)
        self.assertTrue(foreign_key)

    def test_new_owner_access_requires_read_profile_reapplication(self):
        owner = self._create_user("agent.profile.reapply.owner", self.group_user)
        agent = self.env["usl.agent"].with_user(owner).create(
            {
                "name": "Profile reapplication Agent",
                "purpose": "Prove new owner access does not expand automatically.",
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
            },
        )
        settings = self.env["res.config.settings"].with_user(agent.user_id)
        self.assertFalse(settings.has_access("read"))

        owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write(
            {"group_ids": [Command.set([self.group_settings.id])]},
        )

        self.assertNotIn(self.group_settings, agent.delegated_group_ids)
        self.assertTrue(agent.read_profile_update_available)
        self.assertFalse(settings.has_access("read"))

        agent.with_user(owner).action_grant_all_read()
        self.assertIn(self.group_settings, agent.delegated_group_ids)
        self.assertTrue(settings.has_access("read"))

    def test_owner_company_loss_shrinks_agent(self):
        agent = self._create_agent()
        self.owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write(
            {
                "company_id": self.company.id,
                "company_ids": [Command.set([self.company.id])],
            },
        )
        self.assertEqual(agent.company_ids, self.company)
        self.assertEqual(agent.user_id.company_ids, self.company)

    def test_owner_deactivation_suspends_without_automatic_reactivation(self):
        agent = self._create_agent()
        self.owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write({"active": False})
        self.assertEqual(agent.state, "suspended")
        self.assertFalse(agent.user_id.active)
        self.owner.with_user(SUPERUSER_ID).with_context(usl_agent_provisioning=True).write({"active": True})
        self.assertEqual(agent.state, "suspended")
        self.assertFalse(agent.user_id.active)

    def test_administrator_transfer_restricts_to_new_owner(self):
        agent = self._create_agent()
        wizard = self.env["usl.agent.transfer.wizard"].with_user(self.owner).create(
            {"agent_id": agent.id, "new_owner_id": self.other_user.id},
        )
        UslAgentTransferWizard.action_transfer.__wrapped__(wizard)
        self.assertEqual(agent.owner_id, self.other_user)
        self.assertEqual(agent.company_ids, self.company)
        self.assertNotIn(self.group_settings, agent.delegated_group_ids)
        self.assertTrue(agent.authority_reduced_at)

    def _generate_key(self, agent, *, name="MCP", duration="365"):
        wizard = self.env["usl.agent.key.wizard"].with_user(self.owner).create(
            {"agent_id": agent.id, "name": name, "duration": duration},
        )
        action = UslAgentKeyWizard.action_generate.__wrapped__(wizard)
        return action["context"]["default_key"]

    def test_agent_keys_default_to_one_year(self):
        agent = self._create_agent()
        before = fields.Datetime.now()
        self._generate_key(agent)
        credential = agent.credential_ids
        self.assertLessEqual(
            credential.expiration_date,
            before + datetime.timedelta(days=365, minutes=1),
        )
        self.assertGreaterEqual(
            credential.expiration_date,
            before + datetime.timedelta(days=365),
        )

    def test_agent_keys_allow_five_year_limit_and_overlapping_replacement(self):
        agent = self._create_agent()
        key = self._generate_key(agent, duration="1826")
        first = agent.credential_ids
        self.assertEqual(len(first), 1)
        self.assertEqual(first.status, "active")
        self.assertLessEqual(
            first.expiration_date,
            fields.Datetime.now() + datetime.timedelta(days=1826, minutes=1),
        )
        uid = self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key)
        self.assertEqual(uid, agent.user_id.id)
        identity = self.env["usl.agent"].with_user(agent.user_id).current_identity()
        self.assertEqual(identity["schema_version"], 3)
        self.assertEqual(identity["principal_kind"], "agent")
        self.assertEqual(identity["agent"]["id"], agent.id)
        self.assertIn(
            {"id": "settings", "name": "Settings", "access": "read_write"},
            identity["effective_applications"],
        )

        replacement_action = first.with_user(self.owner).action_create_replacement()
        self.assertEqual(replacement_action["context"]["default_duration"], "365")
        replacement_key = self._generate_key(agent, name="Replacement for MCP")
        self.assertEqual(len(agent.credential_ids.filtered(lambda item: item.status == "active")), 2)
        self.assertEqual(
            self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=replacement_key),
            agent.user_id.id,
        )

        UslAgentCredential.action_revoke.__wrapped__(first.with_user(self.owner))
        self.assertFalse(
            self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key),
        )
        self.assertEqual(
            self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=replacement_key),
            agent.user_id.id,
        )

    def test_agent_key_authenticates_before_request_user_environment_exists(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        transaction = self.env.cr.transaction
        previous_default_env = transaction.default_env
        try:
            transaction.default_env = None
            authentication_env = api.Environment(self.env.cr, None, {})
            uid = authentication_env["res.users.apikeys"]._check_credentials(
                scope="rpc",
                key=key,
            )
            self.assertIsNone(transaction.default_env)
        finally:
            transaction.default_env = previous_default_env
        self.assertEqual(uid, agent.user_id.id)

    def test_concurrent_agent_authentication_skips_contended_usage_touch(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        credential = agent.credential_ids

        # The lock must belong to an independent PostgreSQL transaction,
        # not the registry's same-transaction test cursor.
        with db_connect(self.env.cr.dbname).cursor() as lock_cr:
            lock_cr.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)",
                [_AGENT_CREDENTIAL_TOUCH_LOCK_NAMESPACE, credential.id],
            )
            uid = self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key)

        credential.invalidate_recordset(["last_used_at"])
        self.assertEqual(uid, agent.user_id.id)
        self.assertFalse(credential.last_used_at)

        uid = self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key)
        credential.invalidate_recordset(["last_used_at"])
        self.assertEqual(uid, agent.user_id.id)
        self.assertTrue(credential.last_used_at)

    def test_agent_usage_touch_preserves_authentication_after_serialization_failure(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        cursor_type = type(self.env.cr)
        execute = cursor_type.execute

        def concurrent_update(cursor, query, *args, **kwargs):
            if isinstance(query, str) and "WITH candidate AS" in query:
                # A real database error aborts the savepoint. Authentication
                # and the surrounding transaction must remain usable.
                execute(cursor, "DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = '40001'; END $$")
            return execute(cursor, query, *args, **kwargs)

        with patch.object(cursor_type, "execute", concurrent_update):
            uid = self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key)
        self.assertEqual(uid, agent.user_id.id)
        self.assertFalse(agent.credential_ids.last_used_at)
        self.env.cr.execute("SELECT 1")
        self.assertEqual(self.env.cr.fetchone(), (1,))

    def test_agent_usage_touch_is_throttled(self):
        agent = self._create_agent()
        self._generate_key(agent)
        credential = agent.credential_ids
        now = fields.Datetime.now()
        self.assertTrue(credential._touch_last_used_at(now))
        self.assertFalse(credential._touch_last_used_at(now + datetime.timedelta(seconds=30)))
        self.assertTrue(credential._touch_last_used_at(now + datetime.timedelta(minutes=2)))

    def test_agent_usage_touch_does_not_hide_other_database_errors(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        credential = agent.credential_ids
        cursor_type = type(self.env.cr)
        execute = cursor_type.execute

        def unavailable(cursor, query, *args, **kwargs):
            if isinstance(query, str) and "WITH candidate AS" in query:
                raise pgerrors.OperationalError()
            return execute(cursor, query, *args, **kwargs)

        with self.assertRaises(pgerrors.OperationalError):
            with patch.object(cursor_type, "execute", unavailable):
                credential._touch_last_used_at(fields.Datetime.now())
        self.assertEqual(self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key), agent.user_id.id)

    def test_authenticated_identity_reconciles_authority_only_once(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        request_state = SimpleNamespace(
            httprequest=SimpleNamespace(path="/json/2/usl.agent/current_identity"),
        )
        model_type = type(agent)
        original_reconcile = model_type._reconcile_authority
        reconciliations = []

        def counted_reconcile(records):
            reconciliations.append(records.ids)
            return original_reconcile(records)

        with (
            patch.object(agent_model_module, "request", request_state),
            patch.object(agent_credential_module, "request", request_state),
            patch.object(model_type, "_reconcile_authority", counted_reconcile),
        ):
            uid = self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key)
            identity = self.env["usl.agent"].with_user(agent.user_id).current_identity()

        self.assertEqual(uid, agent.user_id.id)
        self.assertEqual(identity["agent"]["id"], agent.id)
        self.assertEqual(reconciliations, [[agent.id]])

    def test_expired_agent_key_is_rejected(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        credential = agent.credential_ids
        expired_at = fields.Datetime.now() - datetime.timedelta(minutes=1)
        self.env.cr.execute(
            "UPDATE res_users_apikeys SET expiration_date = %s WHERE id = %s",
            [expired_at, credential.native_key_id],
        )
        credential.sudo().with_context(usl_agent_credential_internal=True).write(
            {"expiration_date": expired_at},
        )
        self.assertFalse(
            self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key),
        )

    def test_suspended_agent_key_returns_stable_authentication_error(self):
        agent = self._create_agent()
        key = self._generate_key(agent)
        agent.sudo().with_context(usl_agent_internal=True).write({"state": "suspended"})
        agent._sync_backing_user()
        with self.assertRaises(AgentAuthenticationError) as denied:
            self.env["res.users.apikeys"]._check_credentials(scope="rpc", key=key)
        self.assertEqual(denied.exception.context["usl_code"], "agent_suspended")

    def test_needs_attention_search_includes_authority_reduction(self):
        agent = self._create_agent()
        self._generate_key(agent)
        self.assertNotIn(agent, self.env["usl.agent"].search([("needs_attention", "=", True)]))
        agent.sudo().with_context(usl_agent_internal=True).write(
            {
                "authority_reduced_at": fields.Datetime.now(),
                "authority_reduction_reason": "Test reduction",
            },
        )
        self.assertIn(agent, self.env["usl.agent"].search([("needs_attention", "=", True)]))

    def test_human_key_is_rejected_by_agent_identity_contract(self):
        with self.assertRaises(AgentPolicyAccessError) as denied:
            self.env["usl.agent"].with_user(self.owner).current_identity()
        self.assertEqual(denied.exception.context["usl_code"], "agent_principal_required")

    def test_custom_key_expiry_cannot_exceed_five_years(self):
        agent = self._create_agent()
        with self.assertRaises(ValidationError):
            self.env["usl.agent.key.wizard"].with_user(self.owner).create(
                {
                    "agent_id": agent.id,
                    "name": "Too long",
                    "duration": "custom",
                    "expiration_date": fields.Datetime.now() + datetime.timedelta(days=1827),
                },
            )
    def test_agent_api_audit_is_recorded_after_the_request_transaction_ends(self):
        """The audit insert must not run on a second connection while the
        request transaction is open: its foreign-key checks wait on rows that
        the request locked, which wedges the HTTP worker."""
        agent = self._create_agent()
        controller = UslAgentJson2Controller()
        request_state = SimpleNamespace(
            env=self.env, registry=self.env.registry,
            httprequest=SimpleNamespace(remote_addr="127.0.0.1", user_agent=SimpleNamespace(string="test")),
        )
        events = self.env["usl.audit.event"].sudo()

        def record(request_id, outcome="succeeded"):
            controller._record_agent_api_call(
                agent=agent, model_name="res.partner", method_name="search_read",
                record_ids=(), outcome=outcome, request_id=request_id, correlation_id=request_id,
            )

        same_transaction = patch.object(
            self.env.registry, "cursor", return_value=contextlib.nullcontext(self.env.cr),
        )
        with (
            patch.object(json2_module, "request", request_state),
            same_transaction,
            patch.object(self.env.cr, "commit", lambda: None),
        ):
            record("req-committed")
            self.assertFalse(events.search([("request_id", "=", "req-committed")]))
            self.env.cr.postcommit.run()
            self.assertEqual(
                events.search([("request_id", "=", "req-committed")]).mapped("outcome"),
                ["succeeded"],
            )

            record("req-rolled-back")
            self.env.cr.postcommit.clear()
            self.env.cr.postrollback.run()
            self.assertEqual(
                events.search([("request_id", "=", "req-rolled-back")]).mapped("outcome"),
                ["failed"],
            )

            record("req-denied", outcome="denied")
            self.env.cr.postcommit.clear()
            self.env.cr.postrollback.run()
            self.assertEqual(
                events.search([("request_id", "=", "req-denied")]).mapped("outcome"),
                ["denied"],
            )

    def test_agent_api_audit_survives_a_concurrent_credential_update(self):
        """Two calls with the same key at once: the usage touch of one updates
        the credential row that the other's audit insert checks, and
        PostgreSQL refuses that insert with a serialization failure. The
        evidence must still be recorded, on a fresh transaction."""
        agent = self._create_agent()
        controller = UslAgentJson2Controller()
        request_state = SimpleNamespace(
            env=self.env, registry=self.env.registry,
            httprequest=SimpleNamespace(remote_addr="127.0.0.1", user_agent=SimpleNamespace(string="test")),
        )
        events = self.env["usl.audit.event"].sudo()
        audit_model = type(events)
        original_record_event = audit_model._record_event
        attempts = []

        def refuse_first_attempt(model, values):
            attempts.append(values["request_id"])
            if len(attempts) == 1:
                raise pgerrors.SerializationFailure(
                    "could not serialize access due to concurrent update",
                )
            return original_record_event(model, values)

        with (
            patch.object(json2_module, "request", request_state),
            patch.object(
                self.env.registry, "cursor", return_value=contextlib.nullcontext(self.env.cr),
            ),
            patch.object(self.env.cr, "commit", lambda: None),
            patch.object(audit_model, "_record_event", refuse_first_attempt),
            patch("time.sleep", lambda seconds: None),
        ):
            controller._record_agent_api_call(
                agent=agent, model_name="project.task", method_name="search_read",
                record_ids=(), outcome="succeeded", request_id="req-concurrent",
                correlation_id="req-concurrent",
            )
            self.env.cr.postcommit.run()

        self.assertEqual(attempts, ["req-concurrent", "req-concurrent"])
        self.assertEqual(
            events.search([("request_id", "=", "req-concurrent")]).mapped("outcome"),
            ["succeeded"],
        )




@tagged("post_install", "-at_install", "usl_access_control")
class TestAgentDraftVendorBillConfiguration(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        accounting_manager = cls.env.ref("account.group_account_manager")
        cls.agent = cls.env["usl.agent"].create(
            {
                "name": "Accounting configuration Agent",
                "purpose": "Prepare draft vendor bills for human accounting review.",
                "owner_id": cls.env.user.id,
                "company_id": cls.env.company.id,
                "company_ids": [Command.set(cls.env.company.ids)],
                "delegated_group_ids": [Command.set(accounting_manager.ids)],
                "read_only_group_ids": [Command.clear()],
                "access_mode": "read_write",
            },
        )
        cls.reverse_charge_tax = cls.env["account.tax"].create(
            {
                "name": "Agent reverse charge purchase tax",
                "amount_type": "percent",
                "amount": 20.0,
                "type_tax_use": "purchase",
                "company_id": cls.env.company.id,
                "invoice_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "factor_percent": 100.0,
                            "account_id": cls.company_data["default_account_tax_purchase"].id,
                        },
                    ),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "factor_percent": -100.0,
                            "account_id": cls.company_data["default_account_tax_purchase"].id,
                        },
                    ),
                ],
                "refund_repartition_line_ids": [
                    Command.create({"repartition_type": "base"}),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "factor_percent": 100.0,
                            "account_id": cls.company_data["default_account_tax_purchase"].id,
                        },
                    ),
                    Command.create(
                        {
                            "repartition_type": "tax",
                            "factor_percent": -100.0,
                            "account_id": cls.company_data["default_account_tax_purchase"].id,
                        },
                    ),
                ],
            },
        )

    def _bill(self, move_type="in_invoice", taxes=None):
        return self.init_invoice(
            move_type,
            invoice_date=fields.Date.today(),
            amounts=[100.0],
            taxes=taxes if taxes is not None else self.tax_purchase_a,
        )

    def _configure(self, bill, **values):
        access = self.agent._api_method_access(
            "account.move",
            "configure_draft_vendor_bill",
        )
        self.assertEqual(access, "write")
        context = UslAgentJson2Controller._agent_call_context(
            context={},
            agent=self.agent,
            model_name="account.move",
            method_name="configure_draft_vendor_bill",
            access=access,
        )
        result = bill.with_user(self.agent.user_id).with_context(context).configure_draft_vendor_bill(
            **values,
        )
        self.env.flush_all()
        self.env.cr.precommit.run()
        return result

    def test_agent_replaces_and_removes_draft_vendor_bill_tax(self):
        bill = self._bill()
        line = bill.invoice_line_ids

        replacement = self._configure(
            bill,
            line_patches=[{"line_id": line.id, "tax_ids": self.tax_purchase_b.ids}],
        )
        self.assertEqual(line.tax_ids, self.tax_purchase_b)
        self.assertEqual(replacement["invoice_lines"][0]["tax_ids"], self.tax_purchase_b.ids)
        self.assertTrue(replacement["tax_lines"])

        removal = self._configure(
            bill,
            line_patches=[{"line_id": line.id, "tax_ids": []}],
        )
        self.assertFalse(line.tax_ids)
        self.assertFalse(removal["tax_lines"])
        self.assertEqual(removal["bill"]["amount_tax"], 0.0)

    def test_agent_applies_reverse_charge_tax_and_returns_both_generated_lines(self):
        bill = self._bill(taxes=self.env["account.tax"])
        result = self._configure(
            bill,
            line_patches=[
                {
                    "line_id": bill.invoice_line_ids.id,
                    "tax_ids": self.reverse_charge_tax.ids,
                },
            ],
        )
        self.assertEqual(bill.invoice_line_ids.tax_ids, self.reverse_charge_tax)
        self.assertEqual(len(result["tax_lines"]), 2)
        self.assertEqual(result["bill"]["amount_tax"], 0.0)

    def test_agent_recomputes_tax_on_draft_vendor_credit_note(self):
        credit_note = self._bill(move_type="in_refund")
        result = self._configure(
            credit_note,
            line_patches=[
                {
                    "line_id": credit_note.invoice_line_ids.id,
                    "tax_ids": self.tax_purchase_b.ids,
                },
            ],
        )
        self.assertEqual(result["bill"]["move_type"], "in_refund")
        self.assertEqual(credit_note.invoice_line_ids.tax_ids, self.tax_purchase_b)
        self.assertTrue(result["tax_lines"])

    def test_agent_cannot_patch_generated_or_posted_accounting_lines(self):
        bill = self._bill()
        other_bill = self._bill()
        generated_tax_line = bill.line_ids.filtered(lambda line: line.display_type == "tax")
        with self.assertRaises(ValidationError):
            self._configure(
                bill,
                line_patches=[{"line_id": generated_tax_line.id, "name": "Denied"}],
            )
        with self.assertRaises(ValidationError):
            self._configure(
                bill,
                line_patches=[{"line_id": other_bill.invoice_line_ids.id, "name": "Denied"}],
            )

        bill.action_post()
        with self.assertRaises(UserError):
            self._configure(
                bill,
                line_patches=[{"line_id": bill.invoice_line_ids.id, "tax_ids": []}],
            )

    def test_agent_completes_a_draft_vendor_bill_that_imported_no_line(self):
        bill = self.env["account.move"].create(
            {
                "move_type": "in_invoice",
                "partner_id": self.partner_a.id,
                "invoice_date": fields.Date.today(),
            },
        )
        self.assertFalse(bill.invoice_line_ids)

        result = self._configure(
            bill,
            line_creates=[
                {
                    "name": "Workers subscription",
                    "quantity": 1,
                    "price_unit": 100.0,
                    "tax_ids": self.tax_purchase_a.ids,
                },
                {"name": "Usage", "quantity": 2, "price_unit": 25.0},
            ],
        )

        self.assertEqual(len(bill.invoice_line_ids), 2)
        self.assertEqual(bill.amount_untaxed, 150.0)
        self.assertEqual(bill.invoice_line_ids[0].tax_ids, self.tax_purchase_a)
        self.assertTrue(result["tax_lines"])
        self.assertTrue(result["payable_lines"])
        self.assertEqual(len(result["invoice_lines"]), 2)

    def test_agent_adds_a_line_without_removing_the_lines_already_there(self):
        bill = self._bill()
        existing = bill.invoice_line_ids

        self._configure(
            bill,
            line_creates=[{"name": "Late fee", "price_unit": 12.0}],
        )

        self.assertIn(existing, bill.invoice_line_ids)
        self.assertEqual(len(bill.invoice_line_ids), 2)

    def test_agent_cannot_create_an_unusable_vendor_bill_line(self):
        bill = self._bill()
        other_company_tax = self.env["account.tax"].create(
            {
                "name": "Other company purchase tax",
                "amount": 10.0,
                "type_tax_use": "purchase",
                "company_id": self.setup_other_company()["company"].id,
            },
        )
        for line_creates in (
            [{"name": "   ", "price_unit": 10.0}],
            [{"name": "No price"}],
            [{"name": "Unknown field", "price_unit": 10.0, "display_type": "line_note"}],
            [{"name": "Missing account", "price_unit": 10.0, "account_id": 0}],
        ):
            with self.assertRaises(ValidationError):
                self._configure(bill, line_creates=line_creates)
        # A tax of another company is refused by Odoo's own access check.
        with self.assertRaises(AccessError):
            self._configure(
                bill,
                line_creates=[
                    {"name": "Foreign tax", "price_unit": 10.0, "tax_ids": other_company_tax.ids},
                ],
            )
        self.assertEqual(len(bill.invoice_line_ids), 1)
