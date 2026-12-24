from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.fields import Domain
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install", "usl_task_content_search")
class TestTaskReportSearch(TransactionCase):
    """Reports that reuse the search view of tasks accept what a person types in it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.actor = new_test_user(cls.env, login="qa-report-search-user", groups="project.group_project_user")
        cls.project = cls.env["project.project"].create({"name": "[QA Report] Launch plan"})
        cls.task, cls.other = cls.env["project.task"].create([
            {
                "name": name, "description": description, "project_id": cls.project.id,
                "user_ids": [Command.link(cls.actor.id)],
            }
            for name, description in (
                ("[QA Report] Copper kettle", "<p>Amber heliograph specification</p>"),
                ("[QA Report] Ordinary task", "<p>Nothing to see</p>"),
            )
        ])
        cls.env.flush_all()

    def _typed_domain(self, text):
        """The domain that the client builds when a person types in the report's search box."""
        action = self.env.ref("project.action_project_task_user_tree")
        report = self.env[action.res_model].with_user(self.actor)
        arch = etree.fromstring(report.get_view(action.search_view_id.id, "search")["arch"])
        node = arch.xpath("//field[@name='name']")[0]
        return report, safe_eval(node.get("filter_domain"), {"self": text})

    def test_text_typed_in_tasks_analysis_finds_the_tasks(self):
        for text in ("Copper kettle", "Amber heliograph"):
            with self.subTest(text=text):
                report, domain = self._typed_domain(text)
                in_project = Domain("project_id", "=", self.project.id)
                self.assertEqual(report.search(in_project & Domain(domain)).task_id, self.task)
                self.assertEqual(
                    report.formatted_read_group(in_project & Domain(domain), ["project_id"], ["__count"])[0]["__count"], 1,
                )

    def test_a_parent_title_finds_its_children_in_tasks_analysis(self):
        middle, leaf = self.env["project.task"].create([
            {"name": name, "project_id": self.project.id, "user_ids": [Command.link(self.actor.id)]}
            for name in ("[QA Report] Copper lid", "[QA Report] Handle")
        ])
        middle.parent_id = self.task
        leaf.parent_id = middle
        self.env.flush_all()
        for text, expected in (
            ("Copper kettle", self.task | middle),
            ("Copper lid", self.task | middle | leaf),
        ):
            with self.subTest(text=text):
                report, domain = self._typed_domain(text)
                found = report.search(Domain("project_id", "=", self.project.id) & Domain(domain))
                self.assertEqual(found.task_id, expected)

    def test_a_text_search_in_tasks_analysis_runs_without_jit(self):
        """Compiling this broad search costs seconds: every way to read the report avoids it."""
        cr = self.env.cr
        cr.execute("SELECT set_config('jit', 'on', true)")
        execute = cr.execute
        settings = []

        def observe(query, *args, **kwargs):
            text = query._sql_tuple[0] if hasattr(query, "_sql_tuple") else query
            if isinstance(text, str) and text.lstrip().startswith("SELECT") and "report_project_task_user" in text:
                execute("SHOW jit")
                settings.append(cr.fetchone()[0])
            return execute(query, *args, **kwargs)

        report, typed = self._typed_domain("Copper kettle")
        content = Domain("project_id", "=", self.project.id) & Domain(typed)
        plain = Domain("project_id", "=", self.project.id)
        reads = {
            "list": lambda domain: report.search_fetch(domain, ["name"]),
            "count": report.search_count,
            "graph": lambda domain: report.formatted_read_group(domain, ["project_id"], ["__count"]),
            "pivot": lambda domain: report.formatted_read_grouping_sets(domain, [[], ["project_id"]], ["__count"]),
        }
        for name, read in reads.items():
            for domain, expected in ((content, "off"), (plain, "on")):
                with self.subTest(read=name, jit=expected):
                    settings.clear()
                    with patch.object(cr, "execute", observe):
                        read(domain)
                    self.assertEqual(set(settings), {expected})
                    cr.execute("SHOW jit")
                    self.assertEqual(cr.fetchone()[0], "on")

    def test_a_task_without_access_stays_out_of_the_report_search(self):
        self.project.privacy_visibility = "followers"
        self.task.user_ids = False
        self.task.message_unsubscribe(self.actor.partner_id.ids)
        self.env.flush_all()
        report, domain = self._typed_domain("Copper kettle")
        self.assertFalse(report.search(Domain("project_id", "=", self.project.id) & Domain(domain)))

    def test_reports_do_not_inherit_task_fields_that_they_lack(self):
        """Another model that reuses a search view of tasks also gets what this module adds to it."""
        broken = []
        for view in self.env["ir.ui.view"].search([("type", "=", "search"), ("mode", "=", "primary")]):
            if view.model not in self.env:
                continue
            arch = etree.fromstring(view.get_combined_arch())
            for node in arch.iter("field", "filter"):
                used = " ".join(node.get(name) or "" for name in ("filter_domain", "domain", "context"))
                broken += [
                    (view.model, view.xml_id, name)
                    for name in ("usl_search_text", "personal_stage_type_id")
                    if (f"'{name}'" in used or node.get("name") == name) and name not in self.env[view.model]._fields
                ]
        self.assertFalse(broken)
