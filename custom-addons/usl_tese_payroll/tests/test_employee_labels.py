"""Employees labels that upstream renamed before translating them."""

from lxml import etree

from odoo.tests import TransactionCase, tagged

ENGLISH = "Today's Work Location"
FRENCH = "Lieu de travail du jour"


@tagged("post_install", "-at_install", "usl_tese_payroll")
class TestEmployeeLabels(TransactionCase):
    def test_today_work_location_reads_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        search = self.env.ref("hr.view_employee_filter")
        listing = self.env.ref("hr.view_employee_tree")
        # Start where an upgrade leaves a French database when no catalogue
        # translates the term: its French is the English text. A database that
        # already holds the French would otherwise pass without the entry.
        for view in search | listing:
            view.update_field_translations("arch_db", {"fr_FR": {ENGLISH: ENGLISH}})
        # As a release update does: existing translations are kept.
        self.env["ir.module.module"]._load_module_terms(["usl_tese_payroll"], ["fr_FR"])

        views = self.env["hr.employee"].with_context(lang="fr_FR").get_views(
            [(search.id, "search"), (listing.id, "list")],
        )["views"]
        trees = {view_type: etree.fromstring(views[view_type]["arch"]) for view_type in ("search", "list")}
        group_by = trees["search"].xpath("//filter[@name='_search_today_location']")
        # hr's get_views points the work_location_name column at today's weekday field.
        day_field = self.env["hr.employee"]._get_current_day_location_field()
        column = trees["list"].xpath("//field[@name=$day_field]", day_field=day_field)
        self.assertEqual([node.get("string") for node in group_by], [FRENCH])
        self.assertEqual([node.get("string") for node in column], [FRENCH])
        for view_type, tree in trees.items():
            english = tree.xpath("//*[@* = $label or normalize-space(text()) = $label]", label=ENGLISH)
            self.assertFalse(english, view_type)
