"""Recipient contact data is read by the sensitive-evidence role only."""

from unittest.mock import patch

from psycopg2.extras import Json

from odoo import Command
from odoo.exceptions import AccessError
from odoo.modules.module import load_script
from odoo.tests import new_test_user, tagged
from odoo.tools import file_path

from . import fixtures
from .test_accounting import TestAccounting
from .test_supplier import MODEL, _Supplier

RECIPIENT = (
    "customer_email",
    "customer_name",
    "shipping_name",
    "shipping_street",
    "shipping_street2",
    "shipping_city",
    "shipping_state",
    "shipping_zip",
)
MIGRATION = "usl_b2c_ingest/migrations/saas~19.3.1.3.9/post-split-recipient.py"


@tagged("post_install", "-at_install", "usl_b2c_ingest", "b2c_recipient")
class TestRecipientValues(TestAccounting):
    """Neither a view, a read, a search nor a group-by shows who received what."""

    def _user(self, login, groups):
        return new_test_user(
            self.env,
            login=login,
            groups=f"base.group_user,base.group_allow_export,{groups}",
            company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)],
        )

    def _as(self, records, user):
        return records.with_user(user).with_context(allowed_company_ids=self.company.ids)

    def _every_provider(self):
        """Return a batch holding recipients from Etsy, Medusa and Printful."""
        self.channels["etsy"].printful_store_id = "11111111"
        batch = self._batch(
            **{
                "etsy-orders.csv": fixtures.etsy_orders(),
                "etsy-items.csv": fixtures.etsy_order_items(),
                "medusa-full.csv": fixtures.medusa_full_orders(),
                "medusa-wide.csv": fixtures.medusa_orders(),
            },
        )
        batch.action_parse()
        with patch(f"{MODEL}._printful_client", return_value=_Supplier(fixtures.PRINTFUL_ORDERS)):
            batch.action_fetch_fulfilment()
        return batch

    def _assert_split(self, rows):
        for row in rows:
            self.assertFalse(set(RECIPIENT) & set(row.values), row.format_id)

    def test_no_provider_leaves_recipient_data_in_values(self):
        rows = self._every_provider().row_ids
        self._assert_split(rows)
        wide = self._batch(**{"medusa-wide.csv": fixtures.medusa_orders()})
        wide.action_parse()
        self._assert_split(wide.row_ids)
        rows |= wide.row_ids
        for format_id in ("etsy_orders", "etsy_order_items", "medusa_full_orders",
                          "medusa_orders", "printful_orders"):
            held = [
                row.recipient
                for row in rows.filtered(lambda row, f=format_id: row.format_id == f)
                if row.recipient
            ]
            self.assertTrue(held, format_id)

    def test_reader_and_operator_keep_amounts_and_identifiers(self):
        batch = self._every_provider()
        row = batch.row_ids.filtered(
            lambda row: row.format_id == "printful_orders" and row.grain == "order",
        )
        email = row.recipient["customer_email"]
        for role in ("reader", "operator"):
            with self.subTest(role=role):
                user = self._user(f"qa.recipient.{role}", f"usl_b2c.group_b2c_{role}")
                seen = self._as(row, user)
                values = seen.read(["values"])[0]["values"]
                self.assertEqual(values["printful_order_id"], "5000000001")
                self.assertEqual(values["costs_total"], "20.00")
                self.assertEqual(values["original_country"], "DE")
                self.assertNotIn(email, str(seen.read()))
                self.assertNotIn("recipient", seen.fields_get())
                model = self._as(self.env["b2c.import.row"], user)
                domain = [("batch_id", "=", batch.id)]
                for attempt in (
                    lambda: seen.read(["recipient"]),
                    lambda: seen.export_data(["recipient"]),
                    lambda: model.search([*domain, ("recipient", "!=", False)]),
                    lambda: model.search_read(domain, ["recipient"]),
                    lambda: model.search(domain, order="recipient"),
                    lambda: model.formatted_read_group(domain, ["recipient"], ["__count"]),
                    lambda: model.formatted_read_group(domain, [], ["recipient:array_agg"]),
                    lambda: self._as(self.env["b2c.import.batch"], user).search(
                        [("row_ids.recipient", "!=", False)],
                    ),
                ):
                    with self.assertRaises((AccessError, ValueError)):
                        attempt()
                # Json fields accept few operators; whichever is tried, none finds it.
                for operator in ("ilike", "=ilike", "="):
                    try:
                        found = model.search([*domain, ("values", operator, email)])
                    except (NotImplementedError, ValueError, TypeError):
                        continue
                    self.assertFalse(found, operator)

    def test_the_sensitive_role_reads_the_recipient(self):
        batch = self._every_provider()
        user = self._user("qa.recipient.sensitive", "usl_b2c.group_b2c_sensitive_evidence")
        rows = self._as(batch.row_ids, user).read(["provider", "format_id", "recipient"])
        printful = [r["recipient"] for r in rows if r["format_id"] == "printful_orders" and r["recipient"]]
        self.assertEqual(printful[0]["shipping_name"], "Wilhelmina Fabricant")
        self.assertEqual(printful[0]["shipping_street"], "1 Invented Way")
        self.assertEqual(printful[0]["customer_email"], "one@example.invalid")

    def test_a_direct_write_cannot_put_recipient_data_back(self):
        batch = self._every_provider()
        row = batch.row_ids[:1]
        row.write({"values": {"total_amount": "1.00", "customer_email": "back@example.invalid"}})
        self.assertEqual(row.values, {"total_amount": "1.00"})
        self.assertEqual(row.recipient, {"customer_email": "back@example.invalid"})

    def test_contacts_and_orders_still_receive_the_recipient(self):
        batch, _jersey, _cap = self._etsy_drop()
        batch.action_apply()
        sale = self._sale(batch, "9000000001")
        order = batch.row_ids.order_id.filtered(lambda order: order.external_order_id == "9000000001")
        self.assertTrue(sale.partner_shipping_id.street)
        self.assertTrue(sale.partner_shipping_id.zip)
        self.assertTrue(order.shipping_name)
        self.assertTrue(order.shipping_street)

    def test_each_step_fills_and_reads_the_order_contacts_as_its_own_user(self):
        operator = self._user("qa.contacts.operator", "usl_b2c.group_b2c_operator")
        manager = self._user("qa.contacts.manager", "usl_b2c.group_b2c_manager")
        reader = self._user("qa.contacts.reader", "usl_b2c.group_b2c_reader")
        batch, _jersey, _cap = self._etsy_drop()
        uploaded = self._as(batch, operator)
        uploaded.action_parse()
        # The supplier fetch, resolving and applying need an administrator.
        applied = self._as(batch, manager)
        with patch(f"{MODEL}._printful_client", return_value=_Supplier(fixtures.PRINTFUL_ORDERS)):
            applied.action_fetch_fulfilment()
        applied.action_resolve()
        applied.action_apply()
        order = batch.row_ids.order_id.filtered(
            lambda order: order.external_order_id == "9000000001",
        )
        shown = self._as(order, operator)
        self.assertTrue(shown.shipping_name)
        self.assertTrue(shown.shipping_street)
        self.assertTrue(shown.partner_id)
        self.assertEqual(shown.shipping_partner_id, shown.partner_id)
        with self.assertRaises(AccessError):
            self._as(order, reader).read(["shipping_name"])
        # Reading the same files again finds the sales already there.
        again = self._as(
            self._batch(
                **{
                    "etsy-orders.csv": fixtures.etsy_orders(),
                    "etsy-items.csv": fixtures.etsy_order_items(),
                },
            ),
            manager,
        )
        again.action_parse()
        self.assertIn(order, again.row_ids.order_id)

    def test_the_operator_imports_and_posts_without_the_sensitive_role(self):
        operator = self._user("qa.recipient.import", "usl_b2c.group_b2c_operator")
        self.assertFalse(operator.has_group("usl_b2c.group_b2c_sensitive_evidence"))
        uploaded = self._as(self._full_drop(), operator)
        uploaded.action_parse()
        self.assertTrue(uploaded.row_ids)
        self._assert_split(uploaded.row_ids.sudo())
        self.assertTrue(uploaded.row_ids.sudo().filtered("recipient"))
        # Applying, and billing what was kept, have always needed an
        # administrator, who holds the role.
        applied = self._applied_for_posting()
        accountant = self._user(
            "qa.recipient.poster",
            "usl_b2c.group_b2c_operator,account.group_account_manager,"
            "sales_team.group_sale_manager,stock.group_stock_manager",
        )
        self.assertFalse(accountant.has_group("usl_b2c.group_b2c_sensitive_evidence"))
        posted = self._as(applied, accountant)
        posted.action_reconcile()
        posted.action_invoice()
        posted.action_convert_receipts()
        posted.action_post_transfers()
        self.assertEqual(set(applied.invoiced_move_ids.mapped("state")), {"posted"})

    def _applied_for_posting(self):
        batch = self._batch(
            **{
                "etsy-orders.csv": fixtures.etsy_orders(),
                "etsy-items.csv": fixtures.etsy_order_items(),
            },
        )
        jersey = self._product("Invented posted jersey")
        cap = self._product("Invented posted cap")
        self._alias("etsy", jersey, original_sku="FICTION-JERSEY-BLACK-M",
                    original_name="Invented Jersey", original_variation="Color:Black,Size:M")
        self._alias("etsy", cap, original_sku="FICTION-CAP-WHITE",
                    original_name="Invented Cap", original_variation="Color:White")
        batch.action_parse()
        batch.action_resolve()
        batch.action_apply()
        return batch

    def test_the_migration_moves_existing_rows_once_and_loses_nothing(self):
        batch = self._every_provider()
        rows = batch.row_ids.sorted("id")
        # Put the rows back the way they were stored before the split.
        for row in rows:
            self.env.cr.execute(
                'UPDATE b2c_import_row SET "values" = %s::jsonb, recipient = NULL WHERE id = %s',
                (Json({**row.values, **(row.recipient or {})}), row.id),
            )
        before = self._stored(rows)
        script = load_script(file_path(MIGRATION), "b2c_split_recipient")
        with patch.object(script, "BATCH_SIZE", 2):
            script.migrate(self.env.cr, "saas~19.3.1.3.8")
        after = self._stored(rows)
        for row_id, (values, recipient) in after.items():
            self.assertFalse(set(RECIPIENT) & set(values))
            self.assertEqual({**values, **(recipient or {})}, before[row_id][0])
        self.assertTrue(any(recipient for _values, recipient in after.values()))
        with patch.object(script, "BATCH_SIZE", 2):
            script.migrate(self.env.cr, "saas~19.3.1.3.8")
        self.assertEqual(self._stored(rows), after)

    def _stored(self, rows):
        self.env.cr.execute(
            'SELECT id, "values", recipient FROM b2c_import_row WHERE id = ANY(%s)',
            (rows.ids,),
        )
        return {row_id: (values, recipient) for row_id, values, recipient in self.env.cr.fetchall()}
