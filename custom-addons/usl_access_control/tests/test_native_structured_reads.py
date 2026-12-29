"""Exact native structured reads keep the ordinary delegated data boundaries."""

import json
from unittest.mock import patch

from odoo import Command
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import SQL

from ..models.agent_credential import UslAgentKeyWizard


@tagged("post_install", "-at_install", "usl_native_structured_reads")
class TestNativeStructuredReads(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a = cls.env["res.company"].create({"name": "Atelier Ambre"})
        cls.b = cls.env["res.company"].create({"name": "Atelier Corail"})
        cls.c = cls.env["res.company"].create({"name": "Atelier Nacre"})
        cls.groups = cls.env.ref("project.group_project_user") | cls.env.ref("base.group_partner_manager")
        cls.owner = new_test_user(cls.env, login="qa.native.structured.owner", groups="project.group_project_user,base.group_partner_manager",
            company_id=cls.a.id, company_ids=[Command.set((cls.a | cls.b | cls.c).ids)], usl_identity_classification="active")
        cls.reader = cls._agent("Lecteur", cls.groups, "read_only")
        cls.writer = cls._agent("Collaborateur", cls.groups, "read_write")
        cls.contact_reader = cls._agent("Contacts", cls.env.ref("base.group_partner_manager"), "read_only")
        cls.keys = {}
        for agent in (cls.reader, cls.writer, cls.contact_reader):
            wizard = cls.env["usl.agent.key.wizard"].with_user(cls.owner).create({"agent_id": agent.id, "name": "Synthetic HTTP"})
            cls.keys[agent.id] = UslAgentKeyWizard.action_generate.__wrapped__(wizard)["context"]["default_key"]
        cls.projects = cls.env["project.project"].create([
            {"name": "Carnet ambre", "company_id": cls.a.id, "privacy_visibility": "followers"},
            {"name": "Carnet corail", "company_id": cls.b.id, "privacy_visibility": "followers"},
            {"name": "Carnet privé", "company_id": cls.a.id, "privacy_visibility": "followers"},
            {"name": "Carnet nacre", "company_id": cls.c.id, "privacy_visibility": "employees"},
        ])
        for project in cls.projects[:2]:
            project.message_subscribe(partner_ids=cls.owner.partner_id.ids)
        cls.tasks = cls.env["project.task"].create([
            {"name": project.name, "project_id": project.id} for project in cls.projects
        ])
        cls.contacts = cls.env["res.partner"].create([
            {"name": company.name, "company_id": company.id} for company in (cls.a, cls.b, cls.c)
        ])

    @classmethod
    def _agent(cls, name, groups, mode):
        return cls.env["usl.agent"].with_user(cls.owner).create({
            "name": name, "purpose": "Synthetic structured read qualification",
            "company_id": cls.a.id, "company_ids": [Command.set((cls.a | cls.b).ids)],
            "access_mode": mode, "delegated_group_ids": [Command.set(groups.ids)],
        })

    def _call(self, model, *, agent=None, method="web_search_read", **kwargs):
        return self.url_open(f"/json/2/{model}/{method}", data=json.dumps(kwargs), headers={
            "Authorization": "Bearer " + self.keys[(agent or self.reader).id],
            "Content-Type": "application/json", "X-Odoo-Database": self.env.cr.dbname,
        })

    def _read(self, records, company, *, agent=None, specification=None, **kwargs):
        return self._call(records._name, agent=agent, domain=[("id", "in", records.ids)],
            specification=specification or {"id": {}, "name": {}, "company_id": {"fields": {"id": {}, "name": {}}}},
            order="id", context={"allowed_company_ids": company.ids}, **kwargs)

    def _snapshot(self):
        self.env.flush_all()
        result = {}
        for table in ("project_project", "project_task", "res_partner", "mail_message", "ir_attachment", "res_company"):
            self.env.cr.execute(SQL("SELECT count(*), md5(coalesce(string_agg(to_jsonb(t)::text, '' ORDER BY id), '')) FROM %s t", SQL.identifier(table)))
            result[table] = self.env.cr.fetchone()
        return result

    def test_ro_rw_native_reads_have_exact_company_record_scope_and_no_writes(self):
        before = self._snapshot()
        for agent in (self.reader, self.writer):
            for records, first, second in ((self.tasks, self.tasks[0], self.tasks[1]),
                    (self.projects, self.projects[0], self.projects[1]),
                    (self.contacts, self.contacts[0], self.contacts[1])):
                for company, expected in ((self.a, first), (self.b, second), (self.a | self.b, first | second)):
                    with self.subTest(agent=agent.name, model=records._name, companies=company.ids):
                        response = self._read(records, company, agent=agent)
                        self.assertEqual(response.status_code, 200, response.text)
                        body = response.json()
                        self.assertEqual([row["id"] for row in body["records"]], expected.sorted("id").ids)
                        self.assertEqual(body["length"], len(expected))
        self.assertEqual(self._snapshot(), before)

    def test_existing_ordinary_reads_keep_their_authorized_population(self):
        for records, expected in ((self.tasks, self.tasks[:2]), (self.projects, self.projects[:2]), (self.contacts, self.contacts[:2])):
            response = self._call(records._name, method="search_read", domain=[("id", "in", records.ids)],
                fields=["id", "name"], order="id", context={"allowed_company_ids": (self.a | self.b).ids})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([row["id"] for row in response.json()], expected.ids)

    def test_native_pages_and_empty_result_keep_their_contract(self):
        for records in (self.tasks[:2], self.projects[:2], self.contacts[:2]):
            first = self._read(records, self.a | self.b, limit=1)
            self.assertEqual(first.status_code, 200, first.text)
            second = self._read(records, self.a | self.b, limit=1, offset=1)
            self.assertEqual(second.status_code, 200, second.text)
            self.assertEqual([x["id"] for x in first.json()["records"] + second.json()["records"]], records.ids)
            empty = self._read(records.browse(), self.a)
            self.assertEqual(empty.status_code, 200, empty.text)
            self.assertEqual(empty.json(), {"records": [], "length": 0})

    def test_unselected_company_and_missing_application_stay_denied(self):
        before = self._snapshot()
        for records in (self.tasks, self.projects, self.contacts):
            response = self._read(records, self.c)
            self.assertEqual(response.status_code, 403, response.text)
        denied = self._read(self.tasks, self.a, agent=self.contact_reader)
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(self._snapshot(), before)

    def test_native_hidden_field_stays_unreadable(self):
        with patch.object(self.env["res.partner"]._fields["name"], "groups", "base.group_system"):
            self.assertFalse(self.contacts.with_user(self.reader.user_id).has_field_access(self.contacts._fields["name"], "read"))
            response = self._read(self.contacts[:1], self.a)
            self.assertEqual(response.status_code, 403, response.text)
            self.assertNotIn("Atelier Ambre", response.text)

    def test_legitimate_read_cannot_persist_a_mutating_delegate(self):
        before = self._snapshot()
        task_id = self.tasks[0].id
        invoked = []
        def mutating_web_read(records, *_args, **_kwargs):
            invoked.append(True)
            records.browse(task_id).write({"name": "Forbidden synthetic change"})
            return []
        with patch.object(type(self.env["project.task"]), "web_read", mutating_web_read):
            response = self._read(self.tasks[:1], self.a)
        self.assertEqual(response.status_code, 403, response.text)
        self.assertTrue(invoked, "The permitted read must reach its native delegate before the existing mutation guard refuses it")
        self.assertEqual(self._snapshot(), before)

    def test_business_mutations_remain_denied_without_partial_effects(self):
        before = self._snapshot()
        for records in (self.tasks[:1], self.projects[:1], self.contacts[:1]):
            response = self._call(records._name, method="write", ids=records.ids,
                vals={"name": "Forbidden synthetic change"}, context={"allowed_company_ids": self.a.ids})
            self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self._snapshot(), before)


@tagged("post_install", "-at_install", "usl_native_structured_reads")
class TestStructuredReadsOfEveryApplication(HttpCase):
    """What a read-only Agent may search and read, it may also read nested, secrets excepted."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create({"name": "Atelier Safran"})
        cls.owner = new_test_user(
            cls.env, login="qa.structured.applications.owner",
            groups="base.group_system,stock.group_stock_user,purchase.group_purchase_user",
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)], usl_identity_classification="active",
        )
        cls.agent = cls.env["usl.agent"].with_user(cls.owner).create({
            "name": "Lecteur", "purpose": "Synthetic structured read qualification",
            "company_id": cls.company.id, "company_ids": [Command.set(cls.company.ids)],
        })
        cls.agent.action_grant_all_read()
        wizard = cls.env["usl.agent.key.wizard"].with_user(cls.owner).create({"agent_id": cls.agent.id, "name": "Synthetic HTTP"})
        cls.key = UslAgentKeyWizard.action_generate.__wrapped__(wizard)["context"]["default_key"]

    def _call(self, model, method="web_search_read", **kwargs):
        return self.url_open(f"/json/2/{model}/{method}", data=json.dumps(kwargs), headers={
            "Authorization": "Bearer " + self.key,
            "Content-Type": "application/json", "X-Odoo-Database": self.env.cr.dbname,
        })

    def _nested(self, record, field, fields):
        return self._call(record._name, domain=[("id", "=", record.id)], specification={field: {"fields": fields}})

    def test_business_records_answer_a_nested_read_and_refuse_a_write(self):
        product = self.env["product.product"].create({"name": "Lampe safran", "is_storable": True, "company_id": self.company.id})
        location = self.env["stock.location"].create({"name": "Rayon safran", "usage": "internal", "company_id": self.company.id})
        quant = self.env["stock.quant"].create({"product_id": product.id, "location_id": location.id, "quantity": 3})
        supplier = self.env["res.partner"].create({"name": "Fournisseur safran", "company_id": self.company.id})
        order = self.env["purchase.order"].create({"partner_id": supplier.id, "company_id": self.company.id})
        for record, field, name in (
            (product, "product_tmpl_id", "Lampe safran"),
            (quant, "location_id", "Rayon safran"),
            (order, "partner_id", "Fournisseur safran"),
        ):
            with self.subTest(model=record._name):
                response = self._nested(record, field, {"name": {}})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {
                    "length": 1, "records": [{"id": record.id, field: {"id": record[field].id, "name": name}}],
                })
                refused = self._call(record._name, method="web_save", ids=record.ids, vals={field: False}, specification={"id": {}})
                self.assertEqual(refused.status_code, 403, refused.text)
                self.assertEqual(record[field].name, name)

    def test_a_secret_field_is_refused_at_every_depth(self):
        secret = "qa-structured-synthetic-secret"
        server = self.env["fetchmail.server"].create({
            "name": "Relève safran", "server_type": "imap", "server": "imap.example.invalid", "user": secret, "password": secret,
        })
        mail = self.env["mail.mail"].create({"subject": "Synthetic", "fetchmail_server_id": server.id})
        named = self.env["ir.model.data"].create({
            "module": "qa_structured", "name": "server", "model": server._name, "res_id": server.id,
        })
        provider = self.env["payment.provider"].create({"name": "Paiement safran", "company_id": self.company.id})
        method = self.env["payment.method"].create({"name": "Carte safran", "code": "qa_structured"})
        partner = self.owner.partner_id
        token = self.env["payment.token"].create({
            "provider_id": provider.id, "payment_method_id": method.id, "partner_id": partner.id, "provider_ref": secret,
        })
        transaction = self.env["payment.transaction"].create({
            "provider_id": provider.id, "payment_method_id": method.id, "partner_id": partner.id, "token_id": token.id,
            "reference": "qa-structured", "amount": 1, "currency_id": self.company.currency_id.id,
        })
        named_token = self.env["ir.model.data"].create({
            "module": "qa_structured", "name": "token", "model": token._name, "res_id": token.id,
        })
        for case, record, specification in (
            ("the model itself", server, {"user": {}}),
            ("a relation", mail, {"fetchmail_server_id": {"fields": {"user": {}}}}),
            ("a list of pairs", mail, {"fetchmail_server_id": {"fields": [["user", {}]]}}),
            ("a reference", named, {"res_id": {"fields": {"user": {}}}}),
            ("a model hidden from Agents", transaction, {"token_id": {"fields": {"provider_ref": {}}}}),
            ("a reference to a hidden model", named_token, {"res_id": {"fields": {"provider_ref": {}}}}),
        ):
            for call in (
                {"method": "web_search_read", "domain": [("id", "=", record.id)]},
                {"method": "web_read", "ids": record.ids},
            ):
                with self.subTest(case=case, method=call["method"]):
                    response = self._call(record._name, specification=specification, **call)
                    self.assertEqual(response.status_code, 403, response.text)
                    self.assertNotIn(secret, response.text)
        for record, field, related in (
            (mail, "fetchmail_server_id", server), (named, "res_id", server), (transaction, "token_id", token),
        ):
            with self.subTest(allowed=record._name):
                response = self._nested(record, field, {"display_name": {}})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["records"][0][field]["id"], related.id)
