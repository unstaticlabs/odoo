"""Who reads the title of a document through the rows that a person keeps."""

from odoo import Command
from odoo.tests import tagged

from .test_single_copy import SingleCopyCommon

TITLE = "Synthetic quarterly note"


@tagged("post_install", "-at_install", "usl_documents")
class TestDocumentTitle(SingleCopyCommon):
    def setUp(self):
        super().setUp()
        self.document = self._document(name=TITLE)
        self.own = self.document.with_user(self.user)

    def _restrict(self):
        self.document.sudo().with_context(usl_documents_policy_write=True).write(
            {"confidentiality": "hr"},
        )
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertFalse(self.own.has_access("read"))

    def _read(self, records, *names):
        self.env.invalidate_all()
        return str(records.with_user(self.user).read(names))

    def test_a_star_names_the_document_only_to_its_reader(self):
        self.own.action_set_starred(True)
        self.own.action_mark_opened()
        states = self.env["usl.document.user.state"].with_user(self.user).search([])
        self.assertIn(TITLE, self._read(states, "document_id"))

        self._restrict()
        states = self.env["usl.document.user.state"].with_user(self.user).search([])
        self.assertTrue(states.starred)
        self.assertNotIn(TITLE, self._read(states, "document_id"))
        self.assertNotIn(
            TITLE,
            str(states.web_read({"document_id": {"fields": {"display_name": {}}}})),
        )
        self.assertNotIn(
            TITLE,
            str(states.formatted_read_group([], ["document_id"], ["__count"])),
        )
        self.assertFalse(
            self.env["usl.document.user.state"]
            .with_user(self.user)
            .search([("document_id", "ilike", TITLE)]),
        )

        self.user.group_ids += self.env.ref("usl_documents.group_documents_hr")
        self.env.flush_all()
        self.assertIn(TITLE, self._read(states, "document_id"))

    def test_a_star_and_a_recent_document_still_work(self):
        self.own.action_set_starred(True)
        self.own.action_mark_opened()
        self.env.invalidate_all()
        Document = self.env["usl.document"].with_user(self.user)
        self.assertEqual(Document.search([("is_starred", "=", True)]), self.own)
        self.assertEqual(Document.search([("recently_opened", "=", True)]), self.own)
        self.own.action_set_starred(False)
        self.env.invalidate_all()
        self.assertFalse(self.own.is_starred)

    def test_a_message_names_the_document_only_to_its_reader(self):
        message = self.own.message_post(body="Synthetic note")
        self.assertIn(TITLE, self._read(message, "record_name"))
        self._restrict()
        self.assertNotIn(TITLE, self._read(message, "record_name"))
        self.env.invalidate_all()
        self.assertEqual(message.with_user(self.env.ref("base.user_root")).record_name, TITLE)

    def test_an_activity_names_the_document_only_to_its_reader(self):
        activity = self.document.sudo().activity_schedule(
            "mail.mail_activity_data_todo", user_id=self.user.id,
        )
        self.assertIn(TITLE, self._read(activity, "res_name"))
        self._restrict()
        self.assertNotIn(TITLE, self._read(activity, "res_name"))
        later = self.document.sudo().activity_schedule(
            "mail.mail_activity_data_todo", user_id=self.user.id,
        )
        self.assertNotIn(TITLE, self._read(later, "res_name"))

    def test_another_company_of_the_reader_does_not_hide_the_title(self):
        self.own.action_set_starred(True)
        other = self.env["res.company"].create({"name": "Synthetic second company"})
        self.user.company_ids = [Command.link(other.id)]
        states = self.env["usl.document.user.state"].with_user(self.user).search([])
        self.assertIn(
            TITLE,
            self._read(states.with_context(allowed_company_ids=other.ids), "document_id"),
        )
