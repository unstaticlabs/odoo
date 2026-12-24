from lxml import etree

from odoo.tests import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install", "usl_project")
class TestNsfwPreviews(TransactionCase):
    def test_a_task_follows_its_project(self):
        project = self.env["project.project"].create({"name": "Synthetic project", "usl_nsfw": True})
        task = self.env["project.task"].create({"name": "Synthetic task", "project_id": project.id})
        user = new_test_user(self.env, "nsfw.reader", groups="project.group_project_user")
        self.assertTrue(task.with_user(user).usl_project_nsfw)
        project.usl_nsfw = False
        self.assertFalse(task.with_user(user).usl_project_nsfw)

    def test_the_task_board_blurs_previews_and_keeps_the_cover_dialog(self):
        arch = self.env["project.task"].get_view(self.env.ref("project.view_task_kanban").id, "kanban")["arch"]
        board = etree.fromstring(arch)
        self.assertEqual(board.get("js_class"), "usl_task_swimlanes")
        previews = board.xpath("//field[@name='displayed_image_id']")
        self.assertEqual([preview.get("widget") for preview in previews], ["attachment_image"])
