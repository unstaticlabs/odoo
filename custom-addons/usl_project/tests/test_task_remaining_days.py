from odoo.tests import TransactionCase, tagged


@tagged("usl_project", "post_install", "-at_install")
class TestTaskRemainingDays(TransactionCase):
    """Only the project task card reads deadlines up to 45 days in days."""

    def _deadline_widgets(self, xmlid):
        arch = self.env.ref(xmlid)._get_combined_arch()
        return [node.get("widget") for node in arch.xpath("//field[@name='date_deadline']")]

    def test_task_cards_use_the_45_day_deadline(self):
        # My Tasks and All Tasks are primary copies of the project card.
        for xmlid in (
            "project.view_task_kanban",
            "project.view_task_kanban_inherit_my_task",
            "project.view_task_kanban_inherit_all_task",
        ):
            with self.subTest(view=xmlid):
                self.assertEqual(self._deadline_widgets(xmlid), ["usl_task_remaining_days"])

    def test_only_the_task_card_view_sets_the_45_day_deadline(self):
        views = self.env["ir.ui.view"].with_context(active_test=False).search(
            [("arch_db", "like", "usl_task_remaining_days")]
        )
        self.assertEqual(views, self.env.ref("usl_project.project_task_kanban_remaining_days"))

    def test_other_task_views_keep_the_native_deadline(self):
        xmlids = [
            "project.view_task_tree2",
            "project.project_sharing_project_task_view_kanban",
        ]
        # To-do is not a dependency of usl_project; check it when installed.
        if self.env.ref("project_todo.project_task_view_todo_kanban", raise_if_not_found=False):
            xmlids += [
                "project_todo.project_task_view_todo_kanban",
                "project_todo.project_task_view_todo_tree",
            ]
        for xmlid in xmlids:
            with self.subTest(view=xmlid):
                widgets = self._deadline_widgets(xmlid)
                self.assertIn("remaining_days", widgets)
                self.assertNotIn("usl_task_remaining_days", widgets)
