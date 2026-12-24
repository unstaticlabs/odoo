"""The actions of a file are visible to a person who uses the keyboard."""

from odoo.tests import HttpCase, tagged

# Unit tests of the browser load no style sheet, so this one uses the real page.
CODE = """
(async () => {
    const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const find = async (selector) => {
        for (let i = 0; i < 200; i++) {
            const element = document.querySelector(selector);
            if (element) {
                return element;
            }
            await delay(100);
        }
        throw new Error("Not found: " + selector);
    };
    const button = await find(".o-mail-Attachment-unlink");
    const overlay = button.closest(".o-mail-Attachment-hover");
    // The test browser has no pointer that hovers. Odoo then shows the actions
    // all the time, as on a phone. Behave like a computer with a mouse.
    overlay.classList.remove("o-opacity-hoverable");
    const expectOpacity = async (expected, when) => {
        await delay(500);
        const actual = getComputedStyle(overlay).opacity;
        if (actual !== expected) {
            throw new Error(when + ": opacity " + actual);
        }
    };
    await expectOpacity("0", "before the focus");
    button.focus();
    await expectOpacity("1", "with the focus");
    button.blur();
    await expectOpacity("0", "after the focus");
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""


@tagged("post_install", "-at_install", "usl_documents")
class TestAttachmentKeyboard(HttpCase):
    def test_the_actions_of_a_file_show_with_the_focus(self):
        project = self.env["project.project"].create({"name": "Keyboard"})
        task = self.env["project.task"].create(
            {"name": "Keyboard", "project_id": project.id},
        )
        attachment = self.env["ir.attachment"].create(
            {
                "name": "synthetic.txt",
                "raw": b"synthetic",
                "res_model": "project.task",
                "res_id": task.id,
            },
        )
        task.message_post(body="Synthetic", attachment_ids=attachment.ids)
        self.browser_js(
            f"/odoo/project.task/{task.id}", CODE,
            "odoo.isReady === true", login="admin", timeout=90,
        )
