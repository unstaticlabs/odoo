from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, HttpCase, TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger
from psycopg2 import IntegrityError


@tagged("usl_project", "post_install", "-at_install")
class TestCardMilestone(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.group_user").write({"implied_ids": [Command.link(
            cls.env.ref("project.group_project_milestone").id)]})
        cls.user = new_test_user(cls.env, "qa.card.user", groups="project.group_project_user")
        cls.outsider = new_test_user(cls.env, "qa.card.outsider", groups="project.group_project_user")
        cls.planning, cls.delivery, cls.private = cls.env["project.project"].create([
            {"name": "[QA Card] Planning", "privacy_visibility": "employees"},
            {"name": "[QA Card] Delivery", "privacy_visibility": "employees", "allow_milestones": True},
            {"name": "[QA Card] Private delivery", "privacy_visibility": "followers", "allow_milestones": True},
        ])
        cls.private.message_subscribe(cls.user.partner_id.ids)
        cls.card = cls.env["project.task"].create({
            "name": "[QA Card] Open the shop", "project_id": cls.planning.id,
            "date_deadline": "2027-03-05 10:00:00",
        })
        cls.milestone = cls._milestone("[QA Card] Shop opening")

    @classmethod
    def _milestone(cls, name, project=None):
        return cls.env["project.milestone"].create({"name": name, "project_id": (project or cls.delivery).id})

    def _task(self, name, milestone=False, project=None):
        return self.env["project.task"].create({
            "name": name, "project_id": (project or self.delivery).id, "milestone_id": milestone and milestone.id,
        })

    def _card(self, user=None):
        return self.card.with_user(user or self.user)

    def _dialog(self, user=None, **values):
        action = self._card(user).action_usl_create_milestone()
        return self.env[action["res_model"]].with_user(user or self.user).with_context(action["context"]).create(values)

    def test_create_milestone_takes_the_card_name_and_deadline_and_links_it(self):
        dialog = self._dialog(project_id=self.delivery.id)
        self.assertEqual(dialog.name, self.card.name)
        self.assertEqual(str(dialog.deadline), "2027-03-05")
        dialog.action_create()
        milestone = self.card.usl_milestone_id
        self.assertEqual((milestone.name, milestone.project_id), (self.card.name, self.delivery))
        self.assertEqual(str(milestone.deadline), "2027-03-05")
        self.assertEqual(milestone.with_user(self.user).usl_card_id, self.card)

    def test_a_second_milestone_is_not_created_for_a_linked_card(self):
        dialog = self._dialog(project_id=self.delivery.id)
        self.card.usl_milestone_id = self.milestone
        with self.assertRaisesRegex(UserError, "already has a milestone"):
            dialog.action_create()

    def test_a_milestone_cannot_be_created_in_a_project_without_milestones_or_in_its_own(self):
        with self.assertRaisesRegex(UserError, "does not use milestones"):
            self._dialog(project_id=self.planning.id).action_create()
        self.planning.allow_milestones = True
        with self.assertRaisesRegex(ValidationError, "another project"):
            self._dialog(project_id=self.planning.id).action_create()

    def test_link_an_existing_milestone_from_the_form(self):
        with Form(self._card()) as form:
            form.usl_milestone_id = self.milestone
        self.assertEqual(self.card.usl_milestone_id, self.milestone)

    def test_a_milestone_belongs_to_one_card(self):
        self._card().usl_milestone_id = self.milestone
        other = self.env["project.task"].create({"name": "[QA Card] Second", "project_id": self.planning.id})
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            other.usl_milestone_id = self.milestone
            other.flush_recordset()

    def test_the_picker_offers_only_free_milestones(self):
        free = self._milestone("[QA Card] Free")
        self.card.usl_milestone_id = self.milestone
        offered = self.env["project.milestone"].with_user(self.user).search([
            ("project_id", "=", self.delivery.id), ("usl_card_id", "=", False),
        ])
        self.assertEqual(offered, free)

    def test_copies_do_not_carry_the_link(self):
        self.card.usl_milestone_id = self.milestone
        self.assertFalse(self.card.copy().usl_milestone_id)
        self.assertFalse(self.planning.copy().task_ids.usl_milestone_id)
        self.delivery.copy()
        self.assertEqual(self.env["project.task"].search([("usl_milestone_id.project_id", "=", self.delivery.id)]), self.card)

    def test_deleting_the_milestone_clears_the_link_and_deleting_the_card_keeps_it(self):
        self.card.usl_milestone_id = self.milestone
        self.milestone.unlink()
        self.assertTrue(self.card.exists())
        self.assertFalse(self.card.usl_milestone_id)
        kept = self._milestone("[QA Card] Kept")
        self.card.usl_milestone_id = kept
        self.card.unlink()
        self.assertTrue(kept.exists())

    def test_add_attach_move_and_detach_tasks_from_the_card(self):
        self.card.usl_milestone_id = self.milestone
        other = self._milestone("[QA Card] Earlier")
        loose, taken = self._task("[QA Card] Loose"), self._task("[QA Card] Taken", other)
        # Defaults of the screen the card was opened from must not reach the tasks.
        card = self._card().with_context(default_project_id=self.planning.id, default_parent_id=self.card.id)
        card.write({"usl_milestone_task_ids": [
            Command.create({"name": "[QA Card] New"}), Command.link(loose.id), Command.link(taken.id),
        ]})
        tasks = card.usl_milestone_task_ids
        self.assertEqual(set(tasks.mapped("name")), {"[QA Card] New", "[QA Card] Loose", "[QA Card] Taken"})
        self.assertEqual(tasks.project_id, self.delivery)
        self.assertFalse(tasks.parent_id)
        self.assertEqual(taken.milestone_id, self.milestone, "attaching moves it from the other milestone")
        card.write({"usl_milestone_task_ids": [Command.unlink(loose.id)]})
        self.assertFalse(loose.milestone_id)
        self.assertTrue(loose.exists())

    def test_cards_created_together_each_get_their_own_task_list(self):
        other = self._milestone("[QA Card] Second opening")
        first, second = self._task("[QA Card] First"), self._task("[QA Card] Second")
        vals_list = [{
            "name": name, "project_id": self.planning.id, "usl_milestone_id": milestone.id,
            **({"usl_milestone_task_ids": [Command.link(task.id)]} if task else {}),
        } for name, milestone, task in (
            ("[QA Card] A", self.milestone, first),
            ("[QA Card] B", self._milestone("[QA Card] No list"), None),
            ("[QA Card] C", other, second),
        )]
        cards = self.env["project.task"].with_user(self.user).create(vals_list)
        self.assertEqual(cards.mapped("name"), ["[QA Card] A", "[QA Card] B", "[QA Card] C"])
        self.assertEqual((first.milestone_id, second.milestone_id), (self.milestone, other))

    def test_only_tasks_of_the_milestone_project_can_be_attached(self):
        self.card.usl_milestone_id = self.milestone
        elsewhere = self._task("[QA Card] Elsewhere", project=self.planning)
        with self.assertRaisesRegex(UserError, "milestone's project"):
            self._card().write({"usl_milestone_task_ids": [Command.link(elsewhere.id)]})
        self.assertFalse(elsewhere.milestone_id)

    def test_unlinking_keeps_the_milestone_and_its_tasks(self):
        self.card.usl_milestone_id = self.milestone
        task = self._task("[QA Card] Stays", self.milestone)
        self._card().action_usl_unlink_milestone()
        self.assertFalse(self.card.usl_milestone_id)
        self.assertEqual(task.milestone_id, self.milestone)

    def test_changing_the_link_in_the_form_never_detaches_the_former_tasks(self):
        self.card.usl_milestone_id = self.milestone
        task = self._task("[QA Card] Stays", self.milestone)
        other = self._milestone("[QA Card] Other")
        # What a form sends after the link changed: the former tasks as removed.
        for milestone in (other.id, False):
            self._card().write({"usl_milestone_id": milestone, "usl_milestone_task_ids": [Command.unlink(task.id)]})
            self.assertEqual(task.milestone_id, self.milestone)

    def test_the_tab_shows_on_planning_cards_and_on_linked_cards(self):
        self.assertTrue(self._card().usl_show_milestone_tab)
        own = self._task("[QA Card] Delivery work").with_user(self.user)
        self.assertFalse(own.usl_show_milestone_tab, "its project has milestones of its own")
        self.assertFalse(self.env["project.task"].create({"name": "[QA Card] Private"}).usl_show_milestone_tab)
        other = self._milestone("[QA Card] From delivery", self.private)
        own.sudo().usl_milestone_id = other
        own.invalidate_recordset()
        self.assertTrue(own.usl_show_milestone_tab)

    def test_the_tab_and_its_fields_follow_the_milestone_feature(self):
        arch = self.env["project.task"].with_user(self.user).get_view(
            self.env.ref("project.view_task_form2").id, "form")["arch"]
        self.assertIn('name="usl_milestone"', arch)
        self.env.ref("base.group_user").write({"implied_ids": [Command.unlink(
            self.env.ref("project.group_project_milestone").id)]})
        self.user.write({"group_ids": [Command.unlink(self.env.ref("project.group_project_milestone").id)]})
        arch = self.env["project.task"].with_user(self.user).get_view(
            self.env.ref("project.view_task_form2").id, "form")["arch"]
        self.assertNotIn('name="usl_milestone"', arch)

    def test_without_the_other_project_the_card_opens_and_names_nothing(self):
        milestone = self._milestone("[QA Card] Secret release", self.private)
        task = self._task("[QA Card] Secret task", milestone, self.private)
        self.card.usl_milestone_id = milestone
        card = self._card(self.outsider)
        values = card.web_read({
            "name": {}, "usl_show_milestone_tab": {}, "usl_milestone_deadline": {},
            "usl_milestone_task_ids": {"fields": {"name": {}}},
        })[0]
        self.assertFalse(values["usl_show_milestone_tab"])
        self.assertFalse(values["usl_milestone_task_ids"])
        self.assertNotIn(task.name, str(values))
        label = card.web_read({"usl_milestone_id": {
            "fields": {"display_name": {}}, "context": {"usl_milestone_with_project": True},
        }})[0]["usl_milestone_id"]["display_name"]
        self.assertNotIn(self.private.name, label)
        self.assertEqual(self._card().usl_milestone_task_ids, task)

    def test_the_milestone_names_its_card_only_to_those_who_read_it(self):
        self.planning.privacy_visibility = "followers"
        self.planning.message_subscribe(self.user.partner_id.ids)
        self.card.usl_milestone_id = self.milestone
        self.assertEqual(self.milestone.with_user(self.user).usl_card_id, self.card)
        self.assertFalse(self.milestone.with_user(self.outsider).usl_card_id)

    def test_reading_the_other_project_without_writing_changes_nothing_there(self):
        self.card.usl_milestone_id = self.milestone
        task, loose = self._task("[QA Card] Kept", self.milestone), self._task("[QA Card] Loose")
        # A global rule narrows every group: this person still reads the delivery tasks.
        self.env["ir.rule"].create({
            "name": "[QA Card] Delivery is read only", "model_id": self.env.ref("project.model_project_task").id,
            "domain_force": f"[('project_id', '!=', {self.delivery.id})]", "perm_read": False,
        })
        card = self._card()
        self.assertEqual(card.usl_milestone_task_ids, task)
        for command in (Command.unlink(task.id), Command.link(loose.id), Command.create({"name": "[QA Card] No"}),
                        Command.update(task.id, {"name": "[QA Card] Renamed"})):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                card.write({"usl_milestone_task_ids": [command]})
        self.assertEqual((task.milestone_id, loose.milestone_id, task.name), (self.milestone, loose.milestone_id.browse(), "[QA Card] Kept"))

    def test_linking_a_milestone_needs_the_right_to_write_it(self):
        secret = self._milestone("[QA Card] Secret", self.private)
        with self.assertRaises(AccessError):
            self._card(self.outsider).usl_milestone_id = secret
        with self.assertRaises(AccessError):
            self.env["project.task"].with_user(self.outsider).create({
                "name": "[QA Card] Probe", "project_id": self.planning.id, "usl_milestone_id": secret.id,
            })

    def test_a_defaulted_link_needs_the_right_to_write_the_milestone(self):
        secret = self._milestone("[QA Card] Secret", self.private)
        tasks = self.env["project.task"].with_user(self.outsider).with_context(default_usl_milestone_id=secret.id)
        for values in ({"name": "[QA Card] Probe", "project_id": self.planning.id}, {"name": "[QA Card] Private"}):
            with self.assertRaises(AccessError):
                tasks.create(values)
        self.assertFalse(secret.usl_card_id)
        card = tasks.with_user(self.user).create({"name": "[QA Card] Allowed", "project_id": self.planning.id})
        self.assertEqual(card.usl_milestone_id, secret)

    def test_the_list_applies_its_commands_in_order(self):
        self.card.usl_milestone_id = self.milestone
        task = self._task("[QA Card] Loose")
        for commands, attached in (
            ([Command.set([task.id]), Command.set([])], False),
            ([Command.link(task.id), Command.unlink(task.id)], False),
            ([Command.link(task.id), Command.clear()], False),
            ([Command.unlink(task.id), Command.link(task.id)], True),
            ([Command.clear(), Command.set([task.id])], True),
        ):
            task.milestone_id = False
            self._card().write({"usl_milestone_task_ids": commands})
            self.assertEqual(task.milestone_id, self.milestone if attached else self.milestone.browse(), commands)
        archived = self._task("[QA Card] Archived", self.milestone)
        archived.active = False
        self._card().write({"usl_milestone_task_ids": [Command.set([])]})
        self.assertFalse(task.milestone_id)
        self.assertEqual(archived.milestone_id, self.milestone)

    def test_values_read_before_a_change_of_the_list_or_the_link_are_read_again(self):
        card = self._card()
        milestone = self.milestone.with_user(self.user)
        self.assertFalse(milestone.usl_card_id)
        card.usl_milestone_id = self.milestone
        self.assertEqual(milestone.usl_card_id, self.card)
        self.assertFalse(card.usl_milestone_task_ids)
        task = self._task("[QA Card] Added")
        card.write({"usl_milestone_task_ids": [Command.link(task.id)]})
        self.assertEqual(card.usl_milestone_task_ids, task)
        card.action_usl_unlink_milestone()
        self.assertFalse(milestone.usl_card_id)

    def test_milestones_are_searched_by_the_text_of_a_card_the_person_reads(self):
        hidden_board = self.env["project.project"].create(
            {"name": "[QA Card] Closed board", "privacy_visibility": "followers"})
        hidden = self.env["project.task"].create({"name": "[QA Card] Open the depot", "project_id": hidden_board.id})
        other, free = self._milestone("[QA Card] Depot"), self._milestone("[QA Card] Free")
        self.card.usl_milestone_id = self.milestone
        hidden.usl_milestone_id = other

        def search(*condition):
            return self.env["project.milestone"].with_user(self.user).search(
                [("id", "in", (self.milestone | other | free).ids), condition])

        self.assertEqual(search("usl_card_id", "ilike", "Open the"), self.milestone)
        self.assertEqual(search("usl_card_id", "=", self.card.name), self.milestone)
        self.assertEqual(search("usl_card_id.name", "ilike", "Open the"), self.milestone)
        self.assertFalse(search("usl_card_id", "ilike", "depot"))
        self.assertEqual(search("usl_card_id", "not ilike", "Open the"), other | free)

    def test_a_milestone_cannot_move_to_the_project_of_its_card(self):
        self.planning.allow_milestones = True
        self.card.usl_milestone_id = self.milestone
        for active in (True, False):
            self.card.active = active
            with self.assertRaisesRegex(ValidationError, "another project"), self.env.cr.savepoint():
                self.milestone.with_user(self.user).project_id = self.planning
        self.assertEqual(self.milestone.project_id, self.delivery)

    def test_writing_the_list_needs_the_right_to_write_the_card(self):
        self.card.usl_milestone_id = self.milestone
        task = self._task("[QA Card] Kept", self.milestone)
        self.env["ir.rule"].create({
            "name": "[QA Card] Planning is read only", "model_id": self.env.ref("project.model_project_task").id,
            "domain_force": f"[('project_id', '!=', {self.planning.id})]", "perm_read": False,
        })
        with self.assertRaises(AccessError):
            self._card().write({"usl_milestone_task_ids": [Command.unlink(task.id)]})
        self.assertEqual(task.milestone_id, self.milestone)

    def test_a_portal_collaborator_changes_no_task_through_the_list(self):
        portal = new_test_user(self.env, "qa.card.collaborator", groups="base.group_portal")
        self.planning.privacy_visibility = "portal"
        self.planning.message_subscribe(portal.partner_id.ids)
        self.env["project.collaborator"].create({"project_id": self.planning.id, "partner_id": portal.partner_id.id})
        self.card.usl_milestone_id = self.milestone
        kept, loose = self._task("[QA Card] Kept", self.milestone), self._task("[QA Card] Loose")
        for command in (Command.unlink(kept.id), Command.link(loose.id), Command.create({"name": "[QA Card] No"})):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._card(portal).write({"usl_milestone_task_ids": [command]})
        self.assertEqual(self.env["project.task"].search([("milestone_id", "=", self.milestone.id)]), kept)

    def test_the_portal_reads_none_of_it(self):
        portal = new_test_user(self.env, "qa.card.portal", groups="base.group_portal")
        task_fields = self.env["project.task"].with_user(portal)
        for name in ("usl_milestone_id", "usl_milestone_task_ids", "usl_milestone_deadline", "usl_show_milestone_tab"):
            self.assertFalse(task_fields.has_field_access(task_fields._fields[name], "read"), name)
        milestones = self.env["project.milestone"].with_user(portal)
        self.assertFalse(milestones.has_field_access(milestones._fields["usl_card_id"], "read"))
        self.assertNotIn("usl_card_id", milestones.get_view(view_type="form")["arch"])


@tagged("usl_project_tour", "post_install", "-at_install")
class TestCardMilestoneTour(HttpCase):
    def test_create_a_milestone_add_a_task_and_unlink(self):
        self.env.ref("base.group_user").write({"implied_ids": [Command.link(
            self.env.ref("project.group_project_milestone").id)]})
        user = new_test_user(self.env, "qa.card.tour", groups="project.group_project_user")
        planning, delivery = self.env["project.project"].create([
            {"name": "[QA Card] Planning", "privacy_visibility": "employees"},
            {"name": "[QA Card] Delivery", "privacy_visibility": "employees", "allow_milestones": True},
        ])
        card = self.env["project.task"].create({"name": "[QA Card] Open the shop", "project_id": planning.id})
        self.start_tour(f"/odoo/project.task/{card.id}", "usl_card_milestone", login=user.login)
        milestone = self.env["project.milestone"].search([("project_id", "=", delivery.id)])
        self.assertEqual(milestone.name, card.name)
        self.assertEqual(milestone.task_ids.mapped("name"), ["[QA Card] Order the shelves"])
        self.assertFalse(card.usl_milestone_id)
