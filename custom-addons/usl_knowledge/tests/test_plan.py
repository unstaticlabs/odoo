from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ConcurrencyError, UserError
from odoo.http.session import SessionExpiredException
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.usl_knowledge.models import live_service

from .test_canvas import CanvasCase

CONTRIBUTOR = "usl_access_control.group_project_contributor"


class PlanCase(CanvasCase):
    """The same two projects, on a server with a live service."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.startClassPatcher(patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": "http://live.test/", "USL_KNOWLEDGE_LIVE_PUBLIC_URL": "https://live.test/"}))
        cls.Canvas = cls.env["usl.knowledge.canvas"]

    def as_user(self, user, **context):
        return self.env["usl.knowledge.map"].with_user(user).with_context(allowed_company_ids=user.company_ids.ids, **context)

    def open(self, user=None, project=None):
        return self.as_user(user or self.member).open_plan((project or self.project).id)

    def plan(self, project=None):
        return self.Canvas.browse(self.open(self.env.ref("base.user_admin"), project)["canvas"])

    def tasks(self, group_by="stage_id", domain=(), user=None, project=None, order="", **context):
        return self.as_user(user or self.member, **context).plan_tasks((project or self.project).id, list(domain), group_by, order)

    def count_queries(self, action):
        self.env.flush_all()
        self.env.transaction.clear()
        before = self.env.cr.sql_log_count
        action()
        return self.env.cr.sql_log_count - before


@tagged("post_install", "-at_install")
class TestPlan(PlanCase):
    def test_whoever_writes_first_makes_the_plan_of_everybody(self):
        [launch] = self.milestones(self.project, "Launch")
        self.canvas.sequence = 20
        other = self.Canvas.create({"name": "Budget", "project_id": self.project.id})
        gone = self.Canvas.create({"name": "Gone", "project_id": self.project.id})
        gone.unlink()
        self.Canvas.create({"name": "Read me", "kind": "note", "project_id": self.project.id})
        said = self.open()
        plan = self.Canvas.browse(said["canvas"])
        self.assertEqual((plan.name, plan.path, plan.project_id, plan.is_plan, plan.create_uid), ("Plan", "Demo studio/Plan.canvas", self.project, True, self.member))
        self.assertEqual(self.open(self.outsider)["canvas"], plan.id)
        self.assertEqual({**said, "stages": [one["id"] for one in said["stages"]], "user": said["user"]["id"]}, {
            "live": True,
            "canvas": plan.id,
            "project": "Demo: studio",
            "user": self.member.id,
            "write": True,
            "stages": self.project.type_ids.sorted("sequence").ids,
            "milestones": [{"id": launch.id, "name": "Launch", "is_reached": False}],
            "boards": [{"id": one.id, "name": one.name, "path": one.path} for one in (other, self.canvas)],
        })
        # The page of a plan is the one of its project: its own page has to know.
        self.assertEqual((plan.open_info()["plan"], self.canvas.open_info()["plan"]), (True, False))
        self.assertEqual([one["is_plan"] for one in self.canvas.resolve([plan.path, other.path])], [True, False])

    def test_without_the_live_service_there_is_no_plan(self):
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": ""}):
            said = self.open()
        self.assertEqual((said["live"], said["canvas"], [one["id"] for one in said["boards"]]), (False, False, self.canvas.ids))
        self.assertFalse(self.Canvas.search([("is_plan", "=", True)]))
        self.plan()
        with patch.dict("os.environ", {"USL_KNOWLEDGE_LIVE_URL": ""}):
            self.assertIs(self.open()["canvas"], False)

    def test_another_canvas_may_have_its_name(self):
        self.Canvas.create({"name": "Plan", "project_id": self.project.id})
        self.assertEqual(self.plan().path, "Demo studio/Plan 2.canvas")

    def test_two_people_who_open_it_first_get_the_same_one(self):
        plan = self.plan()
        # What a request that started just before does: Odoo starts it again, and nobody hears of it.
        with mute_logger("odoo.sql_db"), self.assertRaises(ConcurrencyError), self.env.cr.savepoint():
            self.Canvas.with_user(self.member)._create_plan(self.project)
        self.assertEqual(self.open()["canvas"], plan.id)

    def test_only_odoo_chooses_the_plan(self):
        Canvas = self.Canvas.with_user(self.member)
        vals = {"name": "Mine", "project_id": self.project.id}
        self.assertFalse(Canvas.create({**vals, "is_plan": True}).is_plan)
        self.assertFalse(Canvas.with_context(default_is_plan=True).create(vals).is_plan)
        for canvas, value in ((self.canvas, True), (self.plan(), False)):
            with self.assertRaises(AccessError):
                canvas.with_user(self.member).is_plan = value
        self.assertFalse(self.plan().copy().is_plan)

    def test_it_stays_as_long_as_its_project(self):
        plan, manager = self.plan(self.private), new_test_user(self.env, "plan-manager", groups="project.group_project_manager")
        self.private.message_subscribe(manager.partner_id.ids)
        for index, act in enumerate((
            lambda: plan.with_user(manager).unlink(),
            lambda: (self.private_canvas | plan).with_user(manager).unlink(),
            lambda: plan.with_user(manager).write({"project_id": False}),
            lambda: plan.with_user(manager).write({"active": False}),
        )):
            with self.assertRaises(UserError, msg=index), self.env.cr.savepoint():
                act()
        self.private.unlink()
        self.env.invalidate_all()
        self.assertFalse(plan.project_id)
        self.assertFalse(self.Canvas.with_user(manager).search([("is_plan", "=", True)]))
        # Its file changes in Git, in the folder of a project that has its own plan.
        plan.write({"active": True, "project_id": self.project.id})
        self.assertEqual((plan.is_plan, self.plan().is_plan), (False, True))
        plan.unlink()

    def test_the_audience_of_the_project(self):
        follower = new_test_user(self.env, "plan-follower", groups="project.group_project_user")
        self.private.message_subscribe(follower.partner_id.ids)
        said = self.open(follower, self.private)
        self.assertEqual((said["write"], [one["id"] for one in said["boards"]]), (True, self.private_canvas.ids))
        self.assertEqual(self.tasks(user=follower, project=self.private)["count"], 1)
        for index, act in enumerate((
            lambda: self.open(self.outsider, self.private),
            lambda: self.tasks(user=self.outsider, project=self.private),
            lambda: self.as_user(self.outsider).read_cards(self.private.id, self.refs(self.hidden)),
            lambda: self.as_user(self.outsider).new_canvas(self.private.id),
            lambda: self.Canvas.with_user(self.outsider).browse(said["canvas"]).read(["name"]),
        )):
            with self.assertRaises(AccessError, msg=index):
                act()
        self.assertEqual(self.Canvas.with_user(self.outsider).open_sessions([said["canvas"]]), [{"id": said["canvas"], "denied": True}])

    def test_who_only_reads_the_project_reads_its_tasks(self):
        """As today, canvases are for the people of Project: the others get the tasks alone, and make no plan."""
        customer = new_test_user(self.env, "plan-customer", groups="base.group_portal")
        colleague = new_test_user(self.env, "plan-colleague", groups="base.group_user")
        self.project.privacy_visibility = "portal"
        self.project.message_subscribe(customer.partner_id.ids)
        self.project.collaborator_ids = [Command.create({"partner_id": customer.partner_id.id})]
        for existing in (False, True):
            for person in (customer, colleague):
                said = self.open(person)
                self.assertEqual((said["canvas"], said["write"], said["boards"]), (False, False, []))
                self.assertEqual({one["id"] for one in said["stages"]}, set(self.project.type_ids.ids))
                self.assertEqual(self.tasks(user=person)["count"], 1)
                [card] = self.as_user(person).read_cards(self.project.id, self.refs(self.task))
                self.assertEqual((card["name"], card["label"]), (self.task.name, self.task.name))
            self.assertEqual(bool(self.Canvas.search([("is_plan", "=", True)])), existing)
            self.plan()

    def test_a_contributor_works_on_the_plan_of_their_projects(self):
        if not self.env.ref(CONTRIBUTOR, raise_if_not_found=False):
            self.skipTest("The roles of the distribution are not installed")
        person = new_test_user(self.env, "plan-contributor", groups=CONTRIBUTOR)
        with self.assertRaises(AccessError):
            self.open(person)
        self.project.message_subscribe(person.partner_id.ids)
        self.env.transaction.invalidate_access_cache()
        said = self.open(person)
        plan = self.Canvas.browse(said["canvas"])
        self.assertEqual((plan.is_plan, plan.create_uid, said["write"], [one["id"] for one in said["boards"]]), (True, person, True, self.canvas.ids))
        self.assertEqual(self.tasks(user=person)["count"], 1)
        cards = self.as_user(person).read_cards(self.project.id, self.refs(self.task, self.hidden), {str(plan.id): self.task.ids})
        self.assertEqual([card.get("hidden") for card in cards], [None, True])
        self.assertEqual([one["id"] for one in self.Canvas.with_user(person).open_sessions([plan.id, self.canvas.id]) if not one.get("denied")], [plan.id, self.canvas.id])
        comment = plan.with_user(person).add_comment("Here", "card1", 0, 0)
        plan.with_user(person).move_comments(self.canvas.id, {"card1": "card2"})
        self.assertEqual([one["id"] for one in self.canvas.with_user(person).read_comments()], [comment["id"]])
        self.assertTrue(self.as_user(person).new_canvas(self.project.id)["id"])

    def test_a_page_acts_only_for_who_opened_it(self):
        plan = self.plan()
        for index, act in enumerate((
            lambda of: self.as_user(self.member, **of).open_plan(self.project.id),
            lambda of: self.as_user(self.member, **of).plan_tasks(self.project.id, [], "stage_id"),
            lambda of: self.as_user(self.member, **of).read_cards(self.project.id, []),
            lambda of: self.as_user(self.member, **of).new_canvas(self.project.id),
            lambda of: self.Canvas.with_user(self.member).with_context(**of).open_sessions(plan.ids),
            lambda of: plan.with_user(self.member).with_context(**of).read_comments(),
            lambda of: plan.with_user(self.member).with_context(**of).move_comments(self.canvas.id, {}),
        )):
            act({"usl_knowledge_person": f"{self.env.cr.dbname}/{self.member.id}"})
            with self.assertRaises(SessionExpiredException, msg=index):
                act({"usl_knowledge_person": f"{self.env.cr.dbname}/{self.outsider.id}"})

    def test_the_project_may_change_company_or_be_archived(self):
        plan = self.plan()
        self.project.active = False
        said = self.open()
        self.assertEqual((said["canvas"], [one["id"] for one in said["boards"]]), (plan.id, self.canvas.ids))
        self.assertEqual(self.tasks(active_test=False)["count"], 1)
        self.assertEqual(self.tasks()["count"], 0)
        elsewhere = self.env["res.company"].create({"name": "Demo: second studio"})
        self.project.write({"active": True, "company_id": elsewhere.id})
        self.env.flush_all()
        self.env.transaction.clear()
        with self.assertRaises(AccessError):
            self.open()
        self.member.company_ids |= elsewhere
        self.assertEqual(self.open()["canvas"], plan.id)

    # -- where it shows --------------------------------------------------------

    def test_lists_leave_it_out_and_searches_find_it(self):
        plan = self.plan()
        plan.text = "Glaze tests before the summer"
        listed = [("is_plan", "=", False)]
        action = self.env["ir.actions.actions"]._for_xml_id("usl_knowledge.action_canvases")
        self.assertEqual(action["domain"], str(listed))
        Files = self.Canvas.with_user(self.member)
        found = [one["id"] for one in Files.web_search_read(listed, {})["records"]]
        self.assertIn(self.canvas.id, found)
        self.assertNotIn(plan.id, found)
        asked = [*listed, ("search_text", "ilike", "glaze")]
        self.assertEqual(Files.web_search_read(asked, {})["records"], [{"id": plan.id}])
        self.assertEqual(Files.web_search_read(asked, {}, limit=1)["length"], 1)
        [group] = Files.web_read_group(asked, ["project_id"], ["__count"])["groups"]
        self.assertEqual(group["__count"], 1)
        # The search of Home, and the project it leads to.
        [group] = [one for one in self.env["usl.home.service"].with_user(self.member).search_records("glaze")["groups"] if one["key"] == "notes"]
        self.assertEqual([(one["id"], one["context_label"]) for one in group["records"]], [(plan.id, "Demo: studio")])
        action = self.env["usl.home.service"].with_user(self.member).get_search_result_action(plan._name, plan.id)
        self.assertEqual(action["context"]["active_id"], self.project.id)

    def test_it_is_not_one_of_the_canvases_of_the_project(self):
        plan = self.plan()
        project = self.project.with_user(self.member)
        # One canvas: it opens at once.
        self.assertEqual(project.action_usl_open_canvases()["context"], {"active_id": self.canvas.id})
        self.Canvas.create({"name": "Budget", "project_id": self.project.id})
        listed = self.Canvas.search(project.action_usl_open_canvases()["domain"])
        self.assertEqual(set(listed.mapped("name")), {"Vision", "Budget"})
        [zone] = self.as_user(self.member).scene("project.task", [], "stage_id", project_id=self.project.id)["zones"]
        self.assertEqual({board["name"] for board in zone["boards"]}, {"Vision", "Budget"})
        note = self.Canvas.create({"name": "Read me", "kind": "note", "project_id": self.project.id})
        for query in ("", "plan"):
            self.assertNotIn(plan.name, [one["name"] for one in note.with_user(self.member).suggest(query)])
        self.assertEqual(note.with_user(self.member).resolve(["Plan.canvas"])[0]["id"], plan.id)
        # The button of a task: every task of the project is on its plan.
        for canvas, count in ((plan, 0), (self.canvas, 1)):
            canvas.with_user(self.member).read_records(self.refs(self.task), True)
            self.env.invalidate_all()
            self.assertEqual(self.task.with_user(self.member).usl_canvas_count, count)
        self.assertEqual(self.task.with_user(self.member).action_usl_open_canvases()["context"], {"active_id": self.canvas.id})

    def test_it_opens_as_the_canvas_view_of_its_project(self):
        plan = self.plan().with_user(self.member)
        action, tasks = plan.action_open(), self.project.with_user(self.member).action_view_tasks()
        self.assertEqual((action["id"], action["display_name"], action["context"]), (tasks["id"], "Demo: studio", tasks["context"]))
        self.assertEqual((action["context"]["active_id"], action["context"]["default_project_id"]), (self.project.id, self.project.id))
        modes = [mode for _view, mode in action["views"]]
        self.assertEqual((modes[0], sorted(modes), action["view_mode"]), ("canvas", sorted(mode for _view, mode in tasks["views"]), ",".join(modes)))
        comment = self.env["usl.knowledge.comment"].browse(plan.add_comment("Here", False, 0, 0)["id"]).with_user(self.member)
        self.assertEqual(comment.get_formview_action(), {**action, "context": {**action["context"], "usl_comment_id": comment.id}})
        self.assertEqual(comment._get_access_action()["url"], f"/odoo/project/{self.project.id}/tasks?view_type=canvas&comment={comment.id}")

    def test_a_new_canvas_beside_the_plan(self):
        plan = self.plan()
        made = self.as_user(self.member).new_canvas(self.project.id)
        said = self.open()
        self.assertEqual(said["canvas"], plan.id)
        self.assertEqual({one["id"] for one in said["boards"]}, {self.canvas.id, made["id"]})
        self.assertFalse(self.Canvas.browse(made["id"]).is_plan)

    # -- the tasks -------------------------------------------------------------

    def test_the_tasks_in_columns(self):
        ideas, doing = self.stages
        late, first = self.env["project.task"].create([
            {"name": "Late", "project_id": self.project.id, "stage_id": ideas.id},
            {"name": "First", "project_id": self.project.id, "stage_id": ideas.id, "priority": "1"},
        ])
        self.hidden.stage_id = ideas
        said = self.tasks()
        self.assertEqual((said.keys(), said["count"], said["movable"], said["since"]), ({"columns", "movable", "count", "since"}, 3, True, False))
        own = [column for column in said["columns"] if column["value"] in self.stages.ids]
        rank = self.env["project.task"].search([("project_id", "=", self.project.id)])
        self.assertEqual((rank[0], own), (first, [
            {"key": str(ideas.id), "value": ideas.id, "title": "Ideas", "count": 3, "ids": rank.ids},
            {"key": str(doing.id), "value": doing.id, "title": "Doing", "count": 0, "ids": []},
        ]))
        # What the search bar asks, whatever else it holds: only the tasks of this project.
        asked = self.tasks(domain=["|", ("name", "=", "Late"), ("project_id", "=", self.private.id)])
        self.assertEqual((asked["count"], [column["ids"] for column in asked["columns"] if column["ids"]]), (1, [late.ids]))
        self.assertIn("Doing", [column["title"] for column in asked["columns"]])
        by_name = self.tasks(order="name desc")["columns"]
        self.assertEqual([column["ids"] for column in by_name if column["ids"]], [(self.task | late | first).ids])

    def test_a_task_in_two_columns_counts_once(self):
        self.task.user_ids = self.member | self.outsider
        said = self.tasks("user_ids")
        self.assertEqual((said["count"], [(column["value"], column["ids"]) for column in said["columns"]]), (1, [(user.id, self.task.ids) for user in sorted(self.member | self.outsider, key=lambda user: user.id)]))

    def test_the_milestones_without_a_task_are_there(self):
        launch, later = self.milestones(self.project, "Launch", "Later")
        self.task.milestone_id = launch
        columns = self.tasks("milestone_id")["columns"]
        self.assertEqual({column["value"]: column["ids"] for column in columns}, {launch.id: self.task.ids, later.id: []})

    def test_my_own_stages_say_when_they_changed(self):
        self.task.user_ids = self.member
        said = self.tasks("personal_stage_type_id")
        own = self.env["project.task.type"].with_user(self.member).search([("user_id", "=", self.member.id)])
        self.assertEqual({column["value"] for column in said["columns"]}, set(own.ids))
        self.assertEqual(said["since"].keys(), {self.task.id})

    def test_the_cards_of_all_canvases_at_once(self):
        plan, other = self.plan(), self.task.copy()
        shown = {str(plan.id): self.task.ids, str(self.canvas.id): [other.id, self.hidden.id], str(self.private_canvas.id): self.task.ids}
        cards = self.as_user(self.member).read_cards(self.project.id, self.refs(self.task, self.hidden, other), shown)
        self.assertEqual(cards, self.canvas.with_user(self.member).read_records(self.refs(self.task, self.hidden, other)))
        self.assertEqual(cards[1], {"model": "project.task", "id": self.hidden.id, "hidden": True})
        # Each canvas keeps its own list, of what this person can open.
        self.assertEqual([one.record_ids.mapped("res_id") for one in (plan, self.canvas, self.private_canvas)], [self.task.ids, other.ids, []])
        self.env.cr.execute("UPDATE usl_knowledge_record SET create_date = create_date - interval '3 minutes'")
        self.env.invalidate_all()
        self.as_user(self.member).read_cards(self.project.id, self.refs(self.task), {str(self.canvas.id): self.task.ids})
        self.assertEqual([one.record_ids.mapped("res_id") for one in (plan, self.canvas)], [self.task.ids, self.task.ids])
        self.as_user(self.member).read_cards(self.project.id, self.refs(self.task))
        self.assertEqual(self.canvas.record_ids.mapped("res_id"), self.task.ids)

    def test_reading_a_plan_takes_the_same_queries_for_more_tasks(self):
        boards = self.Canvas.create([{"name": f"Board {number}", "project_id": self.project.id} for number in range(5)]) | self.canvas
        plan, person = self.plan(), self.member
        self.milestones(self.project, "Launch")

        def fill(number):
            self.env["project.task"].create([
                {"name": f"Task {at}", "project_id": self.project.id, "stage_id": self.stages[at % 2].id, "user_ids": person.ids, "description": "<p>Clay</p>"} for at in range(number)
            ])

        def read():
            tasks = self.env["project.task"].search([("project_id", "=", self.project.id)])
            refs, shown = self.refs(*tasks), {str(canvas.id): tasks.ids[:5] for canvas in boards | plan}
            calls = {
                "open_plan": lambda: self.open(person),
                "plan_tasks": self.tasks,
                "plan_tasks, by personal stage": lambda: self.tasks("personal_stage_type_id"),
                "read_cards": lambda: self.as_user(person).read_cards(self.project.id, refs, shown),
                "open_sessions": lambda: self.Canvas.with_user(person).open_sessions((plan | boards).ids),
            }
            # The first time adds what each canvas shows, and fills what Odoo keeps in memory.
            return {"tasks": len(tasks), **{name: min(self.count_queries(call) for _again in range(3)) for name, call in calls.items()}}

        fill(9)
        few = read()
        fill(70)
        many = read()
        self.assertEqual((few.pop("tasks"), many.pop("tasks")), (10, 80))
        self.assertFalse({name: (few[name], count) for name, count in many.items() if count > few[name]})

    # -- its canvases ----------------------------------------------------------

    def test_one_call_for_the_passes_of_all_canvases(self):
        plan = self.plan()
        deleted = self.Canvas.create({"name": "Gone", "project_id": self.project.id})
        deleted.unlink()
        ids = [self.canvas.id, self.private_canvas.id, plan.id, deleted.id]
        said = self.Canvas.with_user(self.member).open_sessions(ids)
        self.assertEqual([one["id"] for one in said], ids)
        self.assertEqual([one.get("denied", False) for one in said], [False, True, False, True])
        self.assertEqual(said[1], {"id": self.private_canvas.id, "denied": True})
        alone = self.canvas.with_user(self.member).open_session()
        self.assertEqual(said[0].keys(), {"id", *alone.keys()})
        self.assertEqual({**said[0], "token": ""}, {"id": self.canvas.id, **alone, "token": ""})
        for one, canvas in ((said[0], self.canvas), (said[2], plan)):
            claims = live_service.read_pass(self.env, one["token"])
            self.assertEqual((claims["id"], claims["path"], claims["login"], claims["write"]), (canvas.id, canvas.path, "canvas-member", True))
            self.assertTrue(self.Canvas._still_allows(claims))

    def test_the_comments_of_several_canvases(self):
        plan = self.plan()
        here, there = (canvas.with_user(self.member).add_comment("Look", "card1", 1, 2) for canvas in (plan, self.canvas))
        self.assertEqual((here["canvas"], there["canvas"]), (plan.id, self.canvas.id))
        read = (plan | self.canvas).with_user(self.member).read_comments()
        self.assertEqual([(one["id"], one["canvas"]) for one in read], [(here["id"], plan.id), (there["id"], self.canvas.id)])
        # A canvas that is out of reach now hides nothing else. Alone, it says so.
        self.assertEqual((plan | self.private_canvas).with_user(self.member).read_comments(), read[:1])
        for hidden in (self.private_canvas, self.private_canvas | self.plan(self.private)):
            with self.assertRaises(AccessError):
                hidden.with_user(self.member).read_comments()

    def test_the_comments_of_a_card_follow_it(self):
        plan = self.plan().with_user(self.member)
        moved, stays = (plan.add_comment("Look", card, 3, 4) for card in ("a", "b"))
        self.announced(lambda: plan.env["usl.knowledge.comment"].browse(moved["id"]).message_post(body="Here", message_type="comment"))
        events = self.announced(lambda: plan.move_comments(self.canvas.id, {"a": "c", "other": "d"}))
        self.assertEqual([(event["id"], sorted(event["paths"])) for event in events], [(moved["id"], sorted([plan.path, self.canvas.path]))])
        [seen] = self.canvas.with_user(self.member).read_comments()
        self.assertEqual({key: seen[key] for key in ("id", "canvas", "card", "x", "y", "text")}, {"id": moved["id"], "canvas": self.canvas.id, "card": "c", "x": 3, "y": 4, "text": "Here"})
        self.assertEqual([one["id"] for one in plan.read_comments()], [stays["id"]])
        # Asked again after its answer was lost.
        plan.move_comments(self.canvas.id, {"a": "c"})
        with self.assertRaises(AccessError):
            plan.move_comments(self.private_canvas.id, {"b": "b"})
        self.private.message_subscribe(self.member.partner_id.ids)
        self.env.transaction.invalidate_access_cache()
        with self.assertRaises(UserError):
            plan.move_comments(self.private_canvas.id, {"b": "b"})
        self.assertEqual([one["id"] for one in plan.read_comments()], [stays["id"]])

    # -- what the open pages hear ----------------------------------------------

    def about(self, record, plan, **more):
        return {"model": record._name, "id": record.id, "field": None, "value": None, "at": 0, "paths": plan.mapped("path"), "still": plan.mapped("path"), **more}

    def test_nothing_is_said_without_a_plan(self):
        self.assertFalse(self.announced(lambda: self.task.copy().unlink()))
        self.assertFalse(self.announced(lambda: self.canvas.write({"name": "Wishes"})))

    def test_the_plan_hears_of_the_tasks_of_its_project(self):
        plan = self.plan()
        made = []
        [event] = self.announced(lambda: made.append(self.env["project.task"].create({"name": "New", "project_id": self.project.id})))
        task = made[0]
        self.assertEqual(event, self.about(task, plan))
        parent = self.task
        for vals in ({"name": "Other"}, {"active": False}, {"active": True}, {"parent_id": parent.id}, {"parent_id": False}, {"priority": "1"}, {"stage_id": self.stages[1].id}, {"tag_ids": [Command.create({"name": "Kiln"})]}, {"partner_id": self.member.partner_id.id}):
            self.assertEqual(self.announced(lambda vals=vals: task.write(vals)), [self.about(task, plan)], vals)
        self.assertFalse(self.announced(lambda: task.write({"sequence": 99})))
        # A sub-task goes with its parent.
        child = task.create({"name": "Part", "project_id": self.project.id, "parent_id": task.id})
        self.assertEqual({event["id"] for event in self.announced(task.unlink)}, {task.id, child.id})

    def test_the_plan_hears_of_my_own_stage_of_a_task(self):
        self.task.user_ids = self.member
        plan, task = self.plan(), self.task.with_user(self.member)
        other = self.env["project.task.type"].search([("user_id", "=", self.member.id), ("id", "!=", task.personal_stage_type_id.id)], limit=1)
        self.assertEqual(self.announced(lambda: task.write({"personal_stage_type_id": other.id})), [self.about(self.task, plan)])
        self.assertEqual(task.personal_stage_type_id, other)

    def test_both_plans_hear_of_a_task_that_moves(self):
        here, there = self.plan(), self.plan(self.private)
        [event] = self.announced(lambda: self.task.write({"project_id": self.private.id}))
        self.assertEqual({**event, "paths": sorted(event["paths"]), "still": sorted(event["still"])}, self.about(self.task, (here | there).sorted("path")))
        self.assertEqual(self.announced(lambda: self.task.write({"project_id": False, "user_ids": self.member.ids})), [self.about(self.task, there)])

    def test_in_the_same_request_as_the_canvases_with_a_card(self):
        plan = self.plan()
        self.canvas.with_user(self.member).read_records(self.refs(self.task), True)
        [event] = self.announced(lambda: self.task.write({"stage_id": self.stages[1].id, "name": "Plan the month"}))
        stage = {"field": "stage_id", "value": self.stages[1].id, "at": 5.0}
        self.assertEqual(event, self.about(self.task, plan, **stage, paths=[self.canvas.path, plan.path]))
        # A card that somebody put in a zone of the plan goes to its new stage, as on any canvas.
        plan.with_user(self.member).read_records(self.refs(self.task), True)
        [event] = self.announced(lambda: self.task.write({"stage_id": self.stages[0].id}))
        self.assertEqual((sorted(event["paths"]), event["still"]), (sorted([self.canvas.path, plan.path]), []))
        # Unless it was just dropped there.
        [event] = self.announced(lambda: plan.with_user(self.member).set_field("project.task", self.task.id, "stage_id", self.stages[1].id))
        self.assertEqual(event["still"], [plan.path])

    def test_one_notice_for_many_tasks(self):
        plan = self.plan()

        def make(number):
            return self.env["project.task"].create([{"name": f"Task {at}", "project_id": self.project.id} for at in range(number)])

        self.assertEqual(len(self.announced(lambda: make(live_service.MOST_TASKS))), live_service.MOST_TASKS)
        whole = [self.about(self.project, plan)]
        self.assertEqual(self.announced(lambda: make(live_service.MOST_TASKS + 1)), whole)
        tasks = self.project.task_ids
        self.assertEqual(self.announced(lambda: tasks.write({"stage_id": self.stages[1].id})), whole)
        # One after the other in the same request too.
        self.assertEqual(self.announced(lambda: [task.write({"priority": "1"}) for task in tasks]), whole)
        # Those with a card on a canvas still go to their zone.
        self.canvas.with_user(self.member).read_records(self.refs(tasks[0]), True)
        events = self.announced(lambda: tasks.write({"stage_id": self.stages[0].id}))
        self.assertEqual([(event["model"], event["field"], event["paths"]) for event in events], [("project.task", "stage_id", [self.canvas.path]), ("project.project", None, [plan.path])])

    def test_a_change_of_a_task_takes_one_more_query_at_most(self):
        tasks = self.env["project.task"].create([{"name": f"Task {at}", "project_id": self.project.id} for at in range(20)])

        def cost(number):
            self.env.flush_all()
            self.env.invalidate_all()
            self.env["usl.knowledge.canvas"]._plans()
            before = self.env.cr.sql_log_count
            tasks.write({"date_deadline": f"2030-01-{number:02} 12:00:00"})
            self.env.flush_all()
            return self.env.cr.sql_log_count - before

        def usual(number):
            # The first one also fills what Odoo keeps in memory.
            cost(number)
            return cost(number + 1)

        without = usual(1)
        self.plan(self.private)
        self.assertLessEqual(usual(3) - without, 1)
        self.plan()
        self.assertLessEqual(usual(5) - without, 1)

    def test_the_plan_hears_of_its_canvases(self):
        self.assertFalse(self.announced(self.plan), "the plan itself is told to nobody")
        plan = self.plan()
        told, made = [self.about(self.project, plan)], []
        self.assertEqual(self.announced(lambda: made.append(self.as_user(self.member).new_canvas(self.project.id)["id"])), told)
        board = self.Canvas.browse(made)
        for index, act in enumerate((
            lambda: board.with_user(self.member).write({"name": "Wishes"}),
            lambda: board.write({"project_id": self.private.id}),
            lambda: board.write({"project_id": self.project.id}),
            board.unlink,
        )):
            self.assertEqual(self.announced(act), told, index)
        self.assertFalse(self.announced(lambda: plan.write({"name": "Our plan"})))
        self.assertFalse(self.announced(lambda: self.canvas.write({"text": "Words", "sequence": 3})))
        self.assertFalse(self.announced(lambda: self.Canvas.create({"name": "Read me", "kind": "note", "project_id": self.project.id})))
        there = self.plan(self.private)
        events = self.announced(lambda: self.canvas.write({"project_id": self.private.id}))
        self.assertCountEqual(events, [self.about(self.project, plan), self.about(self.private, there)])
