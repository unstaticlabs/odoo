"""A list opened on a fresh page reads the grouping of its URL as a graph or a pivot does.

The core search loads the property definitions before it reads a grouping by a property, for every
view. A fresh list does not load the bundle of the graph and the pivot, so the checks of a grouping
by a property must load with every view. A unit test cannot show this: its bundle loads them all.
"""

import json
from urllib.parse import quote

from odoo import Command
from odoo.tests import HttpCase, new_test_user, tagged

CHECK = """
(async () => {
    const { outcome, property } = %s;
    const view = ".o_list_view .o_list_table";
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const texts = (selector) =>
        [...document.querySelectorAll(selector)].map((node) => node.textContent.trim());
    for (let i = 0; i < 300 && !document.querySelector(view); i++) {
        await sleep(50);
    }
    await sleep(500);
    const search = document.querySelector(".o_control_panel_navigation .fa-search");
    if (!document.querySelector(".o_searchview") && search) {
        search.click(); // a phone shows the facets once its search bar is open
        await sleep(500);
    }
    const groupBy = new URLSearchParams(location.search).get("groupBy");
    const actual = {
        opened: Boolean(document.querySelector(view)),
        facets: texts(".o_searchview_facet .o_facet_values"),
        groups: texts(".o_group_header .o_group_name"),
        groupBy: groupBy && JSON.parse(groupBy),
    };
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    // Grouped as the URL asks; or the default view of the action, with its default filter
    // and nothing of the property, as for an unknown field.
    const passed =
        actual.opened &&
        (outcome === "grouped"
            ? same(actual.facets, ["Due: Month"]) &&
              actual.groups[0] === "March 2019" &&
              same(actual.groupBy, [property + ":month"])
            : actual.facets.includes("Open") &&
              !actual.facets.some((facet) => facet.startsWith("Due")) &&
              !JSON.stringify(actual.groupBy || []).includes(property.split(".")[0]));
    if (passed) {
        console.log("test successful");
    } else {
        console.error(outcome + " expected, got " + JSON.stringify(actual));
    }
})();
"""

PROPERTIES = "task_properties"
DUE = f"{PROPERTIES}.link_due"
LABEL = f"{PROPERTIES}.link_label"
NOTE = f"{PROPERTIES}.link_note_html"

# Grouped as the URL asks, or the default view of the action with the shared-filter fallback.
CASES = [
    ("a valid interval", [f"{DUE}:month"], "grouped"),
    ("an interval that does not exist", [f"{DUE}:fortnight"], "default"),
    ("a date property without interval", [DUE], "grouped"),
    ("an interval on a property that is not a date", [f"{LABEL}:month"], "default"),
    ("a property that the search offers no group for", [NOTE], "default"),
]


class UrlGroupByListCase:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(
            cls.env, login="link_reader", groups="base.group_user,project.group_project_user"
        )
        project = cls.env["project.project"].create({
            "name": "Link plan",
            "privacy_visibility": "employees",
            "task_properties_definition": [
                {"name": "link_due", "string": "Due", "type": "date"},
                {"name": "link_label", "string": "Label", "type": "char"},
                {"name": "link_note_html", "string": "Note", "type": "html"},
            ],
        })
        # Only a list: a phone opens the kanban of an action that has one, whatever the URL asks.
        cls.action = cls.env["ir.actions.act_window"].create({
            "name": "Link tasks",
            "res_model": "project.task",
            "view_mode": "list,form",
            "context": "{'search_default_open_tasks': 1}",
        })
        cls.env["project.task"].create({
            "name": "Link task",
            "project_id": project.id,
            "user_ids": [Command.set(cls.user.ids)],
            "task_properties": [
                {"name": "link_due", "value": "2019-03-12"},
                {"name": "link_label", "value": "alpha"},
            ],
        })

    def _check_cases(self):
        for label, group_by, outcome in CASES:
            with self.subTest(label):
                url = f"/odoo/action-{self.action.id}?groupBy={quote(json.dumps(group_by))}"
                spec = {"outcome": outcome, "property": DUE}
                self.browser_js(url, CHECK % json.dumps(spec), login="link_reader", timeout=90)


@tagged("post_install", "-at_install", "usl_url_group_by_ui")
class TestUrlGroupByListDesktop(UrlGroupByListCase, HttpCase):
    def test_list_link_grouped_by_a_property(self):
        self._check_cases()


@tagged("post_install", "-at_install", "usl_url_group_by_ui")
class TestUrlGroupByListMobile(UrlGroupByListCase, HttpCase):
    browser_size = "390x844"
    touch_enabled = True

    def test_list_link_grouped_by_a_property(self):
        self._check_cases()
