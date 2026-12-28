import json
import re
from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import call_kw
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.usl_access_control.models.project_contributor import (
    CONTRIBUTOR,
    READ,
    WORK,
)


@tagged("post_install", "-at_install", "usl_access_control")
class TestProjectContributor(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, mail_create_nosubscribe=True))
        cls.colleague = new_test_user(cls.env, "role.colleague", groups="project.group_project_user")
        cls.contributor = new_test_user(cls.env, "role.contributor", groups=CONTRIBUTOR)
        cls.client, cls.stranger = cls.env["res.partner"].create([
            {"name": "Client of the project", "email": "client@example.invalid"},
            {"name": "Client of somebody else", "email": "stranger@example.invalid"},
        ])
        cls.stage, cls.other_stage = cls.env["project.task.type"].create([
            {"name": "Doing", "user_id": False}, {"name": "Elsewhere", "user_id": False},
        ])
        cls.shared, cls.hidden = cls.env["project.project"].create([
            {"name": "Shared", "privacy_visibility": "portal", "partner_id": cls.client.id, "type_ids": cls.stage.ids},
            {"name": "Hidden", "privacy_visibility": "portal", "type_ids": cls.other_stage.ids},
        ])
        cls.shared.message_subscribe(partner_ids=(cls.contributor.partner_id | cls.client).ids)
        cls.task, cls.secret, cls.assigned = cls.env["project.task"].create([
            {"name": "Seen", "project_id": cls.shared.id},
            {"name": "Unseen", "project_id": cls.hidden.id},
            {"name": "Assigned by mistake", "project_id": cls.hidden.id, "user_ids": cls.contributor.ids},
        ])
        cls.env["project.task"].create({"name": "Unseen part", "project_id": cls.hidden.id, "parent_id": cls.task.id})
        cls.task.depend_on_ids = cls.secret

    def seen(self, model, domain=()):
        return self.env[model].with_user(self.contributor).search(list(domain))

    def forget(self):
        """Start as a new request does: no value and no right in memory."""
        self.env.flush_all()
        self.env.transaction.clear()

    def refused(self, record, operation="read"):
        self.forget()
        self.assertFalse(record.with_user(self.contributor).has_access(operation), (record, operation))

    def test_reads_their_projects_only(self):
        update = {"name": "Week 1", "status": "on_track"}
        self.env["project.update"].create([{**update, "project_id": p.id} for p in (self.shared, self.hidden)])
        self.env["project.milestone"].create([{"name": "Launch", "project_id": p.id} for p in (self.shared, self.hidden)])
        self.assertEqual(self.seen("project.project"), self.shared)
        self.assertEqual(self.seen("project.task", [("project_id", "!=", False)]), self.task)
        self.assertEqual(self.seen("project.milestone").project_id, self.shared)
        self.assertEqual(self.seen("project.update").project_id, self.shared)
        self.assertIn(self.stage, self.seen("project.task.type"))
        self.assertNotIn(self.other_stage, self.seen("project.task.type"))
        self.assertFalse(self.seen("project.task", [("project_id.name", "=", "Hidden")]))
        self.assertFalse(self.seen("project.task", [("depend_on_ids.name", "=", "Unseen")]))
        task = self.task.with_user(self.contributor)
        [values] = task.web_read({"name": {}, "child_ids": {"fields": {"name": {}}}, "depend_on_ids": {"fields": {"name": {}}}})
        self.assertEqual((values["child_ids"], values["depend_on_ids"]), ([], []))
        with self.assertRaises(AccessError):
            self.secret.with_user(self.contributor).web_read({"name": {}})

    def test_opens_each_page_of_their_projects(self):
        """A page reads all its fields at once: one that asks for a closed model does not open at all."""
        self.client.write({"street": "1 Private street", "city": "Privateville"})
        self.env["project.update"].create({"name": "Week 1", "status": "on_track", "project_id": self.shared.id})
        self.env["project.milestone"].create({"name": "Launch", "project_id": self.shared.id})
        self.task.partner_id = self.client
        models = ["project.project", "project.task", "project.update", "project.milestone", "res.partner"]
        if "usl.knowledge.canvas" in self.env:
            self.env["usl.knowledge.canvas"].create({"name": "Board", "project_id": self.shared.id})
            models.append("usl.knowledge.canvas")
        for model in models:
            record = self.seen(model)[:1]
            self.assertTrue(record, model)
            for kind in ("form", "list", "kanban"):
                view = self.called(self.env[model], "get_views", [[False, kind]])["views"][kind]
                page = etree.fromstring(view["arch"])
                shown = {node.get("name") for node in page.iter("field") if not any(up.tag == "field" for up in node.iterancestors())}
                spec = {name: {"fields": {"display_name": {}}} if self.env[model]._fields[name].relational else {} for name in shown}
                with self.subTest(model=model, kind=kind):
                    said = self.called(self.env[model].browse(record.id), "web_read", spec)
                    self.assertNotIn("Private", str(said))
                    if kind == "form" and self.env[model].with_user(self.contributor).has_access("create"):
                        self.called(self.env[model], "onchange", {}, [], spec, context={"default_project_id": self.shared.id})
        days = self.called(self.env["project.task"], "get_unusual_days", "2026-12-21", "2026-12-27")
        self.assertEqual((days["2026-12-23"], days["2026-12-27"]), (False, True))

    def test_canvases_and_notes_follow_the_project(self):
        shared, hidden = self.env["usl.knowledge.canvas"].create([
            {"name": "Shared board", "project_id": self.shared.id}, {"name": "Hidden board", "project_id": self.hidden.id},
        ])
        self.assertEqual(self.seen("usl.knowledge.canvas"), shared)
        shared.with_user(self.contributor).name = "Board"
        self.refused(hidden)
        with self.assertRaises(AccessError):
            hidden.with_user(self.contributor).open_info()
        # Other employees open this project, not everybody in the shared one.
        self.hidden.privacy_visibility = "employees"
        note = self.env["usl.knowledge.canvas"].create({"name": "Plan", "kind": "note", "project_id": self.hidden.id})
        self.assertFalse(note._known_in(self.shared))
        self.hidden.message_subscribe(partner_ids=self.contributor.partner_id.ids)
        self.assertTrue(note._known_in(self.shared), "Invited to both, they open the note")
        self.hidden.message_unsubscribe(partner_ids=self.contributor.partner_id.ids)
        self.assertFalse(note._known_in(self.shared))
        self.shared.message_unsubscribe(partner_ids=self.contributor.partner_id.ids)
        self.assertTrue(note._known_in(self.shared))

    def test_talks_on_the_canvases_of_their_projects(self):
        if "usl.knowledge.comment" not in self.env:
            self.skipTest("Knowledge is not installed")
        said = {"message_type": "comment", "subtype_xmlid": "mail.mt_comment"}
        for project, told in ((self.shared, True), (self.hidden, False)):
            canvas = self.env["usl.knowledge.canvas"].create({"name": "Board", "project_id": project.id})
            comment = self.env["usl.knowledge.comment"].create({"name": "Here", "canvas_id": canvas.id})
            message = comment.message_post(body="Look", partner_ids=self.contributor.partner_id.ids, **said)
            self.assertEqual(bool(self.seen("mail.message", [("id", "=", message.id)])), told)
            if told:
                self.called(comment, "message_post", body="Seen", **said)
                self.assertEqual(len(comment.message_ids.filtered(lambda one: one.message_type == "comment")), 2)
            else:
                with self.assertRaises(AccessError):
                    self.called(comment, "message_post", body="Seen", **said)

    def test_nothing_else_of_the_company(self):
        self.assertFalse(READ - set(self.env.registry), "A model of the role does not exist")
        other_apps = self.env["res.groups"].browse(
            group.id for name in ("account.group_account_manager", "sales_team.group_sale_manager", "hr.group_hr_manager")
            if (group := self.env.ref(name, raise_if_not_found=False))
        )
        for more in (self.env["res.groups"], other_apps):
            self.contributor.group_ids += more
            env = self.env(user=self.contributor.id)
            stored = [env[name] for name in env.registry if not env[name]._abstract]
            self.assertFalse({m._name for m in stored if m.has_access("read")} - READ)
            for operation in ("create", "write", "unlink"):
                self.assertFalse({m._name for m in stored if m.has_access(operation)} - WORK, operation)

    def test_works_in_their_project(self):
        env = self.env(user=self.contributor.id)
        task = env["project.task"].create({
            "name": "New", "project_id": self.shared.id, "user_ids": [Command.link(self.colleague.id)],
            "tag_ids": [Command.create({"name": "Their tag"})],
        })
        task.write({"stage_id": self.stage.id, "description": "<p>Done</p>"})
        task.message_post(body="Here it is", partner_ids=self.colleague.partner_id.ids, message_type="comment")
        env["ir.attachment"].create({"name": "plan.txt", "raw": b"plan", "res_model": "project.task", "res_id": task.id})
        task.activity_schedule("mail.mail_activity_data_todo", user_id=self.colleague.id)
        self.assertEqual(task.with_user(self.colleague).user_ids, self.colleague)
        self.assertEqual(self.task.with_user(self.contributor).message_ids, self.task.message_ids)

    def test_creates_the_milestone_of_a_card(self):
        delivery = self.env["project.project"].create({"name": "Delivery", "allow_milestones": True})
        delivery.message_subscribe(partner_ids=self.contributor.partner_id.ids)
        card = self.task.with_user(self.contributor)
        self.forget()
        action = card.action_usl_create_milestone()
        self.env[action["res_model"]].with_user(self.contributor).with_context(action["context"]).create(
            {"project_id": delivery.id},
        ).action_create()
        self.assertEqual(self.task.usl_milestone_id.project_id, delivery)

    def test_cannot_go_further(self):
        partner = self.contributor.partner_id
        for project in (self.hidden.with_user(self.contributor), self.shared.with_user(self.contributor)):
            with self.assertRaises(AccessError):
                project.name = "Theirs"
        with self.assertRaises(AccessError):
            self.task.with_user(self.contributor).project_id = self.hidden.id
        with self.assertRaises(AccessError):
            self.env["project.task"].with_user(self.contributor).create({"name": "x", "project_id": self.hidden.id})
        for record in (self.hidden, self.secret):
            try:
                record.with_user(self.contributor).message_subscribe(partner_ids=partner.ids)
            except AccessError:
                pass
            self.assertNotIn(partner, record.message_partner_ids)
            attachment = self.env["ir.attachment"].create({"name": "secret", "raw": b"x", "res_model": record._name, "res_id": record.id})
            self.refused(attachment)
            self.refused(record.message_post(body="Between us"))
        with self.assertRaises(AccessError):
            self.contributor.with_user(self.contributor).group_ids = [Command.clear()]
        with self.assertRaises(AccessError):
            self.env["usl.agent"].with_user(self.contributor).create({"name": "Helper"})

    def test_sees_the_people_of_their_projects(self):
        people = self.seen("res.partner")
        self.assertLessEqual(self.client | self.colleague.partner_id | self.contributor.partner_id, people)
        self.assertNotIn(self.stranger, people)
        self.refused(self.stranger)
        self.refused(self.client, "write")
        for elsewhere in (self.hidden, self.assigned):
            elsewhere.message_subscribe(partner_ids=self.stranger.ids)
        self.assertNotIn(self.stranger, self.seen("res.partner"))
        followers = self.seen("mail.followers", [("res_model", "=", "project.project")])
        self.assertEqual(set(followers.mapped("res_id")), set(self.shared.ids))
        self.assertIn(self.client, followers.sudo().partner_id)
        self.assertFalse(self.seen("mail.followers", [("partner_id", "=", self.stranger.id)]))
        self.assertFalse(self.seen("res.users", [("share", "=", True)]))
        found = call_kw(self.env["res.partner"].with_user(self.contributor), "name_search", ["Client"], {})
        self.assertEqual([row[0] for row in found], self.client.ids)

    def called(self, record, method, *args, **kwargs):
        """What a call sent from outside gives them."""
        self.forget()
        record = record.with_user(self.contributor)
        ids = [] if getattr(getattr(type(record), method), "_api_model", False) else [record.ids]
        return call_kw(record.browse(), method, [*ids, *args], kwargs)

    def test_a_number_does_not_give_a_name(self):
        """Odoo shows the name behind a link without a check, so what they link to must be theirs to read."""
        named = {"partner_id": {"fields": {"display_name": {}}}, "parent_id": {"fields": {"display_name": {}}}, "partner_phone": {}}
        self.stranger.phone = "+33100000000"
        photo = self.env["ir.attachment"].create({"name": "secret.png", "raw": b"x", "res_model": "project.task", "res_id": self.secret.id})
        todo = self.env["project.task"].with_user(self.contributor).create({"name": "To-do"})
        self.task.depend_on_ids = False
        for vals in (
            {"partner_id": self.stranger.id}, {"parent_id": self.secret.id}, {"displayed_image_id": photo.id},
            {"partner_id": {"id": self.stranger.id}}, {"parent_id": {"id": self.secret.id}},
            {"depend_on_ids": [Command.link(self.secret.id)]}, {"depend_on_ids": [Command.set(self.secret.ids)]},
            {"child_ids": [Command.create({"name": "Part", "partner_id": self.stranger.id})]},
            {"child_ids": [Command.update(self.task.id, {"partner_id": self.stranger.id})]},
        ):
            for task in (todo, self.task):
                with self.assertRaises(AccessError, msg=vals):
                    self.called(task, "web_save", vals, named)
                with self.assertRaises(AccessError, msg=vals):
                    self.called(task, "onchange", vals, [], {**named, **{name: {} for name in vals if name not in named}})
            # Odoo cannot create a task whose parent is given this way.
            with self.assertRaises((AccessError, TypeError), msg=vals):
                self.called(todo, "create", [{"name": "New", **vals}])
        for method, args in (("web_save", [[], {"name": "New"}, named]), ("onchange", [[], {}, [], named])):
            for number in (self.stranger.id, {"id": self.stranger.id}):
                with self.assertRaises(AccessError):
                    call_kw(todo.browse(), method, args, {"context": {"default_partner_id": number}})
        self.assertFalse(self.secret.child_ids)
        # What somebody else linked stays in the form, and the rest is saved.
        self.task.parent_id = self.secret
        form = {"name": "Renamed", "parent_id": self.secret.id}
        self.called(self.task, "onchange", form, ["name"], {"name": {}, "parent_id": {}})
        self.called(self.task, "web_save", {"name": "Renamed"}, {"name": {}})
        self.assertEqual(self.task.name, "Renamed")
        self.called(todo, "web_save", {"partner_id": self.client.id, "user_ids": [Command.link(self.colleague.id)]}, named)
        self.assertEqual(todo.partner_id, self.client)

    def test_what_odoo_proposes_does_not_block_a_task(self):
        if "sale_line_id" not in self.task._fields:
            self.skipTest("Tasks are not sold here")
        order = self.env["sale.order"].create({"partner_id": self.client.id, "order_line": [Command.create({
            "product_id": self.env["product.product"].create({"name": "Secret product", "type": "service"}).id,
        })]})
        named = {"name": {}, "sale_line_id": {"fields": {"display_name": {}}}}
        for method, args in (("web_save", [named]), ("onchange", [[], named])):
            said = self.called(self.task, method, {"name": "Sold", "sale_line_id": order.order_line.id}, *args)
            self.assertNotIn("Secret product", str(said))
        self.assertFalse(self.task.sale_line_id)
        for model in ("project.task", "project.milestone"):
            vals = {"name": "Sold", "project_id": self.shared.id}
            said = call_kw(self.env[model].with_user(self.contributor), "web_save", [[], vals, named], {
                "context": {"default_sale_line_id": order.order_line.id},
            })
            self.assertNotIn("Secret product", str(said))
            self.assertFalse(self.env[model].browse(said[0]["id"]).sale_line_id)

    def test_what_others_linked_does_not_give_a_name(self):
        """Somebody else may link what this person cannot open. They read their record, without that link."""
        self.task.parent_id = self.secret
        self.task.depend_on_ids = self.secret
        names = ["name", "parent_id", "depend_on_ids"]
        if "sale_line_id" in self.task._fields:
            order = self.env["sale.order"].create({"partner_id": self.client.id, "order_line": [Command.create({
                "product_id": self.env["product.product"].create({"name": "Unseen product", "type": "service"}).id,
            })]})
            self.shared.write({"allow_billable": True, "sale_line_id": order.order_line.id})
            self.task.sale_line_id = order.order_line
            names += ["sale_line_id", "project_sale_order_id"]
            self.assertFalse(self.called(self.shared, "read", ["sale_line_id"])[0]["sale_line_id"])
        self.assertTrue(self.task.with_user(self.colleague).read(["parent_id"])[0]["parent_id"])
        [row] = self.called(self.task, "read", names)
        self.assertEqual({name for name in names if row[name]}, {"name"})
        [row] = self.called(self.task, "web_read", {name: {"fields": {"display_name": {}}} if name != "name" else {} for name in names})
        self.assertEqual({name for name in names if row[name]}, {"name"})
        for name in names[1:]:
            if self.task._fields[name].store:
                groups = self.called(self.env["project.task"], "formatted_read_group", [("id", "=", self.task.id)], [name], ["__count"])
                self.assertNotIn("Unseen", str(groups))
                self.assertEqual(sum(group["__count"] for group in groups), 1)

    def sell(self, project):
        """Sell the work of this project, and give its order line."""
        product = self.env["product.product"].create({"name": "Hours", "type": "service", "service_policy": "delivered_milestones"})
        order = self.env["sale.order"].create({"partner_id": self.client.id, "order_line": [Command.create({"product_id": product.id})]})
        project.write({"allow_billable": True, "partner_id": self.client.id, "sale_line_id": order.order_line.id})
        return order.order_line

    def test_a_link_they_see_empty_is_not_saved_empty(self):
        """A form sends the order line back as empty, since this person sees it so. The task keeps the one Odoo gives it."""
        if "sale_line_id" not in self.task._fields:
            self.skipTest("Sales is not installed")
        line, other = self.sell(self.shared), self.sell(self.hidden)
        milestone = self.env["project.milestone"].create({"name": "Launch", "project_id": self.shared.id, "sale_line_id": other.id})
        Task = self.env["project.task"]
        new = {"name": "New", "project_id": self.shared.id, "sale_line_id": False}
        own = Task.with_user(self.contributor).create({"name": "To-do"})
        for more in (self.env["res.groups"], self.env.ref("sales_team.group_sale_salesman")):
            self.contributor.group_ids += more
            cases = {
                "new": (Task, new, {}, line),
                "sub-task of a list": (Task, {"name": "Sub-task", "project_id": self.shared.id}, {"default_sale_line_id": False}, line),
                "new with a milestone": (Task, {**new, "milestone_id": milestone.id}, {}, other),
                "moved": (own.copy({"project_id": False}), {"project_id": self.shared.id, "sale_line_id": False}, {}, line),
            }
            for case, (task, vals, context, expected) in cases.items():
                with self.subTest(case=case, sales=bool(more)):
                    [row] = self.called(task, "web_save", vals, {"sale_line_id": {}}, context=context)
                    self.assertFalse(row["sale_line_id"])
                    self.assertEqual(Task.browse(row["id"]).sale_line_id, expected)

    def test_a_task_leaves_the_order_of_its_former_customer(self):
        if "sale_line_id" not in self.task._fields:
            self.skipTest("Sales is not installed")
        line = self.sell(self.shared)
        someone = self.env["res.partner"].create({"name": "Another customer"})
        self.shared.message_subscribe(partner_ids=someone.ids)
        for customer in (someone, someone.browse()):
            for method, more in (("write", []), ("web_save", [{"partner_id": {}}])):
                with self.subTest(customer=customer.name, method=method):
                    task = self.env["project.task"].create({"name": "Sold", "project_id": self.shared.id})
                    self.assertEqual((task.sale_line_id, task.partner_id), (line, self.client))
                    self.called(task, method, {"partner_id": customer.id, "sale_line_id": False}, *more)
                    self.assertEqual(task.partner_id, customer)
                    self.assertFalse(task.sale_line_id or task.sale_order_id)

    def test_a_copy_keeps_its_order_line(self):
        if "sale_line_id" not in self.task._fields:
            self.skipTest("Sales is not installed")
        mine = self.sell(self.shared)
        line, other = self.sell(self.hidden), self.sell(self.hidden)
        self.shared.message_subscribe(partner_ids=self.colleague.partner_id.ids)
        part = {"name": "Part", "project_id": self.shared.id, "sale_line_id": other.id}
        sold, unsold = self.env["project.task"].create([
            {"name": "Sold", "project_id": self.shared.id, "sale_line_id": line.id, "child_ids": [Command.create(part)]},
            {"name": "Unsold", "project_id": self.shared.id, "sale_line_id": False},
        ])
        milestone = self.env["project.milestone"].create({
            "name": "Launch", "project_id": self.shared.id, "sale_line_id": line.id, "quantity_percentage": 0.25,
        })
        for person in (self.colleague, self.contributor):
            with self.subTest(person=person.login):
                self.forget()
                copied, blank = (sold | unsold).with_user(person).copy().sudo()
                self.assertEqual((copied.sale_line_id, copied.child_ids.sale_line_id, blank.sale_line_id), (line, other, line.browse()))
                self.assertFalse(copied.message_ids.tracking_value_ids)
                self.assertEqual(sold.with_user(person).copy({"sale_line_id": False}).sudo().child_ids.sale_line_id, other)
                again = milestone.with_user(person).copy().sudo()
                self.assertEqual((again.sale_line_id, again.quantity_percentage), (line, 0.25))
                # An archived sub-task is not copied, and a sub-task given to the copy has its own order line.
                self.env["project.task"].create({**part, "sale_line_id": line.id, "parent_id": sold.id, "sequence": -1}).active = False
                copied = sold.with_user(person).with_context(active_test=False).copy().sudo()
                self.assertEqual(copied.child_ids.mapped("sale_line_id"), other)
                unsold.sale_line_id = mine
                sold.with_user(person).copy({"child_ids": [Command.link(unsold.id)]})
                self.assertEqual(unsold.sale_line_id, mine)
                unsold.write({"parent_id": False, "sale_line_id": False})

    def test_the_next_recurring_task_keeps_its_order_line(self):
        if "sale_line_id" not in self.task._fields:
            self.skipTest("Sales is not installed")
        line = self.sell(self.shared)
        self.task.write({
            "recurring_task": True, "repeat_type": "forever", "date_deadline": "2030-01-01",
            "child_ids": [Command.create({"name": "Part", "project_id": self.shared.id})],
        })
        self.assertEqual((self.task | self.task.child_ids).sale_line_id, line)
        before = self.shared.with_context(active_test=False).task_ids
        self.called(self.task, "web_save", {"state": "1_done"}, {"state": {}})
        following = self.shared.with_context(active_test=False).task_ids - before
        self.assertEqual(sorted(following.mapped("name")), ["Part", self.task.name])
        self.assertEqual([task.sale_line_id for task in following], [line, line])
        self.assertEqual(following.recurrence_id, self.task.recurrence_id)

    def test_what_they_ask_first_stays_right_for_the_others(self):
        """Odoo keeps some answers for everybody, and this person may be the first to ask."""
        administrator = self.env.ref("base.user_admin")
        for ask in ("read", "has_group"):
            with self.subTest(ask=ask):
                self.forget()
                self.env.registry.clear_cache()
                for person in (administrator, self.colleague):
                    self.called(person, ask, ["role"] if ask == "read" else "base.group_user")
                self.forget()
                self.assertTrue(administrator.has_group("base.group_system"))
                self.assertTrue(self.env["project.task"].with_user(self.colleague).has_access("read"))

    def test_a_page_they_open_first_is_whole_for_the_others(self):
        if "account.analytic.plan" not in self.env:
            self.skipTest("Analytic accounting is not installed")
        manager = new_test_user(self.env, "role.manager", groups="project.group_project_manager,analytic.group_analytic_accounting")
        view = {}
        for first in (manager, self.contributor):
            self.env.registry.clear_cache("templates")
            for person in (first, manager):
                self.forget()
                view[first] = self.env["project.project"].with_user(person).get_view(self.env.ref("project.edit_project").id)["arch"]
        self.assertEqual(view[manager], view[self.contributor])

    def test_the_other_groups_of_the_person_do_not_count(self):
        def rights():
            self.forget()
            env = self.env(user=self.contributor)
            return {
                "models": {mode: env["ir.model.access"]._get_allowed_models(mode) for mode in ("read", "write", "create", "unlink")},
                # The numbers of the groups come in any order.
                "records": {
                    (model, mode): sorted(re.findall(r"[\w.]+", repr(env["ir.rule"]._compute_domain(model, mode))))
                    for model in READ for mode in ("read", "write", "unlink")
                },
                "fields": {
                    f"{model}.{name}" for model in READ for name, field in env[model]._fields.items()
                    if env[model].has_field_access(field, "read")
                },
                "menus": env["ir.ui.menu"]._visible_menu_ids(),
            }

        alone = rights()
        stage = self.env["project.task.type"].create({"name": "Doing", "project_ids": self.shared.ids})
        kinds = self.env.ref("base.group_user") + self.env.ref("base.group_portal") + self.env.ref("base.group_public")
        outside = kinds[1:] + self.env.ref("usl_access_control.group_ai_agent") + self.env.ref("base.group_system")
        others = self.env["res.groups"].search([]).filtered(lambda group: group.privilege_id and not group.all_implied_ids & outside)
        self.assertGreater(len(others), 20)
        self.contributor.group_ids += others - self.env.ref("usl_access_control.group_irreversible_actions")
        self.assertIn(self.env.ref("account.group_account_manager"), self.contributor.group_ids)
        together = rights()
        for kind, before in alone.items():
            with self.subTest(kind=kind):
                self.assertEqual(together[kind], before)
        self.client.credit_limit = 1234
        with self.assertRaises(AccessError):
            self.called(self.client, "read", ["credit_limit"])
        self.refused(stage, "write")
        self.assertEqual(self.called(stage, "read", ["name"])[0]["name"], "Doing")

    def test_giving_the_role_and_taking_it_off_changes_no_other_group(self):
        role, agent = self.env.ref(CONTRIBUTOR), self.env.ref("usl_access_control.group_ai_agent")
        guest = new_test_user(self.env, "role.guest", groups="base.group_portal")
        with self.assertRaisesRegex(ValidationError, "exclusive groups"):
            guest.group_ids += role
        with self.assertRaisesRegex(ValidationError, "incompatible"):
            self.contributor.group_ids += agent + self.env.ref("usl_access_control.group_irreversible_actions")

        administrator = self.env.ref("base.user_admin")
        for number, groups in enumerate((
            "base.group_system", "usl_access_control.group_distribution_administrator",
            "base.group_user,account.group_account_manager,project.group_project_manager",
        )):
            person = new_test_user(self.env, f"role.other{number}", groups=groups)
            before, rights = person.group_ids, person.all_group_ids
            for change in (Command.link(role.id), Command.unlink(role.id)):
                with self.subTest(groups=groups, change=change[0]):
                    self.forget()
                    form = person.with_user(administrator).onchange({"group_ids": [change]}, ["group_ids"], {"group_ids": {}, "role": {}})
                    self.assertNotIn("group_ids", form["value"], "The form would save other groups too")
                    person.with_user(administrator).write({"group_ids": [change]})
                    self.assertEqual(person.group_ids - role, before)
            self.assertEqual(person.all_group_ids, rights)

    def test_changes_the_repetition_of_their_own_tasks_only(self):
        repeat = {"recurring_task": True, "repeat_type": "forever", "repeat_interval": 1, "repeat_unit": "week", "date_deadline": "2030-01-01"}
        self.secret.write(repeat)
        theirs = self.secret.recurrence_id
        for method, args in (("read", [["repeat_unit"]]), ("write", [{"repeat_interval": 12}]), ("unlink", []), ("copy", [])):
            with self.subTest(method=method), self.assertRaises(AccessError):
                self.called(theirs, method, *args)
        with self.assertRaises(AccessError):
            self.called(self.task, "web_save", {"recurrence_id": theirs.id}, {})
        self.assertFalse(self.seen("project.task.recurrence"))

        # The same as a colleague does with a task of a shared project, and with a task of their own.
        Task = self.env["project.task"]
        for vals in ({"name": "Weekly", "project_id": self.shared.id}, {"name": "To-do"}):
            with self.subTest(vals=vals):
                [row] = self.called(Task, "web_save", {**vals, **repeat}, {})
                task = Task.browse(row["id"])
                self.called(task, "write", {"repeat_interval": 2})
                self.assertEqual(task.recurrence_id.repeat_interval, 2)
                before = Task.search([], order="id desc", limit=1).id
                self.called(task, "write", {"state": "1_done"})
                following = Task.search([("id", ">", before), ("name", "=", vals["name"])])
                self.assertEqual(following.recurrence_id, task.recurrence_id)
                self.assertEqual(following.date_deadline.date(), fields.Date.to_date("2030-01-15"))
                self.called(following, "copy")
                self.called(following, "action_archive")
                self.called(following, "write", {"repeat_unit": "month"})
                self.assertEqual(task.recurrence_id.repeat_unit, "month")
                self.called(task, "write", {"recurring_task": False})
                self.assertFalse(task.recurrence_id or following.recurrence_id)
        self.assertEqual((theirs.repeat_interval, theirs.task_ids), (1, self.secret))

    def test_goes_from_one_tab_of_a_project_to_another(self):
        action = self.called(self.shared, "action_view_tasks")
        tabs = self.called(self.env["ir.embedded.actions"].browse([one["id"] for one in action["embedded_action_ids"] if one["id"]]), "read", ["parent_action_id"])
        self.assertTrue(tabs)
        for tab in tabs:
            self.assertEqual(tab["parent_action_id"][0], action["id"])
        settings = self.env["res.users.settings"]._find_or_create_for_user(self.contributor)
        self.called(settings, "set_embedded_actions_setting", action["id"], self.shared.id, {"res_model": "project.task", "embedded_visibility": True})
        self.assertTrue(settings.embedded_actions_config_ids.embedded_visibility)

    def test_an_activity_does_not_move_to_a_closed_record(self):
        """Odoo writes the name of the record on the activity, and tells whoever it is assigned to."""
        activity = self.task.activity_schedule("mail.mail_activity_data_todo", user_id=self.contributor.id)
        for closed in (self.secret, self.hidden, self.stranger):
            to = {"res_model_id": self.env["ir.model"]._get_id(closed._name), "res_id": closed.id}
            for vals in (to, {**to, "user_id": self.colleague.id}):
                with self.assertRaises(AccessError, msg=closed):
                    self.called(activity, "web_save", vals, {"res_name": {}})
        self.assertEqual(activity.res_name, "Seen")
        self.called(activity, "web_save", {"summary": "Later", "date_deadline": "2030-01-01"}, {"summary": {}})
        self.called(activity, "web_save", {"res_model_id": self.env["ir.model"]._get_id("project.project"), "res_id": self.shared.id}, {})
        self.assertEqual(activity.res_name, "Shared")

    def test_hears_only_what_is_for_them(self):
        """The subject of a notification says what somebody else is told."""
        for record in (self.task, self.secret):
            record.message_post(
                body="Between us", subject="Unseen subject", message_type="comment", subtype_xmlid="mail.mt_comment",
                partner_ids=(self.colleague | self.contributor).partner_id.ids,
            )
        self.assertEqual(self.seen("mail.notification").res_partner_id, self.contributor.partner_id)
        channel = self.env["discuss.channel"].create({"name": "Unseen channel", "channel_type": "channel"})
        channel.add_members(partner_ids=self.colleague.partner_id.ids)
        self.assertNotIn(channel, self.seen("discuss.channel.member").sudo().channel_id)

    def test_a_form_about_a_closed_record_does_not_name_it(self):
        """The name of the record of a message or of an activity is found from its model and its number."""
        cases = (
            ("mail.activity", "res_model", "res_name"), ("mail.message", "model", "record_name"),
            ("mail.message", "model", "channel_id"),
        )
        channel = self.env["discuss.channel"].create({"name": "Unseen channel", "channel_type": "channel"})
        for model, on, name in cases:
            Model = self.env[model].with_user(self.contributor)
            spec = {on: {}, "res_id": {}, name: {"fields": {"display_name": {}}} if name == "channel_id" else {}}
            for closed in (self.secret, self.hidden, channel):
                about = {on: closed._name, "res_id": closed.id}
                for args, context in (([[], about, [], spec], {}), ([[], {}, [], spec], {f"default_{k}": v for k, v in about.items()})):
                    self.forget()
                    said = call_kw(Model, "onchange", args, {"context": context})
                    self.assertNotIn("Unseen", str(said), (model, name, closed))
                    self.assertNotIn("Hidden", str(said), (model, name, closed))
            if name != "channel_id":
                said = call_kw(Model, "onchange", [[], {on: "project.task", "res_id": self.task.id}, [], spec], {})
                self.assertEqual(said["value"][name], "Seen")

    def test_nobody_becomes_readable_by_following(self):
        """Their own project shows them its followers, so they cannot add somebody they do not know."""
        todo = self.env["project.task"].with_user(self.contributor).create({"name": "To-do"})
        chat = self.env["discuss.channel"].with_user(self.contributor)._create_group(partners_to=self.colleague.partner_id.ids)
        for record, method, kwargs in (
            (self.task, "message_subscribe", {"partner_ids": self.stranger.ids}),
            (todo, "message_subscribe", {"partner_ids": self.stranger.ids}),
            (self.task, "message_post", {"body": "x", "partner_ids": self.stranger.ids}),
            (self.task, "message_post", {"body": "x", "partner_ids": self.stranger.ids, "context": {"mail_post_autofollow": True}}),
            (chat, "add_members", {"partner_ids": self.stranger.ids}),
        ):
            with self.assertRaises(AccessError, msg=method):
                self.called(record, method, **kwargs)
        self.refused(self.stranger)
        found = self.task.with_user(self.contributor)._partner_find_from_emails_single([self.stranger.email, self.client.email], no_create=True)
        self.assertEqual(found, self.client)
        self.called(self.task, "message_subscribe", partner_ids=(self.client | self.colleague.partner_id).ids)
        self.assertIn(self.client, self.task.message_partner_ids)

    def test_answers_somebody_who_left_the_project(self):
        """The message stays on the task. Its author is no contact of theirs any more."""
        message = self.task.message_post(
            body="From outside", message_type="email", subtype_xmlid="mail.mt_comment",
            author_id=self.stranger.id, incoming_email_cc="unknown@example.invalid",
        )
        self.task.message_unsubscribe(partner_ids=self.stranger.ids)
        for answer in ({"reply_discussion": True}, {"reply_message": message.with_user(self.contributor)}):
            self.forget()
            task = self.task.with_user(self.contributor)
            proposed = task._message_get_suggested_recipients(no_create=False, **answer)
            self.assertNotIn(self.stranger.name, str(proposed))
        self.assertFalse(self.env["res.partner"].search([("email", "=", "unknown@example.invalid")]))
        with self.assertRaises(AccessError):
            self.called(self.task, "message_post", body="x", author_id=self.stranger.id)

    def test_writes_by_email(self):
        """The mail gateway writes with every right, in the name of who sent the email."""
        Task = self.env["project.task"].with_user(self.contributor).sudo()
        email = {
            "from": self.contributor.email, "email_from": self.contributor.email, "author_id": self.contributor.partner_id.id,
            "to": "project@example.invalid", "cc": self.stranger.email, "subject": "By email", "body": "Hello", "message_id": "<1@example.invalid>",
        }
        email["recipients"] = email["cc"]
        task = Task.browse(Task.message_new(email, {"project_id": self.shared.id}).id)
        self.assertEqual((task.name, task.project_id), ("By email", self.shared))
        self.task.with_user(self.contributor).sudo().message_update({**email, "subject": "Re"})
        self.assertNotIn(self.stranger, (task | self.task).message_partner_ids)

    def test_a_follower_of_another_company_does_not_block_a_task(self):
        elsewhere = self.env["res.partner"].create({"name": "Far", "company_id": self.env["res.company"].create({"name": "Far"}).id})
        self.shared.message_subscribe(partner_ids=elsewhere.ids)
        [task] = self.called(self.env["project.task"], "create", [{"name": "New", "project_id": self.shared.id}])
        self.assertIn(elsewhere, self.env["project.task"].browse(task).message_partner_ids)

    def test_reaches_people_and_reads_nothing_else_of_them(self):
        private = {
            "street": "1 Private street", "street2": "Floor 9", "zip": "99999", "city": "Privateville",
            "vat": "PRIVATE-VAT", "ref": "PRIVATE-REF", "comment": "<p>Private note</p>",
        }
        person = self.colleague.partner_id
        person.with_context(no_vat_validation=True).write({**private, "phone": "+33300000000"})
        views = self.called(self.env["res.partner"], "get_views", [[False, kind] for kind in ("form", "list", "kanban", "search")])
        fields = {node.get("name") for view in views["views"].values() for node in etree.fromstring(view["arch"]).iter("field")}
        self.assertFalse(fields & set(private))
        spec = {name: {} for name in ("name", "email", "phone")}
        self.assertEqual(self.called(person, "web_read", spec)[0]["phone"], "+33300000000")
        for record in (person, self.colleague):
            for name in (*private, "contact_address"):
                with self.assertRaises(AccessError, msg=name):
                    self.called(record, "web_read", {name: {}})
        with self.assertRaises(AccessError):
            self.seen("project.task", [("message_partner_ids.street", "ilike", "Private")])
        for text in ("PRIVATE-REF", "PRIVATE-VAT"):
            self.assertFalse(self.called(self.env["res.partner"], "name_search", text))
        named = person.with_user(self.contributor).with_context(show_address=True, show_vat=True).display_name
        self.assertEqual(named, person.name)
        self.assertEqual(person.with_user(self.colleague).street, "1 Private street")

    def test_no_address_opens_a_hidden_task(self):
        """This address holds a token that opens the task to whoever has it."""
        self.assertIn("access_token", self.called(self.task, "get_portal_url"))
        with self.assertRaises(AccessError):
            self.called(self.secret, "get_portal_url")

    def test_an_agent_made_for_them_reaches_nothing(self):
        agent = self.env["usl.agent"].with_user(self.colleague).create({
            "name": "Helper", "purpose": "Reads the projects", "read_only_group_ids": [Command.set(self.env.ref("project.group_project_user").ids)],
        })
        projects = self.env["project.project"].with_user(agent.user_id)
        self.assertLessEqual(self.shared | self.hidden, projects.search([]))
        self.colleague.group_ids += self.env.ref(CONTRIBUTOR)
        for model in ("project.project", "project.task", "res.partner", "account.account", "usl.knowledge.canvas"):
            self.assertFalse(self.env[model].with_user(agent.user_id).has_access("read"), model)

    def test_saves_their_own_preferences_only(self):
        view = self.env.ref("hr.res_users_view_form_preferences").id
        page = self.called(self.env["res.users"], "get_views", [[view, "form"]])["views"]["form"]["arch"]
        self.assertIn("notification_type", page)
        self.assertNotIn("usl_sender_alias_ids", page, "They cannot add an address there")
        for vals in ({"signature": "<p>Camille</p>"}, {"tz": "Europe/Paris"}, {"notification_type": "inbox"}, {"phone": "+33200000000"}):
            self.called(self.contributor, "web_save", vals, {name: {} for name in vals})
        self.assertEqual((self.contributor.tz, self.contributor.phone), ("Europe/Paris", "+33200000000"))
        self.refused(self.colleague, "write")
        self.contributor.group_ids += self.env.ref("base.group_partner_manager")
        for person in (self.client, self.colleague.partner_id):
            self.refused(person, "write")
        with self.assertRaises(AccessError):
            self.env["res.partner"].with_user(self.contributor).create({"name": "New"})

    def test_an_employee_who_gets_the_role_hears_no_more(self):
        """They may still follow what is closed to them now."""
        person = self.colleague
        channel = self.env["discuss.channel"].create({
            "name": "Whole company", "channel_type": "channel", "group_ids": self.env.ref("base.group_user").ids,
        })
        self.shared.message_subscribe(partner_ids=person.partner_id.ids)
        for task in (self.secret, self.task):
            task.message_subscribe(partner_ids=person.partner_id.ids)
        person.group_ids += self.env.ref(CONTRIBUTOR)
        for record, told in ((self.secret, False), (channel, False), (self.task, True)):
            for mentioned in ([], person.partner_id.ids):
                self.forget()
                message = record.message_post(
                    body="Between us", message_type="comment", subtype_xmlid="mail.mt_comment", partner_ids=mentioned,
                )
                self.assertEqual(person.partner_id in message.notified_partner_ids, told, (record, mentioned))
            self.forget()
            self.assertEqual(message.with_user(person).has_access("read"), told, record)
            found = self.env["mail.message"].with_user(person).search([("id", "=", message.id)])
            self.assertEqual(bool(found), told, record)
        self.forget()
        self.secret.user_ids = person
        self.assertFalse(self.secret.message_ids.notified_partner_ids & person.partner_id)

    def test_an_employee_who_gets_the_role_is_not_told_on_their_phone(self):
        """A channel tells the phones of its members, and calls them, without asking what they can read."""
        person, other = self.colleague, new_test_user(self.env, "role.member", groups="project.group_project_user")
        self.env["mail.push.device"].get_web_push_vapid_public_key()
        people = person.partner_id | other.partner_id
        for partner in people:
            self.env["mail.push.device"].create({
                "partner_id": partner.id, "endpoint": f"https://push.example.invalid/{partner.id}", "keys": json.dumps({}),
            })
        Channel = self.env["discuss.channel"]
        company = Channel.create({"name": "Whole company", "channel_type": "channel"})
        chat = Channel.create({"name": "Between us", "channel_type": "group"})
        (company | chat).add_members(partner_ids=people.ids)
        (company | chat).channel_member_ids.custom_notifications = "all"
        person.group_ids += self.env.ref(CONTRIBUTOR)
        for channel, told in ((company, other.partner_id), (chat, people)):
            with self.subTest(channel=channel.name):
                self.forget()
                with patch("odoo.addons.mail.models.mail_thread.push_to_end_point") as push:
                    channel.message_post(body="Hello", message_type="comment", subtype_xmlid="mail.mt_comment")
                self.assertEqual({call.kwargs["device"]["endpoint"].rpartition("/")[2] for call in push.call_args_list}, {*map(str, told.ids)})
                devices, *_keys = channel._web_push_get_partners_parameters(people.ids)
                self.assertEqual(devices.partner_id, told, "A call would ring")
        # Somebody else with the same contact can read the channel.
        person.copy({"login": "role.same", "partner_id": person.partner_id.id, "group_ids": other.group_ids.ids})
        self.assertEqual(company._web_push_get_partners_parameters(people.ids)[0].partner_id, people)

    def test_keeps_a_filter_for_themselves(self):
        Filters = self.env["ir.filters"].with_user(self.contributor)
        mine = {"name": "Mine", "model_id": "project.task", "domain": "[]", "user_ids": self.contributor.ids}
        self.assertTrue(Filters.create(mine))
        for people in ([], self.colleague.ids, (self.contributor | self.colleague).ids):
            with self.assertRaises(AccessError):
                Filters.create({**mine, "name": f"For {people}", "user_ids": people})

    def test_is_welcomed_by_the_bot(self):
        if hasattr(self.contributor, "_init_odoobot"):
            self.assertTrue(self.contributor.with_user(self.contributor)._init_odoobot())

    def test_leaves_a_project(self):
        activity = self.task.activity_schedule("mail.mail_activity_data_todo", summary="Ours", user_id=self.contributor.id)
        self.assertEqual(self.seen("mail.activity", [("id", "=", activity.id)]), activity)
        self.called(self.shared, "message_unsubscribe", partner_ids=self.contributor.partner_id.ids)
        for record in (self.shared, self.task, activity):
            self.refused(record)
        self.assertFalse(self.seen("mail.activity", [("id", "=", activity.id)]))

    def test_menus_and_channels(self):
        menus = self.env["ir.ui.menu"].browse(self.env["ir.ui.menu"].with_user(self.contributor)._visible_menu_ids())
        roots = menus.filtered(lambda menu: not menu.parent_id)
        self.assertEqual(set(roots.get_external_id().values()), {
            "usl_home.menu_usl_home_root", "project.menu_main_pm", "usl_knowledge.menu_root",
        })
        channel = self.env["discuss.channel"].create({
            "name": "Whole company", "channel_type": "channel", "group_ids": self.env.ref("base.group_user").ids,
        })
        newcomer = new_test_user(self.env, "role.newcomer", groups=CONTRIBUTOR)
        self.assertNotIn(newcomer.partner_id, channel.channel_partner_ids)
        self.assertIn(self.colleague.partner_id, channel.channel_partner_ids)
        self.refused(channel)

    def test_other_employees_keep_their_access(self):
        env = self.env(user=self.colleague.id)
        self.assertIn(self.stranger, env["res.partner"].search([]))
        self.assertLessEqual(self.shared | self.hidden, env["project.project"].search([]))
        self.assertTrue(env["product.template"].has_access("read"))


@tagged("post_install", "-at_install")
class TestProjectContributorPages(HttpCase):
    def test_cannot_link_obsidian(self):
        """This page gives a key, and this role has none."""
        if "usl.knowledge.canvas" not in self.env:
            self.skipTest("Knowledge is not installed")
        for login, group, status in (("role.linked", "base.group_user", 200), ("role.unlinked", CONTRIBUTOR, 403)):
            new_test_user(self.env, login, groups=group)
            self.authenticate(login, login)
            page = self.url_open(f"/usl_knowledge/obsidian/link?challenge={'c' * 43}&vault=Notes")
            self.assertEqual(page.status_code, status, login)
