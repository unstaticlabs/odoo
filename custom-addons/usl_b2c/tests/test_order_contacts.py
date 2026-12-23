"""Customer contact details on an order are read by the B2C operators only."""

from datetime import datetime

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import Form, HttpCase, JsonRpcException, new_test_user, tagged

from odoo.addons.usl_b2c.models.constants import HISTORICAL_B2C_MATERIALIZATION_CONTEXT
from odoo.addons.usl_b2c.models.native_history import MATERIALIZATION_TOKEN

#: Invented values, each recognisable in whatever a route returns.
TEXT = {
    "customer_name": "Wilhelmina Canaryname",
    "customer_email": "canary@example.invalid",
    "shipping_name": "Canary Recipient",
    "shipping_street": "1 Canary Way",
    "shipping_street2": "Canary Floor",
    "shipping_city": "Canaryville",
    "shipping_state": "CY",
    "shipping_zip": "99999-CANARY",
    "shipping_address_raw": "Canary Recipient, 1 Canary Way, Canaryville",
}
LINKS = ("partner_id", "shipping_partner_id", "partner_identity_id")
CONTACTS = (*TEXT, *LINKS)


@tagged("post_install", "-at_install", "b2c_contacts")
class TestOrderContacts(HttpCase):
    """Neither a view, a read, a search, a group-by nor an export leaks them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        plan = cls.env["account.analytic.plan"].search([("name", "=", "Channel")], limit=1)
        plan = plan or cls.env["account.analytic.plan"].create({"name": "Channel"})
        analytic = cls.env["account.analytic.account"].create(
            {"name": "Contacts", "plan_id": plan.id, "company_id": cls.company.id},
        )
        channel = cls.env["b2c.channel"].create(
            {
                "name": "Contacts channel",
                "code": "test_contacts",
                "company_id": cls.company.id,
                "analytic_account_id": analytic.id,
            },
        )
        cls.partner = cls.env["res.partner"].create(
            {"name": "Wilhelmina Canaryname", "email": "canary@example.invalid"},
        )
        trusted = {HISTORICAL_B2C_MATERIALIZATION_CONTEXT: MATERIALIZATION_TOKEN}
        identity = cls.env["b2c.partner.identity"].with_context(**trusted).sudo().create(
            {
                "name": cls.partner.name,
                "company_id": cls.company.id,
                "source_provider": "manual",
                "identity_role": "customer",
                "identity_digest": "manual:contacts",
                "partner_id": cls.partner.id,
            },
        )
        cls.order = cls.env["b2c.order"].with_context(**trusted).sudo().create(
            {
                "name": "B2C CONTACTS-1",
                "canonical_key": "manual:contacts:1",
                "company_id": cls.company.id,
                "channel_id": channel.id,
                "source_provider": "manual",
                "external_order_id": "CONTACTS-1",
                "order_date": datetime(2026, 8, 4, 10, 0),
                "currency_id": cls.company.currency_id.id,
                "partner_id": cls.partner.id,
                "shipping_partner_id": cls.partner.id,
                "partner_identity_id": identity.id,
                "line_ids": [Command.create({"line_key": "contacts:1", "original_name": "Cap"})],
                **TEXT,
            },
        )
        cls.people = {
            role: new_test_user(
                cls.env,
                login=f"contacts.{role}",
                password=f"contacts.{role}",
                groups=f"base.group_user,base.group_allow_export,usl_b2c.group_b2c_{role}",
            )
            for role in ("reader", "sensitive_evidence", "pack_unpacker", "operator", "manager")
        }
        cls.hidden_from = ("reader", "sensitive_evidence", "pack_unpacker")
        cls.shown_to = ("operator", "manager")

    def _order(self, role):
        return self.order.with_user(self.people[role]).with_context(
            allowed_company_ids=self.company.ids,
        )

    def _assert_nothing_leaks(self, answer):
        for value in (*TEXT.values(), self.partner.name, self.partner.email):
            if value != "CY":
                self.assertNotIn(value, str(answer))

    def test_hidden_from_everyone_who_does_not_ship(self):
        for role in self.hidden_from:
            with self.subTest(role=role):
                order = self._order(role)
                model = order.env["b2c.order"]
                domain = [("id", "=", self.order.id)]
                self.assertFalse(set(CONTACTS) & set(model.fields_get()))
                self._assert_nothing_leaks(order.read())
                self._assert_nothing_leaks(order.display_name)
                for value in (self.partner.name, self.partner.email):
                    self.assertFalse(model.name_search(value))
                attempts = {
                    "read": lambda f: order.read([f]),
                    "export": lambda f: order.export_data([f]),
                    "search": lambda f: model.search([*domain, (f, "!=", False)]),
                    "search_read": lambda f: model.search_read(domain, [f]),
                    "order": lambda f: model.search(domain, order=f),
                    "group": lambda f: model.formatted_read_group(domain, [f], ["__count"]),
                    "aggregate": lambda f: model.formatted_read_group(
                        domain, [], [f"{f}:array_agg"],
                    ),
                    "through a line": lambda f: order.env["b2c.order.line"].search(
                        [(f"order_id.{f}", "!=", False)],
                    ),
                    "export through a line": lambda f: order.line_ids.export_data(
                        [f"order_id/{f}"],
                    ),
                }
                for field in CONTACTS:
                    for route, attempt in attempts.items():
                        with self.subTest(field=field, route=route), \
                                self.assertRaises((AccessError, ValueError)):
                            attempt(field)
                with self.assertRaises((AccessError, ValueError)):
                    model.search([("partner_id.email", "=", self.partner.email)])
                with self.assertRaises((AccessError, ValueError)):
                    order.env["sale.order"].search(
                        [("usl_b2c_order_id.customer_email", "!=", False)],
                    )

    def test_shown_to_those_who_ship(self):
        for role in self.shown_to:
            with self.subTest(role=role):
                order = self._order(role)
                model = order.env["b2c.order"]
                self.assertTrue(set(CONTACTS) <= set(model.fields_get()))
                values = order.read(list(TEXT))[0]
                self.assertEqual({name: values[name] for name in TEXT}, TEXT)
                self.assertEqual(order.partner_id, self.partner)
                exported = order.export_data(list(CONTACTS))["datas"][0]
                self.assertIn(TEXT["shipping_street"], exported)
                self.assertEqual(
                    model.search([("customer_email", "=", TEXT["customer_email"])]), self.order,
                )
                groups = model.formatted_read_group(
                    [("id", "=", self.order.id)], ["shipping_city"], ["__count"],
                )
                self.assertEqual(groups[0]["shipping_city"], TEXT["shipping_city"])

    def test_views_open_for_both(self):
        views = [(False, mode) for mode in ("form", "list", "search", "pivot", "graph")]
        for role in (*self.hidden_from, *self.shown_to):
            with self.subTest(role=role):
                order = self._order(role)
                order.env["b2c.order"].get_views(views)
                with Form(order) as form:
                    self.assertEqual(form.name, "B2C CONTACTS-1")

    def _chatter(self, role):
        self.authenticate(f"contacts.{role}", f"contacts.{role}")
        return self.make_jsonrpc_request(
            "/mail/data",
            {
                "fetch_params": [
                    [
                        "mail.thread",
                        {
                            "thread_model": "b2c.order",
                            "thread_id": self.order.id,
                            "request_list": [
                                "activities", "attachments", "followers",
                                "suggestedRecipients", "contact_fields",
                            ],
                        },
                    ],
                ],
            },
        )

    def test_the_chatter_opens_and_suggests_the_customer_to_shippers_only(self):
        for role in self.hidden_from:
            with self.subTest(role=role):
                self._assert_nothing_leaks(self._chatter(role))
        for role in self.shown_to:
            with self.subTest(role=role):
                self.assertIn(self.partner.email, str(self._chatter(role)))

    def test_rpc_refuses_the_reader(self):
        self.authenticate("contacts.reader", "contacts.reader")

        def call(method, *args):
            return self.make_jsonrpc_request(
                "/web/dataset/call_kw",
                {"model": "b2c.order", "method": method, "args": list(args), "kwargs": {}},
            )

        self._assert_nothing_leaks(call("read", [self.order.id]))
        for field in CONTACTS:
            with self.subTest(field=field), self.assertRaises(JsonRpcException), \
                    self.assertLogs("odoo.http", level="WARNING"):
                call("search_read", [("id", "=", self.order.id)], [field])
