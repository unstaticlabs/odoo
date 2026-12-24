from odoo import Command
from odoo.exceptions import AccessError
from odoo.service.model import call_kw
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.usl_access_control.models.project_contributor import CONTRIBUTOR, READ, WORK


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

    def refused(self, record, operation="read"):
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

    def test_canvases_and_notes_follow_the_project(self):
        shared, hidden = self.env["usl.knowledge.canvas"].create([
            {"name": "Shared board", "project_id": self.shared.id}, {"name": "Hidden board", "project_id": self.hidden.id},
        ])
        self.assertEqual(self.seen("usl.knowledge.canvas"), shared)
        shared.with_user(self.contributor).name = "Board"
        self.refused(hidden)
        with self.assertRaises(AccessError):
            hidden.with_user(self.contributor).open_info()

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
