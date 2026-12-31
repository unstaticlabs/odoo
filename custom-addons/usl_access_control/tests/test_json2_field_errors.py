"""A wrong field name in a /json/2 request is the caller's error, not a server failure."""

import json
from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import Command
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged
from odoo.tools import SQL

from ..models.agent_credential import UslAgentKeyWizard

UNKNOWN = "qa_unknown_field"
# Native, computed, not stored and without a search method.
UNSEARCHABLE = "contact_address"
# Native, not stored, without SQL, but with a search method.
SEARCHABLE_UNSTORED = "display_name"
DOTTED = "parent_id.name"


def _unsearchable_field(env):
    return env["res.partner"]._fields[UNSEARCHABLE]


def field_error_message(*args):
    # Imported on use, so that the HTTP cases still run without the module.
    from ..controllers.json2_field_errors import field_error_message as classify  # noqa: PLC0415

    return classify(*args)


@tagged("post_install", "-at_install", "usl_json2_field_errors")
class TestJson2FieldErrors(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        groups = "base.group_user,base.group_partner_manager"
        cls.human = new_test_user(
            cls.env, login="qa.json2.fields.human", groups=groups,
            usl_identity_classification="active", context={"lang": "en_US"},
        )
        cls.human_key = cls.human.with_user(cls.human).env["res.users.apikeys"]._generate(
            scope="rpc", name="Synthetic field errors",
            expiration_date=datetime.now() + timedelta(days=1),
        )
        cls.owner = new_test_user(
            cls.env, login="qa.json2.fields.owner", groups=groups,
            company_id=cls.env.company.id, company_ids=[Command.set(cls.env.company.ids)],
            usl_identity_classification="active",
        )
        cls.agent = cls.env["usl.agent"].with_user(cls.owner).create({
            "name": "Synthetic contact reader", "purpose": "Synthetic field error qualification",
            "company_id": cls.env.company.id, "company_ids": [Command.set(cls.env.company.ids)],
            "access_mode": "read_only",
            "delegated_group_ids": [Command.set(cls.env.ref("base.group_partner_manager").ids)],
        })
        wizard = cls.env["usl.agent.key.wizard"].with_user(cls.owner).create({
            "agent_id": cls.agent.id, "name": "Synthetic field errors",
        })
        cls.agent_key = UslAgentKeyWizard.action_generate.__wrapped__(wizard)["context"]["default_key"]
        cls.parent = cls.env["res.partner"].create({"name": "Synthetic Workshop", "is_company": True})
        cls.child = cls.env["res.partner"].create({
            "name": "Synthetic Contact", "parent_id": cls.parent.id,
        })
        # res.partner.write reads every key before the ORM checks it, so an
        # unknown key fails there with a KeyError. A contact tag reaches the
        # ORM check, which is the error this route converts.
        cls.tag = cls.env["res.partner.category"].create({"name": "Synthetic Tag"})

    def _call(self, method, *, key=None, model="res.partner", **kwargs):
        return self.url_open(f"/json/2/{model}/{method}", data=json.dumps(kwargs), headers={
            "Authorization": f"Bearer {key or self.human_key}",
            "Content-Type": "application/json", "X-Odoo-Database": self.env.cr.dbname,
        })

    def _read(self, *, key=None, **kwargs):
        arguments = {"domain": [("id", "=", self.child.id)], "fields": ["name"]} | kwargs
        return self._call("search_read", key=key, **arguments)

    def _assert_names(self, response, field, model):
        self.assertEqual(response.status_code, 422, response.text)
        body = response.json()
        self.assertEqual(body["name"], "werkzeug.exceptions.UnprocessableEntity", body)
        self.assertIn(repr(field), body["message"])
        self.assertIn(repr(model), body["message"])

    def _tag_row(self):
        self.env.flush_all()
        self.env.cr.execute(SQL(
            "SELECT md5(to_jsonb(t)::text) FROM res_partner_category t WHERE id = %s", self.tag.id,
        ))
        return self.env.cr.fetchone()[0]

    def _write_tag(self):
        return self._call("write", model="res.partner.category", ids=self.tag.ids,
                          vals={"name": "Changed", UNKNOWN: 1})

    def _caller_errors(self):
        """The six wrong requests of the card, with the field and model each must name."""
        return (
            ("fields", lambda: self._read(fields=["name", UNKNOWN]), UNKNOWN, "res.partner"),
            ("domain", lambda: self._read(domain=[(UNKNOWN, "=", "x")]), UNKNOWN, "res.partner"),
            ("order", lambda: self._read(order=f"{UNKNOWN} desc"), UNKNOWN, "res.partner"),
            ("relation", lambda: self._read(domain=[(f"country_id.{UNKNOWN}", "=", "x")]), UNKNOWN, "res.country"),
            ("write", self._write_tag, UNKNOWN, "res.partner.category"),
            ("unsearchable domain", lambda: self._read(domain=[(UNSEARCHABLE, "=", "x")]),
             UNSEARCHABLE, "res.partner"),
            ("unsearchable order", lambda: self._read(order=UNSEARCHABLE), UNSEARCHABLE, "res.partner"),
            ("dotted fields", lambda: self._read(fields=["name", DOTTED]), DOTTED, "res.partner"),
            ("inherited order", self._read_users_ordered_by_inherited_field, UNSEARCHABLE, "res.users"),
        )

    def _read_users_ordered_by_inherited_field(self):
        return self._call("search_read", model="res.users", domain=[("id", "=", self.human.id)],
                          fields=["name"], order=UNSEARCHABLE)

    def _assert_server_failure(self, call):
        with self.assertLogs("odoo.http", "ERROR") as logs:
            response = call()
        self.assertEqual(response.status_code, 500, response.text)
        self.assertTrue(any(record.exc_info for record in logs.records), logs.output)

    # 1
    def test_unknown_field_in_fields_names_field_and_model(self):
        self._assert_names(self._read(fields=["name", UNKNOWN]), UNKNOWN, "res.partner")

    # 2
    def test_unknown_field_in_domain_names_field_and_model(self):
        self._assert_names(self._read(domain=[(UNKNOWN, "=", "x")]), UNKNOWN, "res.partner")

    # 3
    def test_unknown_field_in_order_names_field_and_model(self):
        self._assert_names(self._read(order=f"{UNKNOWN} desc"), UNKNOWN, "res.partner")

    # 4
    def test_unknown_field_after_a_relation_names_the_related_model(self):
        response = self._read(domain=[(f"country_id.{UNKNOWN}", "=", "x")])
        self._assert_names(response, UNKNOWN, "res.country")

    # 5
    def test_write_with_an_unknown_key_changes_nothing(self):
        before = self._tag_row()
        self._assert_names(self._write_tag(), UNKNOWN, "res.partner.category")
        self.env.invalidate_all()
        self.assertEqual(self._tag_row(), before)
        self.assertEqual(self.tag.name, "Synthetic Tag")

    # 6
    def test_unsearchable_field_in_domain_and_order_names_field_and_model(self):
        field = _unsearchable_field(self.env)
        self.assertFalse(field.store)
        self.assertFalse(field.compute_sql)
        self.assertFalse(field.search)
        self.assertFalse(field.related)
        self._assert_names(self._read(domain=[(UNSEARCHABLE, "=", "x")]), UNSEARCHABLE, "res.partner")
        self._assert_names(self._read(order=UNSEARCHABLE), UNSEARCHABLE, "res.partner")

    def test_dotted_name_in_fields_names_it_on_the_called_model(self):
        self._assert_names(self._read(fields=["name", DOTTED]), DOTTED, "res.partner")

    def test_unstored_field_inherited_from_another_model_names_the_requested_model(self):
        field = self.env["res.users"]._fields[UNSEARCHABLE]
        self.assertTrue(field.inherited)
        self.assertFalse(field.store)
        self.assertFalse(field.compute_sql)
        self._assert_names(self._read_users_ordered_by_inherited_field(), UNSEARCHABLE, "res.users")

    def test_a_write_done_before_the_failure_is_rolled_back(self):
        category_class = type(self.env["res.partner.category"])
        original_write = category_class.write

        def write_then_fail(records, vals):
            # A valid write reaches the database, then the ORM refuses the
            # unknown key that the request named.
            original_write(records, {"name": vals["name"]})
            records.env.flush_all()
            return original_write(records, vals)

        before = self._tag_row()
        with patch.object(category_class, "write", write_then_fail):
            self._assert_names(self._write_tag(), UNKNOWN, "res.partner.category")
        self.env.invalidate_all()
        self.assertEqual(self._tag_row(), before)
        self.assertEqual(self.tag.name, "Synthetic Tag")

    # 7
    def test_caller_errors_write_nothing_to_the_server_log(self):
        for name, call, field, model in self._caller_errors():
            with self.subTest(name), self.assertNoLogs("odoo.http", "WARNING"):
                self._assert_names(call(), field, model)

    # 8
    def test_server_failures_stay_500_with_a_traceback(self):
        partner_class = type(self.env["res.partner"])

        def runtime_error(records, **kwargs):
            raise RuntimeError("Synthetic server failure")

        def other_value_error(records, **kwargs):
            raise ValueError("Synthetic unrelated value")

        def field_the_request_does_not_name(records, **kwargs):
            # Our own code names a field that does not exist: a real failure.
            return records.search([("qa_internal_field", "=", 1)])

        def existing_field_the_request_names(records, **kwargs):
            raise ValueError("Invalid field 'name' on model 'res.partner'")

        for fake in (runtime_error, other_value_error, field_the_request_does_not_name,
                     existing_field_the_request_names):
            with self.subTest(fake.__name__), patch.object(partner_class, "search_read", fake):
                with self.assertLogs("odoo.http", "ERROR") as logs:
                    response = self._read()
                self.assertEqual(response.status_code, 500, response.text)
                self.assertTrue(any(record.exc_info for record in logs.records), logs.output)

    def test_arguments_changed_by_server_code_stay_500(self):
        """A wrong field that server code adds to the caller's arguments is ours."""
        category_class = type(self.env["res.partner.category"])
        partner_class = type(self.env["res.partner"])
        original_write = category_class.write

        def write_adding_a_key(records, vals):
            vals["qa_internal_field"] = 1
            return original_write(records, vals)

        def search_read_adding_a_condition(records, domain=None, fields=None, **kwargs):
            domain.append(("qa_internal_field", "=", 1))
            return records.search(domain).read(fields)

        with self.subTest("vals"), patch.object(category_class, "write", write_adding_a_key):
            self._assert_server_failure(lambda: self._call(
                "write", model="res.partner.category", ids=self.tag.ids, vals={"name": "Changed"},
            ))
        with self.subTest("domain"), patch.object(partner_class, "search_read", search_read_adding_a_condition):
            self._assert_server_failure(self._read)

    def test_server_sort_on_a_field_the_caller_filtered_validly_stays_500(self):
        field = self.env["res.partner"]._fields[SEARCHABLE_UNSTORED]
        self.assertFalse(field.store)
        self.assertFalse(field.compute_sql)
        self.assertTrue(field.search)
        partner_class = type(self.env["res.partner"])

        def search_read_sorting(records, domain=None, fields=None, **kwargs):
            return records.search([], order=SEARCHABLE_UNSTORED).read(fields)

        with patch.object(partner_class, "search_read", search_read_sorting):
            self._assert_server_failure(lambda: self._read(domain=[(SEARCHABLE_UNSTORED, "!=", "x")]))

    # 9
    def test_agent_gets_the_same_422_and_a_failed_audit_event(self):
        response = self._read(key=self.agent_key, fields=["name", UNKNOWN])
        self._assert_names(response, UNKNOWN, "res.partner")
        event = self.env["usl.audit.event"].sudo().search([
            ("agent_id", "=", self.agent.id), ("action_name", "=", "res.partner.search_read"),
        ], order="id desc", limit=1)
        self.assertEqual(event.outcome, "failed")

    # 10
    def test_valid_request_is_unchanged(self):
        expected = [{"id": self.child.id, "name": "Synthetic Contact",
                     "parent_id": [self.parent.id, "Synthetic Workshop"]}]
        for key in (self.human_key, self.agent_key):
            with self.subTest(agent=key == self.agent_key):
                response = self._read(key=key, fields=["name", "parent_id"], order="name")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), expected)


@tagged("post_install", "-at_install", "usl_json2_field_errors")
class TestJson2FieldErrorClassifier(TransactionCase):
    """Each ORM message is produced by the real ORM, never copied."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Synthetic Classifier Contact"})
        cls.tag = cls.env["res.partner.category"].create({"name": "Synthetic Classifier Tag"})

    def _orm_error(self, call):
        with self.assertRaises(ValueError) as caught:
            with self.env.cr.savepoint():
                call()
        return caught.exception

    def _cases(self):
        Partner = self.env["res.partner"]
        return (
            # name, ORM call, request arguments naming the same field, field, called model
            ("order", lambda: Partner.search([], order=UNKNOWN),
             {"order": UNKNOWN}, UNKNOWN, "res.partner"),
            ("read", lambda: self.partner.read([UNKNOWN]),
             {"fields": [UNKNOWN]}, UNKNOWN, "res.partner"),
            ("write", lambda: self.tag.write({UNKNOWN: 1}),
             {"vals": {UNKNOWN: 1}}, UNKNOWN, "res.partner.category"),
            ("domain", lambda: Partner.search([(UNKNOWN, "=", 1)]),
             {"domain": [[UNKNOWN, "=", 1]]}, UNKNOWN, "res.partner"),
            ("aggregate", lambda: Partner.formatted_read_group([], aggregates=[f"{UNKNOWN}:sum"]),
             {"aggregates": [f"{UNKNOWN}:sum"]}, UNKNOWN, "res.partner"),
            ("unsearchable domain", lambda: Partner.search([(UNSEARCHABLE, "=", "x")]),
             {"domain": [[UNSEARCHABLE, "=", "x"]]}, UNSEARCHABLE, "res.partner"),
            ("unsearchable order", lambda: Partner.search([], order=UNSEARCHABLE),
             {"order": UNSEARCHABLE}, UNSEARCHABLE, "res.partner"),
            ("dotted read", lambda: self.partner.read([DOTTED]),
             {"fields": [DOTTED]}, DOTTED, "res.partner"),
            ("inherited order", lambda: self.env["res.users"].search([], order=UNSEARCHABLE),
             {"order": UNSEARCHABLE}, UNSEARCHABLE, "res.users"),
        )

    def test_each_orm_message_is_recognised(self):
        registry = self.env.registry
        for name, call, kwargs, field, model in self._cases():
            with self.subTest(name):
                error = self._orm_error(call)
                self.assertIs(type(error), ValueError)
                message = field_error_message(registry, model, kwargs, error)
                self.assertIsNotNone(message, error.args[0])
                self.assertIn(repr(field), message)
                self.assertIn(repr(model), message)

    def test_an_orm_message_for_a_field_the_request_does_not_name_passes(self):
        registry = self.env.registry
        for name, call, _kwargs, _field, model in self._cases():
            with self.subTest(name):
                error = self._orm_error(call)
                for kwargs in ({}, {"fields": ["name"], "domain": [["name", "=", "x"]], "order": "name"}):
                    self.assertIsNone(field_error_message(registry, model, kwargs, error))

    def test_only_an_exact_value_error_is_classified(self):
        registry = self.env.registry
        error = self._orm_error(lambda: self.partner.read([UNKNOWN]))

        class Subclass(ValueError):
            pass

        kwargs = {"fields": [UNKNOWN]}
        self.assertIsNotNone(field_error_message(registry, "res.partner", kwargs, error))
        self.assertIsNone(field_error_message(registry, "res.partner", kwargs, Subclass(*error.args)))
        self.assertIsNone(field_error_message(registry, "res.partner", kwargs, KeyError(*error.args)))

    def test_the_registry_must_confirm_the_claim(self):
        registry = self.env.registry
        # The ORM text for an existing field: our code, not the caller, is wrong.
        unknown = self._orm_error(lambda: self.partner.read([UNKNOWN]))
        forged = ValueError(unknown.args[0].replace(UNKNOWN, "name"))
        self.assertIsNone(field_error_message(registry, "res.partner", {"fields": ["name"]}, forged))
        # A searchable field named in a domain is not the caller's mistake.
        unsearchable = self._orm_error(lambda: self.env["res.partner"].search([(UNSEARCHABLE, "=", "x")]))
        forged = ValueError(unsearchable.args[0].replace(UNSEARCHABLE, "name"))
        self.assertIsNone(field_error_message(registry, "res.partner", {"domain": [["name", "=", "x"]]}, forged))
        # The unsearchable text for a field the caller only reads.
        self.assertIsNone(field_error_message(registry, "res.partner", {"fields": [UNSEARCHABLE]}, unsearchable))

    def test_a_valid_filter_does_not_claim_a_sort_failure(self):
        registry = self.env.registry
        error = self._orm_error(lambda: self.env["res.partner"].search([], order=SEARCHABLE_UNSTORED))
        self.assertTrue(error.args[0].startswith("Cannot convert res.partner.display_name"), error.args[0])
        valid_filter = {"domain": [[SEARCHABLE_UNSTORED, "!=", "x"]]}
        self.assertIsNone(field_error_message(registry, "res.partner", valid_filter, error))
        # The same message is the caller's when the request sorted on it.
        sorted_by_caller = {"order": SEARCHABLE_UNSTORED}
        self.assertIsNotNone(field_error_message(registry, "res.partner", sorted_by_caller, error))
