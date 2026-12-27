from datetime import datetime
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .test_canvas import CanvasCase


@tagged("post_install", "-at_install")
class TestComment(CanvasCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other = new_test_user(cls.env, "canvas-other", groups="project.group_project_user", email="other@example.com")

    def comment(self, user, **values):
        made = self.canvas.with_user(user).add_comment(*{"name": "Cover photo", "card": "card1", "x": 12, "y": 8, **values}.values())
        return self.env["usl.knowledge.comment"].browse(made["id"]).with_user(user)

    def shown(self, user):
        return self.canvas.with_user(user).read_comments()

    def test_others_see_a_comment_once_it_says_something(self):
        comment = self.comment(self.member)
        self.assertEqual([one["count"] for one in self.shown(self.member)], [0])
        self.assertFalse(self.shown(self.other))
        [event] = self.announced(lambda: comment.message_post(body="The one of the harbour?", message_type="comment", subtype_xmlid="mail.mt_comment"))
        self.assertEqual((event["model"], event["field"], event["paths"]), ("usl.knowledge.comment", None, [self.canvas.path]))
        comment.with_user(self.other).message_post(body="Yes, it is lighter.", message_type="comment", subtype_xmlid="mail.mt_comment")
        [seen] = self.shown(self.member)
        self.assertEqual(seen, {
            "id": comment.id, "canvas": self.canvas.id, "name": "Cover photo", "card": "card1", "x": 12, "y": 8, "done": False,
            "count": 2, "author": self.other.name, "text": "Yes, it is lighter.",
        })
        # Who wrote before is told of the answer.
        self.assertIn(self.member.partner_id, comment.sudo().message_ids[0].notified_partner_ids)

    def test_who_lost_the_canvas_is_no_longer_told(self):
        def told(comment, **values):
            message = comment.with_user(self.other).message_post(body="News", message_type="comment", subtype_xmlid="mail.mt_comment", **values)
            return message.sudo().notified_partner_ids

        comment = self.comment(self.member)
        comment.message_post(body="First", message_type="comment", subtype_xmlid="mail.mt_comment")
        self.assertIn(self.member.partner_id, told(comment))
        project = self.canvas.project_id.sudo()
        project.privacy_visibility = "followers"
        project.message_subscribe(self.other.partner_id.ids)
        project.message_unsubscribe(self.member.partner_id.ids)
        # As in the next request.
        self.env.transaction.invalidate_access_cache()
        self.assertFalse(comment.with_user(self.member).has_access("read"))
        self.assertNotIn(self.member.partner_id, told(comment))
        # Named in the message, as on any record of Odoo.
        self.assertIn(self.member.partner_id, told(comment, partner_ids=self.member.partner_id.ids))

    def test_many_comments_are_read_as_fast_as_a_few(self):
        def read(more):
            for number in range(more):
                self.comment(self.member).with_user((self.member, self.other)[number % 2]).message_post(body="News", message_type="comment")
            self.env.flush_all()
            self.env.invalidate_all()
            before = self.env.cr.sql_log_count
            self.assertTrue(all(one["author"] and one["text"] == "News" for one in self.shown(self.member)))
            return self.env.cr.sql_log_count - before

        read(4)
        self.assertEqual(read(0), read(10))

    def test_a_comment_is_for_the_audience_of_its_canvas(self):
        hidden = self.env["usl.knowledge.comment"].create({"name": "Hidden", "canvas_id": self.private_canvas.id})
        for index, act in enumerate((
            lambda: self.private_canvas.with_user(self.member).read_comments(),
            lambda: self.private_canvas.with_user(self.member).add_comment("Mine", False, 0, 0),
            lambda: hidden.with_user(self.member).read(["name"]),
            lambda: hidden.with_user(self.member).message_post(body="Hello"),
            lambda: hidden.with_user(self.member).write({"done": True}),
        )):
            with self.assertRaises(AccessError, msg=index):
                act()

    def test_only_an_empty_comment_of_mine_can_be_discarded(self):
        mine, said, theirs = self.comment(self.member), self.comment(self.member), self.comment(self.other)
        said.message_post(body="Keep me", message_type="comment")
        (mine | said | theirs).with_user(self.member).discard()
        self.assertEqual((mine | said | theirs).exists(), said | theirs)

    def test_a_notification_leads_to_the_canvas(self):
        comment = self.comment(self.member)
        action = comment.get_formview_action()
        self.assertEqual((action["tag"], action["context"]["active_id"], action["context"]["usl_comment_id"]), ("usl_knowledge.canvas", self.canvas.id, comment.id))
        self.assertEqual(comment._get_access_action()["url"], f"/odoo/{self.canvas.id}/canvas?comment={comment.id}")

    def test_a_resolved_comment_tells_the_open_pages(self):
        comment = self.comment(self.member)
        self.assertEqual(len(self.announced(lambda: comment.write({"done": True}))), 1)
        self.assertTrue(self.shown(self.member)[0]["done"])


@tagged("post_install", "-at_install")
class TestTasksFromTheirCards(CanvasCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other = new_test_user(cls.env, "canvas-other", groups="project.group_project_user")

    def choose(self, task, field, value, known, user=None, person=None, **more):
        [answer] = self.choose_all([{"id": task.id, "field": field, "value": value, "known": known, "user": person and person.id, **more}], user)
        return answer

    def choose_all(self, choices, user=None):
        # By default, nobody changed the task since.
        return self.env["usl.knowledge.canvas"].with_user(user or self.member).change_tasks([{"since": "2029-01-01 00:00:00", **choice} for choice in choices])

    def write_as(self, user, task, values, date):
        """Somebody changes the task at another moment."""
        self.env.cr.precommit.run()
        task.with_user(user).write(values)
        self.env.cr.precommit.run()
        self.env.flush_all()
        self.env.cr.execute("UPDATE project_task SET write_date = %s WHERE id = %s", [date, task.id])
        self.env.cr.execute(
            """UPDATE mail_tracking_value SET create_date = %s WHERE create_date < '2029-01-01'
               AND mail_message_id IN (SELECT id FROM mail_message WHERE model = 'project.task' AND res_id = %s)""",
            [date, task.id],
        )
        self.env.invalidate_all()

    def test_several_choices_at_once(self):
        second = self.task.copy({"name": "Another"})
        tasks = self.task | second
        tasks.user_ids = False
        choices = [
            {"id": task.id, "field": field, "value": value, "known": [known], "user": user}
            for task in tasks
            for field, value, known, user in (("priority", "2", "0", None), ("date_deadline", "2030-01-15", False, None), ("user_ids", True, False, self.member.id))
        ]
        answers = self.choose_all(choices)
        self.assertEqual([answer["result"] for answer in answers], ["done"] * 6)
        self.assertEqual({(card["priority"], card["deadline"], card["users"][0]["id"]) for card in (answer["card"] for answer in answers)}, {(2, "2030-01-15", self.member.id)})
        self.assertEqual(set(tasks.mapped("date_deadline")), {datetime(2030, 1, 15, 12)})
        self.assertEqual(answers[0]["card"]["since"], str(self.task.write_date))
        # The name in the file of a canvas is not said here: it depends on the canvas.
        self.assertNotIn("label", answers[0]["card"])
        self.assertEqual(self.choose(second, "date_deadline", False, ["2030-01-15"])["card"]["deadline"], False)
        self.assertEqual(self.choose(second, "user_ids", False, [True], person=self.member)["card"]["users"], [])
        self.assertFalse(second.date_deadline or second.user_ids)

    def test_what_somebody_else_chose_since_stays(self):
        self.write_as(self.other, self.task, {"priority": "3"}, "2030-01-01 10:00:00")
        self.assertEqual(self.choose(self.task, "priority", "1", ["0"])["result"], "changed")
        self.assertEqual(self.choose(self.task, "priority", "3", ["0"])["result"], "done")
        # Back to what this person saw: only the history says so.
        self.write_as(self.other, self.task, {"priority": "0"}, "2030-01-01 11:00:00")
        self.assertEqual(self.choose(self.task, "priority", "1", ["0"], since="2030-01-01 09:00:00")["result"], "changed")
        self.assertEqual(self.task.priority, "0")
        self.assertEqual(self.choose(self.task, "priority", "1", ["0"], since="2030-01-01 11:00:00")["result"], "done")
        # Odoo got that one and its answer was lost: the next choice of the same person goes over it.
        self.write_as(self.member, self.task, {"priority": "1"}, "2030-01-01 12:00:00")
        self.assertEqual(self.choose(self.task, "priority", "2", ["0", "1"], since="2030-01-01 11:00:00")["result"], "done")
        self.assertEqual(self.task.priority, "2")

    def test_what_the_same_person_chose_last_elsewhere_stays(self):
        # Odoo got the choice and the page closed before the answer. They then took it back from another device.
        self.write_as(self.member, self.task, {"priority": "1"}, "2030-01-01 10:00:00")
        self.write_as(self.member, self.task, {"priority": "0"}, "2030-01-01 11:00:00")
        self.assertEqual(self.choose(self.task, "priority", "1", ["0"], since="2030-01-01 09:00:00", times=1)["result"], "changed")
        self.assertEqual(self.task.priority, "0")
        # Both came from this page, whose answers were lost: the third choice goes over them.
        self.assertEqual(self.choose(self.task, "priority", "1", ["0", "1"], since="2030-01-01 09:00:00", times=3)["result"], "done")

    def test_only_a_change_of_the_same_field_stands_in_the_way(self):
        self.write_as(self.other, self.task, {"tag_ids": [(0, 0, {"name": "Later"})], "name": "Renamed", "user_ids": [(4, self.other.id)]}, "2030-01-01 10:00:00")
        self.write_as(self.other, self.task, {"date_deadline": "2030-02-02 12:00:00"}, "2030-01-01 11:00:00.5")
        self.write_as(self.other, self.task, {"date_deadline": False, "user_ids": [(3, self.other.id)]}, "2030-01-01 12:00:00.5")
        answers = self.choose_all([
            {"id": self.task.id, "since": "2030-01-01 09:00:00", **choice}
            for choice in (
                {"field": "priority", "value": "1", "known": ["0"]},
                {"field": "date_deadline", "value": "2030-01-15", "known": [False]},
                {"field": "date_deadline", "value": "2030-01-15", "known": [False], "since": "2030-01-01 12:00:00.200000"},
                {"field": "date_deadline", "value": "2030-01-15", "known": [False], "since": "2030-01-01 12:00:00.500000"},
                {"field": "user_ids", "user": self.member.id, "value": True, "known": [False]},
                {"field": "user_ids", "user": self.other.id, "value": True, "known": [False]},
            )
        ])
        self.assertEqual([answer["result"] for answer in answers], ["done", "changed", "changed", "done", "done", "changed"])

    def test_with_the_rights_of_whoever_does_it(self):
        answer = self.choose(self.hidden, "priority", "1", ["0"])
        self.assertEqual((answer["result"], answer["card"]["hidden"]), ("missing", True))
        self.assertEqual(self.hidden.priority, "0")
        gone = self.task.copy()
        gone.unlink()
        self.assertEqual(self.choose(gone, "priority", "1", ["0"])["result"], "missing")
        self.assertEqual(self.choose(self.task, "project_id", self.private.id, [self.project.id])["result"], "refused")
        self.assertEqual(self.choose(self.task, "priority", "9", ["0"])["result"], "refused")
        nobody = new_test_user(self.env, "canvas-nobody", groups="base.group_user")
        self.assertEqual(self.choose(self.task, "priority", "1", ["0"], user=nobody)["result"], "refused")
        self.assertEqual((self.task.project_id, self.task.priority), (self.project, "0"))

    def test_one_refusal_leaves_the_others(self):
        second = self.task.copy({"name": "Another"})
        reader = self.env["project.task"].with_user(self.member)
        with patch.object(type(reader), "write", autospec=True, side_effect=type(reader).write) as write:
            original = write.side_effect

            def refuse(task, values):
                if task == self.task:
                    raise UserError("Not this one")
                return original(task, values)

            write.side_effect = refuse
            answers = self.choose_all([{"id": task.id, "field": "priority", "value": "1", "known": ["0"]} for task in self.task | second])
        self.assertEqual([(answer["result"], answer.get("message")) for answer in answers], [("refused", "Not this one"), ("done", None)])
        self.assertEqual((self.task.priority, second.priority), ("0", "1"))

    def test_a_task_of_a_company_that_is_not_ticked(self):
        elsewhere = self.env["res.company"].create({"name": "Second studio"})
        self.member.company_ids |= elsewhere
        self.project.company_id = elsewhere
        self.env.flush_all()
        self.env.invalidate_all()
        canvas = self.env["usl.knowledge.canvas"].with_user(self.member).with_context(allowed_company_ids=self.member.company_id.ids)
        [answer] = canvas.change_tasks([{"id": self.task.id, "field": "priority", "value": "1", "known": ["0"], "since": "2029-01-01 00:00:00"}])
        self.assertEqual((answer["result"], answer["card"]["priority"]), ("done", 1))

    def test_a_task_only_its_assignee_sees_can_be_given_away(self):
        self.hidden.write({"project_id": False, "user_ids": [(6, 0, self.member.ids)]})
        self.hidden.message_unsubscribe(self.member.partner_id.ids)
        answers = self.choose_all([
            {"id": self.hidden.id, "field": "user_ids", "user": self.member.id, "value": False, "known": [True]},
            {"id": self.hidden.id, "field": "user_ids", "user": self.other.id, "value": True, "known": [False]},
            {"id": self.hidden.id, "field": "priority", "value": "1", "known": ["0"]},
        ])
        self.assertEqual([(answer["result"], answer["card"].get("hidden")) for answer in answers], [("done", True)] * 3)
        self.assertEqual((self.hidden.user_ids, self.hidden.priority), (self.other, "1"))

    def test_people_to_assign_are_colleagues(self):
        customer = new_test_user(self.env, "canvas-customer", groups="base.group_portal")
        people = [person["id"] for person in self.canvas.with_user(self.member).search_people("canvas-")]
        self.assertIn(self.member.id, people)
        self.assertNotIn(customer.id, people)
