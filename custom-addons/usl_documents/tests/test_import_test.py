"""The "Test" button of an import sends no change to Paperless."""

import io
import json
import re
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tools import BinaryBytes

from odoo.addons.usl_documents.models.paperless_client import IMPORT_TEST

from .test_single_copy import SingleCopyCommon


class FakePaperless:
    """Answer the requests that would leave Odoo, and keep each change."""

    def __init__(self):
        self.writes = []
        self.next_id = 9000
        self.stored = {}

    def __call__(self, request, timeout=None):
        path = request.full_url.removeprefix("http://paperless.invalid").split("?")[0]
        method = request.get_method()
        body = json.loads(request.data) if request.data else {}
        item = re.fullmatch(r"(/api/\w+/)(-?\d+)/", path)
        if method == "GET":
            answer = self.stored[path] if item else {"results": []}
        else:
            self.writes.append((method, path))
            answer = {**self.stored.get(path, {}), **body}
            if method == "POST" and "id" not in answer:
                self.next_id += 1
                answer["id"] = self.next_id
                self.stored[f"{path}{self.next_id}/"] = answer
        response = io.BytesIO(json.dumps(answer).encode())
        response.headers = {}
        return response


@tagged("post_install", "-at_install", "usl_documents")
class TestImportTest(SingleCopyCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        parameters = cls.env["ir.config_parameter"].sudo()
        parameters.set_str("usl_documents.paperless_url", "http://paperless.invalid")
        parameters.set_str("usl_documents.paperless_token", "synthetic")
        parameters.set_int("usl_documents.paperless_service_user_id", 1)

    def setUp(self):
        super().setUp()
        self.paperless = FakePaperless()
        self.startPatcher(
            patch("urllib.request.urlopen", side_effect=self.paperless),
        )

    def _import(self, model, fields, *rows, dryrun, **options):
        lines = [",".join(fields), *rows]
        return self.env(user=self.manager)["base_import.import"].create(
            {
                "res_model": model,
                "file": BinaryBytes("\n".join(lines).encode()),
                "file_type": "text/csv",
                "file_name": "synthetic.csv",
            },
        ).execute_import(
            fields,
            [],
            {
                "has_headers": True,
                "quoting": '"',
                "separator": ",",
                "encoding": "utf-8",
                **options,
            },
            dryrun=dryrun,
        )

    def _assert_only_the_import_writes(self, model, fields, *rows, **options):
        before = self.env[model].sudo().with_context(active_test=False).search([])
        test = self._import(model, fields, *rows, dryrun=True, **options)
        self.assertEqual(self.paperless.writes, [])
        self.assertTrue(test["ids"], test["messages"])
        self.assertFalse(test["messages"])
        self.env.invalidate_all()
        self.assertEqual(
            self.env[model].sudo().with_context(active_test=False).search([]), before,
        )
        done = self._import(model, fields, *rows, dryrun=False, **options)
        self.assertTrue(done["ids"], done["messages"])
        self.assertTrue(self.paperless.writes)
        return self.paperless.writes

    def test_new_tags_and_correspondents(self):
        for model, path in (
            ("usl.paperless.tag", "/api/tags/"),
            ("usl.paperless.correspondent", "/api/correspondents/"),
            ("usl.paperless.document.type", "/api/document_types/"),
        ):
            with self.subTest(model):
                self.paperless.writes.clear()
                writes = self._assert_only_the_import_writes(
                    model, ["name"], "Synthetic one", "Synthetic two",
                )
                self.assertEqual(writes, [("POST", path)] * 2)

    def test_a_tag_that_the_file_names_again(self):
        """The test changes a tag that it made itself: Paperless has no such tag."""
        writes = self._assert_only_the_import_writes(
            "usl.paperless.tag",
            ["id", "name"],
            "__import__.synthetic_a,Synthetic one",
            "__import__.synthetic_b,Synthetic two",
            "__import__.synthetic_a,Synthetic three",
        )
        # The import tries the rows together first, then one by one.
        self.assertEqual(writes[-1][0], "PATCH")
        self.assertEqual(
            self.env.ref("__import__.synthetic_a").name, "Synthetic three",
        )

    def test_a_tag_that_exists_already(self):
        tag = self.env["usl.paperless.tag"].sudo().with_context(
            usl_documents_cache_write=True,
        ).create({"name": "Synthetic tag", "paperless_id": 812, "match": "words"})
        self.paperless.stored["/api/tags/812/"] = {
            "id": 812, "name": "Synthetic tag", "match": "words", "color": "#000000",
        }
        self.env["ir.model.data"].create(
            {
                "module": "usl_documents",
                "name": "synthetic_tag",
                "model": tag._name,
                "res_id": tag.id,
            },
        )
        writes = self._assert_only_the_import_writes(
            "usl.paperless.tag",
            ["id", "color"],
            "usl_documents.synthetic_tag,#112233",
        )
        self.assertEqual(writes, [("PATCH", "/api/tags/812/")])
        self.assertEqual((tag.name, tag.color), ("Synthetic tag", "#112233"))

    def test_a_shared_view_and_its_new_tags(self):
        writes = self._assert_only_the_import_writes(
            "usl.document.smart.view",
            ["name", "scope", "archive_native", "tag_ids"],
            "Synthetic view,shared,1,Synthetic view tag",
            name_create_enabled_fields={"tag_ids": True},
        )
        self.assertEqual(
            writes, [("POST", "/api/tags/"), ("POST", "/api/saved_views/")],
        )

    def test_the_identity_of_a_reader(self):
        self._map_to_paperless(self.colleague)
        document = self._document()
        mapping = self.env["usl.paperless.user.mapping"].sudo().search(
            [("user_id", "=", self.colleague.id)],
        )
        writes = self._assert_only_the_import_writes(
            "usl.paperless.user.mapping", [".id", "active"], f"{mapping.id},0",
        )
        self.assertEqual({path for _method, path in writes}, {"/api/documents/bulk_edit/"})
        self.assertEqual(document.permission_sync_state, "synchronized")

    def test_the_readers_of_a_linked_document(self):
        self._map_to_paperless(self.colleague)
        document = self._document(access_scope="linked_record")
        document.link_to_record("project.task", self.task.id)
        self.paperless.writes.clear()
        # A former failure is not repaired by a test, and does not stop it.
        for state in ("synchronized", "failed"):
            with self.subTest(state), self.cr.savepoint() as savepoint:
                document.with_context(usl_documents_cache_write=True).write(
                    {"permission_sync_state": state},
                )
                self._assert_only_the_import_writes(
                    "project.task",
                    [".id", "project_id/.id"],
                    f"{self.task.id},{self.hidden_task.project_id.id}",
                )
                savepoint.rollback()
            self.paperless.writes.clear()

    def test_every_write_uses_the_same_way_out(self):
        """No request of the client leaves Odoo by another way."""
        client = self.env["usl.document"]._paperless()
        self.env.cr.postrollback.data[IMPORT_TEST] = {}
        self.addCleanup(self.env.cr.postrollback.data.pop, IMPORT_TEST, None)
        client.upload_multipart(b"synthetic", "a.pdf", "application/pdf")
        client.update_version(7001, b"synthetic", "a.pdf", "application/pdf")
        client.trash_document(7001)
        client.set_document_permissions(7001, view_users=[], change_users=[])
        client.delete_metadata("tags", 812)
        self.assertEqual(self.paperless.writes, [])
