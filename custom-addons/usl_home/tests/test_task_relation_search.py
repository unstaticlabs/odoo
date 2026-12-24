"""One-hop search evidence uses current native task and source authority."""

from unittest.mock import patch

from markupsafe import Markup

from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.exceptions import AccessError, UserError


@tagged("post_install", "-at_install", "usl_search_relations")
class TestTaskRelationSearch(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create({"name": "[QA] Indigo workshop"})
        cls.actor = new_test_user(cls.env, login="qa-search-relations", groups="project.group_project_user",
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)])
        cls.env = cls.env(context={**cls.env.context, "allowed_company_ids": cls.company.ids})
        cls.project = cls.env["project.project"].create({"name": "[QA] Parcel workshop", "company_id": cls.company.id})
        cls.Task = cls.env["project.task"].with_user(cls.actor)
        cls.service = cls.env["usl.home.service"].with_user(cls.actor)

    def _task(self, name="[QA] Prepare parcel", **values):
        return self.env["project.task"].create({"name": name, "project_id": self.project.id,
            "user_ids": [Command.link(self.actor.id)], **values})

    def _index(self):
        self.env["project.task"]._cron_usl_index_task_content()
        self.env["project.project"]._cron_usl_index_content()

    def _ids(self, query):
        """The native search: a task's own text only."""
        return self.Task.search([("usl_search_text", "ilike", query)]).ids

    def _home(self, query, **kwargs):
        return self.service.search_records(query, categories=["tasks"], **kwargs)["groups"][0]["records"]

    def _home_ids(self, query):
        """The tasks Home lists one by one (parent explanations included)."""
        return [row["id"] for row in self._home(query, limit=25) if row.get("kind") != "task_group"]

    def _opened(self, action, service=None):
        """The tasks a grouping action lists, evaluated as the web client would."""
        self.assertFalse([c for c in action["domain"] if isinstance(c, tuple) and c[0] == "id"], "no id list may travel")
        env = (service or self.service).env
        return env["project.task"].with_context(**action["context"]).search(action["domain"])

    def _groups(self, query):
        return [row for row in self._home(query, limit=25) if row.get("kind") == "task_group"]

    def test_project_description_is_one_grouping_row_not_one_row_per_task(self):
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        children = self.env["project.task"].create([{"name": "[QA] Workshop step %s" % i,
            "project_id": self.project.id, "user_ids": [Command.link(self.actor.id)]} for i in range(7)])
        self._index()
        rows = self._home("heliograph indigo", limit=5)
        self.assertEqual([row.get("kind") for row in rows], ["task_group"])
        group = rows[0]
        self.assertEqual((group["model"], group["id"], group["count"]), ("project.project", self.project.id, 7))
        self.assertEqual(group["title"], "7 tasks in project [QA] Parcel workshop")
        self.assertIn("indigo heliograph", group["excerpt"])
        self.assertFalse(self.Task.search([("usl_search_text", "ilike", "heliograph indigo")]))
        kwargs = {"source_relation": "project_tasks", "source_record_id": self.project.id, "source_query": "heliograph indigo"}
        action = self.service.get_search_result_action("project.project", self.project.id, **kwargs)
        self.assertEqual(action["res_model"], "project.task")
        self.assertEqual(self._opened(action).ids, sorted(children.ids, reverse=True))
        self.assertIs(action["context"]["active_test"], False)
        for forged in ({"source_query": "unrelated"}, {"source_record_id": self.project.id + 1}):
            with self.assertRaises(UserError):
                self.service.get_search_result_action("project.project", self.project.id, **(kwargs | forged))

    def test_grouping_row_and_parent_label_are_translated_to_french(self):
        if not self.env["res.lang"].with_context(active_test=False).search([("code", "=", "fr_FR"), ("active", "=", True)]):
            self.skipTest("French is not installed in this database")
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        parent = self._task("[QA] Assemble the canopy", description="<p>Repair the copper sextant.</p>")
        self._task("[QA] Prepare the table", parent_id=parent.id)
        self._task("[QA] Workshop step 1")
        self._task("[QA] Workshop step 2")
        self._index()
        french = self.service.with_context(lang="fr_FR")
        rows = french.search_records("heliograph indigo", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual(rows[0]["title"], "4 tâches dans le projet [QA] Parcel workshop")
        rows = french.search_records("copper sextant", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual(rows[1]["source"]["label"], "Par la tâche parente : [QA] Assemble the canopy")

    def test_a_group_of_one_task_reads_in_the_singular(self):
        if not self.env["res.lang"].with_context(active_test=False).search([("code", "=", "fr_FR"), ("active", "=", True)]):
            self.skipTest("French is not installed in this database")
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        self._task("[QA] Workshop step 1")
        self._index()
        self.assertEqual(self._home("heliograph indigo")[0]["title"], "1 task in project [QA] Parcel workshop")
        french = self.service.with_context(lang="fr_FR")
        row = french.search_records("heliograph indigo", categories=["tasks"])["groups"][0]["records"][0]
        self.assertEqual(row["title"], "1 tâche dans le projet [QA] Parcel workshop")

    def test_the_first_page_scans_no_relation_without_an_own_match(self):
        self.project.description = "<p>Fit the indigo heliograph quartz.</p>"
        self._task("[QA] Workshop step 1")
        self._task("[QA] Own parcel", description="<p>Quartz lantern.</p>")
        self._index()
        Task = type(self.env["project.task"])
        refused = AssertionError("The relation was scanned on the first page")
        with patch.object(Task, "_usl_relation_content_domain", side_effect=refused), \
                patch.object(Task, "_usl_home_task_domain", side_effect=refused):
            self.assertEqual(self._home("qqzzvv"), [])
            rows = self._home("heliograph indigo")
            self.assertEqual([row.get("kind") for row in rows], ["task_group"])
            self.assertEqual(rows[0]["count"], 2)
            own = self._home("quartz")
            self.assertEqual([row.get("kind") for row in own], [None, "task_group"])
            self.assertEqual(own[1]["count"], 1)

    def test_the_grouped_list_is_evaluated_by_the_server_and_matches_the_count(self):
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        parent = self._task("[QA] Heliograph plan", description="<p>Indigo heliograph stand.</p>")
        listed_child = self._task("[QA] Child of a matching parent", parent_id=parent.id)
        title_parent = self._task("[QA] Indigo heliograph title only")
        title_child = self._task("[QA] Child of a title parent", parent_id=title_parent.id)
        plain = [self._task("[QA] Workshop step %s" % i) for i in range(3)]
        archived = self._task("[QA] Workshop archived")
        archived.active = False
        self._index()
        rows = self._home("indigo heliograph", limit=25)
        group, = [row for row in rows if row.get("kind") == "task_group"]
        action = self.service.get_search_result_action("project.project", self.project.id,
            source_relation="project_tasks", source_record_id=self.project.id, source_query="indigo heliograph")
        opened = self._opened(action)
        self.assertEqual(len(opened), group["count"])
        self.assertEqual(set(opened.ids), {*(task.id for task in plain), archived.id})
        # Home lists both children: one through the description, one through the title.
        for child in (listed_child, title_child):
            self.assertEqual([row["id"] for row in rows if not row.get("kind")].count(child.id), 1)

    def test_a_child_stays_reachable_when_its_parent_matches_outside_its_description(self):
        self.project.description = "<p>Fit the azure heliograph.</p>"
        by_title = self._task("[QA] Azure heliograph plan", description="<p>Unrelated steps.</p>")
        by_chatter = self._task("[QA] Workshop talk")
        by_chatter.message_post(body="The azure heliograph arrived.", message_type="comment", subtype_xmlid="mail.mt_note")
        by_description = self._task("[QA] Canopy", description="<p>Azure heliograph stand.</p>")
        title_child, chatter_child, listed_child = (
            self._task("[QA] Neutral step %s" % i, parent_id=parent.id)
            for i, parent in enumerate((by_title, by_chatter, by_description)))
        self._index()
        self.env["mail.message"]._cron_usl_index_task_messages()
        listed = {by_title.id, by_chatter.id, by_description.id, listed_child.id, title_child.id}
        grouped = {chatter_child.id}
        # One page, then small pages: the group is counted by two different paths.
        self.assertEqual(set(self._home_ids("azure heliograph")), listed)
        self.assertEqual([row["count"] for row in self._groups("azure heliograph")], [1])
        paged = []
        for offset in range(0, 8, 2):
            paged += self._home("azure heliograph", limit=2, offset=offset)
        self.assertEqual(sorted(row["id"] for row in paged if not row.get("kind")), sorted(listed))
        self.assertEqual({row["count"] for row in paged if row.get("kind")}, {1})
        action = self.service.get_search_result_action("project.project", self.project.id,
            source_relation="project_tasks", source_record_id=self.project.id, source_query="azure heliograph")
        self.assertEqual(set(self._opened(action).ids), grouped)

    def test_a_parent_title_lists_its_child_once_at_each_level(self):
        self.project.description = "<p>Fit the azure heliograph.</p>"
        root = self._task("[QA] Azure heliograph plan")
        middle = self._task("[QA] Neutral step", parent_id=root.id)
        below = self._task("[QA] Azure heliograph stand", parent_id=self._task("[QA] Holder").id)
        leaf = self._task("[QA] Neutral detail", parent_id=below.id)
        self._index()
        rows = self._home("azure heliograph", limit=25)
        listed = [row["id"] for row in rows if not row.get("kind")]
        self.assertEqual(sorted(listed), sorted((root | middle | below.parent_id | below | leaf).ids))
        self.assertFalse([row for row in rows if row.get("kind")])

    def test_the_parent_description_filter_does_not_widen_a_tasks_own_text(self):
        parent = self._task("[QA] Canopy", description="<p>Repair the copper sextant.</p>")
        child = self._task("[QA] Neutral step", parent_id=parent.id)
        self._index()
        scope = [("project_id", "=", self.project.id)]
        self.assertEqual(self.Task.search([*scope, ("usl_search_parent_description", "ilike", "sextant copper")]), child)
        self.assertEqual(self.Task.search([*scope, ("usl_search_parent_description", "not ilike", "sextant copper")]), parent)
        self.assertEqual(self.Task.search([*scope, ("usl_search_text", "ilike", "sextant copper")]), parent)

    def test_ordinary_reads_explain_archived_tasks_and_archived_sources(self):
        parent = self._task("[QA] Assemble the canopy", description="<p>Repair the copper sextant.</p>")
        child = self._task("[QA] Prepare the table", parent_id=parent.id)
        lone = self._task("[QA] Archived child", parent_id=parent.id)
        self._index()
        lone.active = False
        parent.active = False
        task = self.env["project.task"].with_user(self.actor).with_context(search_source_query="copper sextant")
        for record in (child, lone):
            sources = task.browse(record.id).read(["usl_search_sources"])[0]["usl_search_sources"]
            self.assertEqual(sources[0]["id"], parent.id, record.name)
        action = self.service.get_search_result_action("project.task", child.id, source_relation="parent_id",
            source_record_id=parent.id, source_query="copper sextant")
        self.assertEqual(action["res_id"], parent.id)

    def test_the_project_stays_visible_and_listed_tasks_leave_the_group(self):
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        own = self._task("[QA] Indigo heliograph plan")
        other = self._task("[QA] Workshop step")
        self._index()
        self.assertEqual(self._home_ids("heliograph indigo"), [own.id])
        group, = self._groups("heliograph indigo")
        self.assertEqual(group["count"], 1)
        projects = self.service.search_records("heliograph indigo", categories=["projects"])["groups"][0]["records"]
        self.assertEqual([row["id"] for row in projects], [self.project.id])
        action = self.service.get_search_result_action("project.project", self.project.id,
            source_relation="project_tasks", source_record_id=self.project.id, source_query="heliograph indigo")
        self.assertEqual(self._opened(action), other)

    def test_the_grouping_row_closes_the_list_after_every_own_match(self):
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        own = [self._task("[QA] Indigo heliograph %s" % i) for i in range(3)]
        self._task("[QA] Workshop step")
        self._index()
        first = self._home("heliograph indigo", limit=2)
        self.assertEqual([row.get("kind") for row in first], [None, None])
        last = self._home("heliograph indigo", limit=2, offset=2)
        self.assertEqual([row.get("kind") for row in last], [None, "task_group"])
        self.assertEqual({row["id"] for row in first + last if not row.get("kind")}, {task.id for task in own})

    def test_native_search_keeps_matching_only_a_tasks_own_text(self):
        self.project.description = "<p>Reclaim the TVA balance.</p>"
        parent = self._task("[QA] Parent plan", description="<p>Audit the TVA balance.</p>")
        mentions = self._task("[QA] TVA return")
        silent = self._task("[QA] Pack the parcel")
        child = self._task("[QA] Wrap parcel", parent_id=parent.id)
        self._index()
        in_project = self.Task.search([("project_id", "=", self.project.id), ("usl_search_text", "ilike", "TVA")])
        self.assertEqual(set(in_project.ids), {parent.id, mentions.id})
        self.assertFalse((silent | child) & in_project)
        self.assertEqual(set(self.Task.search([("project_id", "=", self.project.id),
            ("usl_search_text", "not ilike", "TVA")]).ids), {silent.id, child.id})
        self.assertEqual(set(self._home_ids("TVA")), {parent.id, mentions.id, child.id})

    def test_relation_matches_rank_after_own_matches(self):
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        parent = self._task("[QA] Assemble the canopy", description="<p>Repair the copper sextant.</p>")
        own = self._task("[QA] Own note", description="<p>Indigo heliograph and copper sextant.</p>")
        child = self._task("[QA] Prepare the table", parent_id=parent.id)
        self._index()
        self.assertGreater(child.id, parent.id)
        self.assertEqual(self._home_ids("copper sextant"), [own.id, parent.id, child.id])
        rows = self._home("indigo heliograph", limit=25)
        self.assertEqual([row.get("kind") for row in rows], [None, "task_group"])
        self.assertEqual(rows[0]["id"], own.id)

    def test_typo_suggestions_and_relation_matches_do_not_mix(self):
        parent = self._task("[QA] Assemble the canopy", description="<p>Repair the copper sextant.</p>")
        child = self._task("[QA] Prepare the table", parent_id=parent.id)
        typo = self._task("Recherche Odoo")
        self.project.description = "<p>Fit the indigo heliograph.</p>"
        self._index()
        service = self.service.with_context(usl_title_suggestions=True)
        rows = service.search_records("copper sextant", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual([row["id"] for row in rows], [parent.id, child.id])
        self.assertFalse(any(row.get("title_suggestion") for row in rows))
        rows = service.search_records("heliograph indigo", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual([row.get("kind") for row in rows], ["task_group"])
        self.assertFalse(any(row.get("title_suggestion") for row in rows))
        rows = service.search_records("Rechrche Odoo", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual([(row["id"], row.get("title_suggestion")) for row in rows], [(typo.id, True)])

    def test_a_row_always_names_its_parent_so_the_client_can_hide_a_listed_one(self):
        parent = self._task("[QA] Assemble the canopy", description="<p>Repair the copper sextant.</p>")
        child = self._task("[QA] Prepare the table", parent_id=parent.id)
        self._index()
        for kwargs in ({"limit": 25}, {"limit": 1, "offset": 1}):
            row = next(row for row in self._home("copper sextant", **kwargs) if row["id"] == child.id)
            self.assertEqual((row["source"]["model"], row["source"]["id"]), ("project.task", parent.id))
            self.assertTrue(row["source"]["open_label"])

    def test_parent_description_retrieves_only_its_immediate_child(self):
        parent = self._task("[QA] First plan", description="<p>Repair the copper sextant.</p>")
        child = self._task(parent_id=parent.id)
        grandchild = self._task("[QA] Wrap parcel", parent_id=child.id)
        self._index()
        ids = self._home_ids("sextant copper")
        self.assertIn(child.id, ids)
        self.assertNotIn(grandchild.id, ids)
        self.assertNotIn(child.id, self._ids("sextant copper"))
        sources = child.with_user(self.actor).with_context(search_source_query="sextant copper").read(["usl_search_sources"])[0]["usl_search_sources"]
        self.assertEqual(sources[0]["id"], parent.id)

    def test_source_edit_and_removed_relation_withdraw_the_old_match(self):
        parent = self._task(description="<p>Silver astrolabe.</p>")
        child = self._task(parent_id=parent.id)
        self._index()
        self.assertIn(child.id, self._home_ids("silver astrolabe"))
        parent.description = "<p>Violet compass.</p>"
        self.assertNotIn(child.id, self._home_ids("silver astrolabe"))
        self._index()
        self.assertIn(child.id, self._home_ids("compass violet"))
        child.parent_id = False
        self.assertNotIn(child.id, self._home_ids("compass violet"))

    def test_hidden_source_field_removes_match_and_raw_source_metadata(self):
        self.project.description = "<p>Amber chronometer.</p>"
        child = self._task()
        self._index()
        self.assertEqual([row["count"] for row in self._groups("chronometer amber")], [1])
        with patch.object(self.env["project.project"]._fields["description"], "groups", "base.group_system"):
            # Native read permission is memoized for one Environment/request.
            denied = self.service.with_context(qa_field_access_phase="hidden-project-description")
            self.assertFalse(denied.search_records("chronometer amber", categories=["tasks"])["groups"][0]["records"])
            sources = self.Task.with_context(qa_field_access_phase="hidden-project-description-2").browse(child.id).with_context(
                search_source_query="chronometer amber").read(["usl_search_sources"])[0]["usl_search_sources"]
            self.assertFalse(sources)
        self.assertEqual([row["count"] for row in self._groups("chronometer amber")], [1])

    def test_two_paths_do_not_duplicate_and_a_listed_task_is_not_in_a_group(self):
        self.project.description = "<p>Teal pendulum.</p>"
        parent = self._task(description="<p>Teal pendulum.</p>")
        child = self._task(parent_id=parent.id)
        self._index()
        rows = self._home("pendulum teal", limit=25)
        self.assertEqual([row["id"] for row in rows if not row.get("kind")].count(child.id), 1)
        self.assertEqual(self._groups("pendulum teal"), [])
        self.assertNotIn(child.id, self.Task.search([("usl_search_text", "ilike", "pendulum teal")]).ids)
        self.assertIn(child.id, self.Task.search([("usl_search_text", "not ilike", "pendulum teal")]).ids)

    def test_native_source_action_rechecks_edge_query_and_selected_source(self):
        parent = self._task(description="<p>Coral tellurium.</p>")
        child = self._task(parent_id=parent.id)
        other = self._task("[QA] Another plan", description="<p>Coral tellurium.</p>")
        self._index()
        kwargs = {"source_relation": "parent_id", "source_record_id": parent.id, "source_query": "tellurium coral"}
        action = self.service.get_search_result_action("project.task", child.id, **kwargs)
        self.assertEqual((action["res_model"], action["res_id"]), ("project.task", parent.id))
        for forged in ({"source_record_id": other.id}, {"source_relation": "user_ids"},
                       {"source_query": "unrelated"}, {"source_record_id": True}):
            with self.assertRaises(UserError):
                self.service.get_search_result_action("project.task", child.id, **(kwargs | forged))
        child.parent_id = other
        with self.assertRaises(UserError):
            self.service.get_search_result_action("project.task", child.id, **kwargs)
        parent.description = "<p>Replacement source.</p>"
        with self.assertRaises(UserError):
            self.service.get_search_result_action("project.task", child.id, **kwargs)

    def test_withdrawn_project_removes_evidence_but_keeps_independent_own_matches(self):
        self.project.description = "<p>Ochre escapement.</p>"
        linked = self._task()
        independent = self._task(description="<p>Ochre escapement.</p>")
        self._index()
        kwargs = {"source_relation": "project_tasks", "source_record_id": self.project.id, "source_query": "escapement ochre"}
        self.assertEqual(self._home_ids("escapement ochre"), [independent.id])
        self.assertEqual([row["count"] for row in self._groups("escapement ochre")], [1])
        rule = self.env["ir.rule"].create({"name": "[QA] Withdraw project source",
            "model_id": self.env["ir.model"]._get_id("project.project"),
            "domain_force": repr([("id", "!=", self.project.id)]), "global": True})
        self.env.invalidate_all()
        self.assertEqual(self._home_ids("escapement ochre"), [independent.id])
        self.assertEqual(self._groups("escapement ochre"), [])
        values = self.Task.browse(linked.id).with_context(search_source_query="escapement ochre").read(["usl_search_sources"])[0]
        self.assertFalse(values["usl_search_sources"])
        with self.assertRaises((UserError, AccessError)):
            self.service.get_search_result_action("project.project", self.project.id, **kwargs)
        rule.unlink()
        self.env.invalidate_all()
        self.assertEqual([row["count"] for row in self._groups("escapement ochre")], [1])
        self.assertTrue(self.Task.browse(linked.id).with_context(search_source_query="escapement ochre").usl_search_sources)

    def test_two_company_scopes_and_source_opening(self):
        other = self.env["res.company"].create({"name": "[QA] Copper workshop"})
        self.actor.company_ids = [Command.link(other.id)]
        project = self.env["project.project"].with_company(other).create({
            "name": "[QA] Other parcel", "description": "<p>Ivory gnomon.</p>", "company_id": other.id})
        child = self._task(project_id=project.id)
        self._index()
        kwargs = {"source_relation": "project_tasks", "source_record_id": project.id, "source_query": "gnomon ivory"}
        mine = self.service.with_context(allowed_company_ids=self.company.ids)
        theirs = self.service.with_context(allowed_company_ids=other.ids)
        self.assertFalse(mine.search_records("gnomon ivory", categories=["tasks"])["groups"][0]["records"])
        rows = theirs.search_records("gnomon ivory", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual([(row["id"], row["count"]) for row in rows], [(project.id, 1)])
        action = theirs.get_search_result_action("project.project", project.id, **kwargs)
        self.assertEqual(self._opened(action, theirs), child)
        with self.assertRaises((UserError, AccessError)):
            mine.get_search_result_action("project.project", project.id, **kwargs)

    def test_exact_own_title_and_existing_message_source_keep_their_priority(self):
        exact = self._task("Indigo heliograph")
        child = self._task()
        self.project.description = "<p>Indigo heliograph.</p>"
        message = child.message_post(body=Markup("<p>Indigo heliograph shared instructions.</p>"),
            message_type="comment", subtype_xmlid="mail.mt_comment")
        self._index()
        self.env["mail.message"]._cron_usl_index_task_messages()
        rows = self.service.search_records("Indigo heliograph", categories=["tasks"])["groups"][0]["records"]
        self.assertEqual(rows[0]["id"], exact.id)
        row = next(row for row in rows if row["id"] == child.id)
        self.assertEqual((row["source"]["kind"], row["source"]["id"]), ("message", message.id))
        action = self.service.get_search_result_action("project.task", child.id, message.id, "body")
        self.assertEqual((action["res_model"], action["res_id"]), ("project.task", child.id))
        self.assertEqual(action["usl_highlight_message_id"], message.id)

    def test_pagination_and_raw_export_agree_without_writes(self):
        parent = self._task("[QA] Armillary plan", description="<p>Violet armillary.</p>")
        children = self.env["project.task"].create([{"name": "[QA] Parcel %s" % i, "parent_id": parent.id,
            "project_id": self.project.id, "user_ids": [Command.link(self.actor.id)]} for i in range(7)])
        self._index()
        exporter = new_test_user(self.env, login="qa-relations-export", groups="project.group_project_user,base.group_allow_export",
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        self.env.flush_all()
        expected = [parent.id, *reversed(children.ids)]
        with patch.object(type(self.env["project.task"]), "_write", side_effect=AssertionError("Search wrote a task")), \
                patch.object(type(self.env["project.project"]), "_write", side_effect=AssertionError("Search wrote a project")):
            for size in (1, 3, 5):
                pages = [row["id"] for offset in range(0, len(expected), size)
                    for row in self._home("armillary violet", limit=size, offset=offset)]
                self.assertEqual(pages, expected)
            rows = self.Task.with_context(search_source_query="armillary violet").search_read(
                [("id", "in", children.ids)], ["usl_search_sources"], order="id desc")
            self.assertTrue(all(row["usl_search_sources"][0]["id"] == parent.id for row in rows))
            with self.assertRaises(UserError):
                self.Task.browse(children.ids).export_data(["usl_search_sources"])
            exported = children.with_user(exporter).with_context(search_source_query="armillary violet").export_data(["usl_search_sources"])
            self.assertEqual(len(exported["datas"]), len(children))
            action = self.service.get_search_result_action("project.task", children[0].id,
                source_relation="parent_id", source_record_id=parent.id, source_query="armillary violet")
            self.assertEqual(action["res_id"], parent.id)

    def test_new_task_and_empty_query_have_no_source(self):
        self.assertFalse(self.Task.new({"name": "[QA] Unsaved parcel"}).usl_search_sources)
        child = self._task()
        self.assertFalse(self.Task.browse(child.id).with_context(search_source_query="").usl_search_sources)

    def test_managed_readonly_agent_uses_the_same_native_relation_path(self):
        if "usl.agent" not in self.env:
            self.skipTest("Native Agent parity runs in the Distribution registry")
        group = self.env.ref("project.group_project_user")
        agent = self.env["usl.agent"].with_user(self.actor).create({
            "name": "[QA] Relation reader", "purpose": "Find readable task context",
            "company_id": self.company.id, "company_ids": [Command.set(self.company.ids)],
            "delegated_group_ids": [Command.set(group.ids)], "read_only_group_ids": [Command.set(group.ids)],
            "access_mode": "read_only",
        })
        self.project.description = "<p>Jade orrery.</p>"
        child = self._task()
        self._index()
        native = self.env["project.task"].with_user(agent.user_id).with_context(allowed_company_ids=self.company.ids)
        domain = [("usl_search_text", "ilike", "orrery jade")]
        self.assertEqual(native.search(domain).ids, self.Task.search(domain).ids)
        values = native.browse(child.id).with_context(search_source_query="orrery jade").read(["usl_search_sources"])[0]
        self.assertEqual(values["usl_search_sources"][0]["id"], self.project.id)
        with self.assertRaises(AccessError):
            native.browse(child.id).write({"name": "Changed"})
        self.assertEqual(child.name, "[QA] Prepare parcel")

    def test_parent_rule_and_relation_field_withdraw_raw_evidence(self):
        parent = self._task(description="<p>Bronze tellurion.</p>")
        child = self._task(parent_id=parent.id)
        self._index()
        self.assertIn(child.id, self._home_ids("tellurion bronze"))
        rule = self.env["ir.rule"].create({"name": "[QA] Withdraw parent source",
            "model_id": self.env["ir.model"]._get_id("project.task"),
            "domain_force": repr([("id", "!=", parent.id)]), "global": True})
        self.env.invalidate_all()
        self.assertNotIn(child.id, self._home_ids("tellurion bronze"))
        self.assertFalse(self.Task.browse(child.id).with_context(search_source_query="tellurion bronze").usl_search_sources)
        rule.unlink()
        self.env.invalidate_all()
        with patch.object(self.Task._fields["parent_id"], "groups", "base.group_system"):
            denied = self.Task.with_context(qa_field_access_phase="hidden-parent-relation")
            # The existing generic Content traversal checks child_ids' inverse
            # parent_id too. Preserve that native refusal, for Home as well; the
            # source projection must still return no hidden parent metadata.
            self.assertEqual(denied.search([("id", "=", child.id)]).ids, child.ids)
            with self.assertRaises(AccessError):
                denied.search([("usl_search_text", "ilike", "tellurion bronze")])
            with self.assertRaises(AccessError):
                self.service.with_context(qa_field_access_phase="hidden-parent-home").search_records(
                    "tellurion bronze", categories=["tasks"])
            with self.assertRaises(AccessError):
                denied.browse(child.id).with_context(search_source_query="tellurion bronze").usl_search_sources
        self.assertIn(child.id, self._home_ids("tellurion bronze"))

    def test_hidden_source_name_is_absent_from_source_metadata(self):
        self.project.description = "<p>Rose equatorium.</p>"
        child = self._task()
        self._index()
        with patch.object(self.env["project.project"]._fields["name"], "groups", "base.group_system"):
            reader = self.Task.with_context(qa_field_access_phase="hidden-project-name", search_source_query="equatorium rose")
            source = reader.browse(child.id).read(["usl_search_sources"])[0]["usl_search_sources"][0]
            self.assertNotIn(self.project.name, source["label"])
            self.assertIn("Rose equatorium", source["excerpt"])
            row = self.service.with_context(qa_field_access_phase="hidden-project-name-home").search_records(
                "equatorium rose", categories=["tasks"])["groups"][0]["records"][0]
            self.assertEqual(row["kind"], "task_group")
            self.assertNotIn(self.project.name, row["title"])
            self.assertNotIn(self.project.name, row["context_label"])

    def test_native_domain_keeps_long_legacy_queries_for_related_descriptions(self):
        query = "q" * 2050
        self.project.description = "<p>" + query + "</p>"
        child = self._task()
        self._index()
        self.assertNotIn(child.id, self._ids(query))
        self.assertIn(child.id, self.Task.search([("usl_search_text", "not ilike", query)]).ids)

    def test_archived_source_found_on_home_still_opens_natively(self):
        self.project.description = "<p>Rose heliometer.</p>"
        child = self._task()
        self._index()
        self.project.active = False
        row, = self._home("heliometer rose")
        self.assertEqual((row["kind"], row["id"], row["count"]), ("task_group", self.project.id, 1))
        action = self.service.get_search_result_action("project.project", self.project.id,
            source_relation="project_tasks", source_record_id=self.project.id, source_query="heliometer rose")
        self.assertEqual(self._opened(action), child)

    def test_existing_activity_match_keeps_its_native_preview(self):
        self.project.description = "<p>Golden tachymeter.</p>"
        child = self._task()
        child.activity_schedule("mail.mail_activity_data_todo", user_id=self.actor.id,
            summary="Inspect golden tachymeter", note="Existing native task activity.")
        self._index()
        rows = self.service.search_records("golden tachymeter", categories=["tasks"])["groups"][0]["records"]
        row = next(row for row in rows if row["id"] == child.id)
        self.assertFalse(row["source"])
        self.assertIn("golden tachymeter", row["excerpt"])
        action = self.service.get_search_result_action("project.task", child.id)
        self.assertEqual((action["res_model"], action["res_id"]), ("project.task", child.id))
