from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.usl_knowledge.models.canvas_view import ACTIONS


@tagged("post_install", "-at_install")
class TestCanvasView(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create({"name": "Demo: other studio"})
        cls.member = new_test_user(cls.env, "map-member", groups="project.group_project_user")
        cls.portal = new_test_user(cls.env, "map-portal", groups="base.group_portal")
        cls.open, cls.private, cls.elsewhere, cls.shared = cls.env["project.project"].create([
            {"name": "Demo: open", "privacy_visibility": "employees", "color": 4},
            {"name": "Demo: private", "privacy_visibility": "followers"},
            {"name": "Demo: elsewhere", "privacy_visibility": "employees", "company_id": cls.company.id},
            {"name": "Demo: shared", "privacy_visibility": "portal"},
        ])
        cls.projects = cls.open + cls.private + cls.elsewhere + cls.shared
        cls.ideas, cls.doing = cls.env["project.task.type"].create(
            [{"name": name, "sequence": at, "project_ids": [(6, 0, cls.projects.ids)]} for at, name in enumerate(("Ideas", "Doing"))]
        )
        cls.tasks = cls.env["project.task"].create([
            {"name": f"In {project.name}", "project_id": project.id, "stage_id": cls.ideas.id} for project in cls.projects
        ])
        cls.done = cls.env["project.task"].create(
            {"name": "Finished", "project_id": cls.open.id, "stage_id": cls.ideas.id, "state": "1_done"}
        )
        cls.shared.message_subscribe(partner_ids=cls.portal.partner_id.ids)
        cls.shared.collaborator_ids = [(0, 0, {"partner_id": cls.portal.partner_id.id})]
        cls.env["usl.knowledge.canvas"].create(
            [{"name": "Vision", "project_id": project.id} for project in (cls.open, cls.private)]
        )

    def as_user(self, user):
        return self.env["usl.knowledge.map"].with_user(user).with_context(allowed_company_ids=user.company_ids.ids)

    def scene(self, user, group_by="stage_id", **options):
        return self.as_user(user).scene("project.project", [("id", "in", self.projects.ids)], group_by, **options)

    def test_the_view_is_on_the_actions_a_person_opens(self):
        Map = self.env["usl.knowledge.map"]
        Map._add_canvas_view()
        for xmlid in ACTIONS:
            action = self.env.ref(xmlid)
            modes = [mode for _view, mode in action.views]
            self.assertEqual(modes.count("canvas"), 1, xmlid)
            self.assertEqual(action.view_mode.split(",").count("canvas"), 1, xmlid)
        for model in ("project.project", "project.task"):
            found = self.env[model].with_user(self.member).get_views([(False, "canvas")])
            self.assertIn("<canvas", found["views"]["canvas"]["arch"])

    def test_the_scene_shows_what_the_reader_may_see(self):
        scene = self.scene(self.member)
        zones = {zone["id"]: zone for zone in scene["zones"]}
        self.assertEqual(set(zones), set(self.projects.ids) - {self.private.id, self.elsewhere.id})
        zone = zones[self.open.id]
        self.assertEqual(zone["count"], 1, "a finished task is not counted")
        # Another module may give each project stages of its own.
        own = [(column["title"], column["count"]) for column in zone["columns"] if column["value"] in (self.ideas + self.doing).ids]
        self.assertEqual(own, [("Ideas", 1), ("Doing", 0)])
        self.assertEqual([board["name"] for board in zone["boards"]], ["Vision"])
        self.assertTrue(zone["color"])
        self.assertTrue(scene["movable"])
        self.assertFalse(self.scene(self.member, "date_deadline:month")["movable"])
        self.tasks[0].date_deadline = "2030-01-12 12:00:00"
        found = self.as_user(self.member).cards("project.project", [], "stage_id", self.projects.ids)
        self.assertEqual({card["name"] for card in found["cards"]}, {"In Demo: open", "In Demo: shared"})
        self.assertEqual({card["deadline"] for card in found["cards"]}, {"2030-01-12", False}, "the page writes the date")
        self.assertEqual(found["columns"][f"{self.open.id}:{self.ideas.id}"], self.tasks[0].ids)

    def test_the_tasks_of_a_hidden_project_stay_hidden(self):
        for project in (self.private, self.elsewhere):
            domain = [("project_id", "=", project.id)]
            scene = self.as_user(self.member).scene("project.task", domain, "stage_id", project_id=project.id)
            self.assertEqual([(zone["title"], zone["count"], zone["columns"]) for zone in scene["zones"]], [(False, 0, [])])
            self.assertFalse(scene["can_create"])
            self.assertFalse(self.as_user(self.member).cards("project.task", domain, "stage_id", [0])["cards"])

    def test_a_portal_user_sees_no_more_than_in_kanban(self):
        visible = self.env["project.project"].with_user(self.portal).search([("id", "in", self.projects.ids)])
        self.assertEqual(visible, self.shared)
        scene = self.scene(self.portal)
        self.assertEqual([zone["id"] for zone in scene["zones"]], self.shared.ids)
        self.assertEqual([board for zone in scene["zones"] for board in zone["boards"]], [])
        found = self.as_user(self.portal).cards("project.project", [], "stage_id", self.projects.ids)
        self.assertEqual([card["name"] for card in found["cards"]], ["In Demo: shared"])

    def test_a_canvas_is_created_by_a_project_user_who_sees_the_project(self):
        made = self.as_user(self.member).new_canvas(self.open.id)
        canvas = self.env["usl.knowledge.canvas"].browse(made["id"])
        self.assertEqual(canvas.project_id, self.open)
        for user, project in ((self.member, self.private), (self.member, self.elsewhere), (self.portal, self.shared)):
            with self.assertRaises(AccessError):
                self.as_user(user).new_canvas(project.id)

    def test_a_canvas_names_only_what_every_reader_can_open(self):
        mine = self.member.company_id
        hidden = self.env["project.task"].create(
            {"name": "Not for everyone", "project_id": self.open.id, "stage_id": self.ideas.id, "company_id": mine.id}
        )
        self.assertFalse(self.open.company_id)
        for model, domain, zones in (
            ("project.project", [("id", "=", self.open.id)], self.open.ids),
            ("project.task", [("project_id", "=", self.open.id)], self.open.ids),
        ):
            cards = {card["id"]: card for card in self.as_user(self.member).cards(model, domain, "stage_id", zones)["cards"]}
            self.assertEqual((cards[hidden.id]["name"], cards[hidden.id]["label"]), ("Not for everyone", f"Task #{hidden.id}"))
            self.assertEqual(cards[self.tasks[0].id]["label"], "In Demo: open")

    def test_a_canvas_is_offered_only_for_titles_every_reader_may_know(self):
        Map = self.as_user(self.member)
        domain = [("project_id", "=", self.open.id)]
        offered = {
            name: Map.scene("project.task", domain, name, project_id=self.open.id)["can_create"]
            for name in ("stage_id", "milestone_id", "priority", "date_deadline:month", "parent_id", "partner_id", "user_ids", "personal_stage_type_id", "name")
        }
        self.assertEqual([name for name, can in offered.items() if can], ["stage_id", "milestone_id", "priority", "date_deadline:month"])

    def test_each_project_has_its_own_milestones(self):
        projects = self.open + self.shared
        projects.allow_milestones = True
        self.env["project.milestone"].create([{"name": f"Launch {project.name}", "project_id": project.id} for project in projects])
        found = self.scene(self.member, "milestone_id")["zones"]
        zones = {zone["id"]: [column["title"] for column in zone["columns"] if column["value"]] for zone in found}
        self.assertEqual(zones, {project.id: [f"Launch {project.name}"] for project in projects})

    def test_an_archived_project_shows_what_kanban_shows(self):
        self.open.active = False
        archived = [("id", "in", self.projects.ids), ("active", "=", False)]
        Map = self.as_user(self.member)
        [zone] = Map.scene("project.project", archived, "stage_id")["zones"]
        # Read alone, as the Kanban of archived projects reads only those.
        project = self.env["project.project"].with_user(self.member).browse(self.open.id)
        self.assertEqual((zone["id"], zone["count"]), (self.open.id, project.open_task_count))
        self.assertEqual(zone["count"], 1)
        self.assertEqual(len(Map.cards("project.project", archived, "stage_id", self.open.ids)["cards"]), 1)
        # Opened from there, as the action of the project does.
        action = project.action_view_tasks()
        self.assertFalse(action["context"]["active_test"])
        inside = Map.with_context(action["context"])
        domain = [("project_id", "=", self.open.id)]
        [zone] = inside.scene("project.task", domain, "stage_id", project_id=self.open.id)["zones"]
        self.assertEqual((zone["title"], zone["count"]), ("Demo: open", 2))
        self.assertIn("Doing", [column["title"] for column in zone["columns"]])
        self.assertEqual(len(inside.cards("project.task", domain, "stage_id", self.open.ids)["cards"]), 2)
        # Among other projects, its tasks stay archived.
        both = [("id", "in", self.projects.ids), ("active", "in", [True, False])]
        counts = {zone["id"]: zone["count"] for zone in Map.scene("project.project", both, "stage_id")["zones"]}
        self.assertEqual((counts[self.open.id], counts[self.shared.id]), (0, 1))
        found = Map.cards("project.project", both, "stage_id", self.open.ids)
        self.assertFalse(found["cards"])

    def test_an_empty_column_has_the_name_odoo_gives_it(self):
        Map = self.as_user(self.member)
        private = self.env["project.task"].create({"name": "Mine only", "project_id": False, "user_ids": [(6, 0, self.member.ids)]})
        self.tasks[0].user_ids = False
        for task, name in ((private, "project_id"), (self.tasks[0], "user_ids")):
            [zone] = Map.scene("project.task", [("id", "=", task.id)], name)["zones"]
            [column] = zone["columns"]
            self.assertEqual((column["value"], column["count"]), (False, 1))
            self.assertEqual(column["title"], task._fields[name]._description_falsy_value_label(Map.env))

    def choose(self, task, field, value, known, user=None, person=None, **more):
        """What the map asks of Odoo when a card is let go in another column."""
        choice = {"id": task.id, "field": field, "value": value, "known": known, "user": person and person.id, "since": str(task.sudo().write_date), **more}
        [answer] = self.env["usl.knowledge.canvas"].with_user(user or self.member).change_tasks([choice])
        return answer["result"]

    def test_a_card_changes_column(self):
        task, ideas, doing = self.tasks[0], self.ideas.id, self.doing.id
        self.assertEqual(self.choose(task, "stage_id", doing, [ideas]), "done")
        self.assertEqual((task.stage_id, task.write_uid), (self.doing, self.member))
        self.assertEqual(self.choose(task, "stage_id", doing, [ideas]), "done")
        self.env.cr.precommit.run()
        # Somebody put the task back: only the history says so.
        task.stage_id = ideas
        self.env.cr.precommit.run()
        self.assertEqual(self.choose(task, "stage_id", doing, [ideas], since="2000-01-01 00:00:00"), "changed")
        self.assertEqual(self.choose(task, "stage_id", False, [doing]), "changed")
        self.assertEqual(task.stage_id, self.ideas)
        self.assertEqual(self.choose(self.tasks[1], "stage_id", doing, [ideas]), "missing")
        self.assertEqual(self.tasks[1].stage_id, self.ideas)

    def test_a_card_goes_to_a_milestone_and_out_of_it(self):
        task = self.tasks[0]
        self.open.allow_milestones = True
        spring = self.env["project.milestone"].create({"name": "Spring", "project_id": self.open.id})
        self.assertEqual(self.choose(task, "milestone_id", spring.id, [False]), "done")
        self.assertEqual(task.milestone_id, spring)
        self.assertEqual(self.choose(task, "milestone_id", False, [spring.id]), "done")
        self.assertFalse(task.milestone_id)

    def test_my_tasks_move_between_my_own_stages(self):
        task = self.tasks[0]
        task.user_ids = self.member
        mine = self.env["project.task.type"].with_user(self.member).search([("user_id", "=", self.member.id)])
        first = task.with_user(self.member).personal_stage_type_id
        other = (mine - first)[0]
        self.assertEqual(self.choose(task, "personal_stage_type_id", other.id, first.ids), "done")
        self.assertEqual(task.with_user(self.member).personal_stage_type_id, other)

    def test_a_personal_stage_chosen_last_on_another_device_stays(self):
        task = self.tasks[0]
        task.user_ids = self.member
        own = task.with_user(self.member)
        first = own.personal_stage_type_id
        other = (self.env["project.task.type"].with_user(self.member).search([("user_id", "=", self.member.id)]) - first)[0]
        Map, domain = self.as_user(self.member), [("id", "=", task.id)]

        def since():
            return Map.cards("project.task", domain, "personal_stage_type_id", [0])["cards"][0]["since"]

        def move(stage, date):
            """Odoo keeps no history of it: this row says when it last changed."""
            own.personal_stage_type_id = stage
            self.env.flush_all()
            self.env.cr.execute("UPDATE project_task_user_rel SET write_date = %s WHERE task_id = %s AND user_id = %s", (date, task.id, self.member.id))
            self.env.invalidate_all()

        move(first, "2098-01-01 10:00:00.25")
        # The card says so, even when the task itself did not change since.
        shown = since()
        self.assertEqual(shown, "2098-01-01 10:00:00.250000")
        # The move was applied, its answer was lost, and the person put the task back elsewhere.
        move(first, "2098-01-01 10:00:00.75")
        choice = {"value": other.id, "known": first.ids, "since": shown}
        self.assertEqual(self.choose(task, "personal_stage_type_id", **choice), "changed")
        self.assertEqual(own.personal_stage_type_id, first)
        # From the card as it is now, it moves.
        self.assertEqual(self.choose(task, "personal_stage_type_id", **{**choice, "since": since()}), "done")
        self.assertEqual(own.personal_stage_type_id, other)
        # The answer dates the card, for the next move.
        move(other, "2098-01-01 10:00:01.5")
        [answer] = self.env["usl.knowledge.canvas"].with_user(self.member).change_tasks(
            [{"id": task.id, "field": "personal_stage_type_id", "value": other.id, "known": first.ids, "since": shown}]
        )
        self.assertEqual((answer["result"], answer["card"]["since"]), ("done", "2098-01-01 10:00:01.500000"))

    def test_a_card_moves_only_where_odoo_says_when_a_task_changed(self):
        Map = self.as_user(self.member)
        for field in ("stage_id", "milestone_id", "user_ids", "project_id", "priority", "state", "partner_id", "personal_stage_type_id"):
            self.assertTrue(Map._movable(field), field)
        for field in ("company_id", "color", "partner_phone", "create_date:month", "tag_ids"):
            self.assertFalse(Map._movable(field), field)

    def test_a_task_that_leaves_its_project_keeps_a_reader(self):
        self.tasks[0].user_ids = False
        self.assertEqual(self.choose(self.tasks[0], "project_id", False, self.open.ids), "done")
        self.assertEqual((self.tasks[0].project_id.id, self.tasks[0].user_ids), (False, self.member))

    def test_only_columns_that_take_a_card_change_a_task(self):
        task = self.tasks[0]
        for field, value in (("description", "<p>Gone</p>"), ("tag_ids", False), ("create_uid", self.member.id), ("color", 3), ("project_id.name", "x"), ("no_such_field", 1)):
            self.assertEqual(self.choose(task, field, value, [False]), "refused", field)

    def test_an_unknown_grouping_is_refused(self):
        with self.assertRaises(UserError):
            self.scene(self.member, "no_such_field")
