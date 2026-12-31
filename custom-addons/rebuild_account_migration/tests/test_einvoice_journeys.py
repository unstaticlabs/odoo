from odoo.tests import tagged

from odoo.addons.usl_docs.tests.journey import JourneyCase

from .test_einvoice_reception import EinvoiceTestDataMixin

READINESS = "/odoo/action-rebuild_account_migration.action_rebuild_einvoice_readiness"


@tagged("post_install", "-at_install", "usl_docs_journey")
class TestEinvoiceJourneys(EinvoiceTestDataMixin, JourneyCase):
    """The how-to for the reception self-check, generated from the browser journey.

    The journey owns its synthetic company, so earlier work in the database's
    main company cannot change it. The provider is offline and nothing leaves
    the test database.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.main_company = cls.env.company
        cls.main_company_state = cls._company_state(cls.main_company)
        cls.company = cls.env["res.company"].create({"name": "E-Invoice Journey Company"})
        cls.env = cls.env(context={**cls.env.context, "allowed_company_ids": cls.company.ids})
        cls.company = cls.company.with_env(cls.env)
        cls.env["account.chart.template"].try_loading("generic_coa", company=cls.company, install_demo=False)
        cls._configure_company()

    @classmethod
    def _company_state(cls, company):
        """What the reception fixture and the self-check write on a company."""
        company.invalidate_recordset()
        journals = cls.env["account.journal"].search([("company_id", "=", company.id)])
        return company.read([
            "name", "vat", "company_registry", "peppol_endpoint", "peppol_purchase_journal_id",
            "account_journal_suspense_account_id", "rebuild_einvoice_environment",
            "rebuild_einvoice_test_status", "rebuild_einvoice_test_fingerprint",
        ]), journals.ids

    def test_run_the_electronic_invoice_reception_self_check(self):
        self.run_journey("usl_einvoice_manager_reception", READINESS, login=self.manager.login)
        self.assertEqual(self.company.rebuild_einvoice_test_status, "passed")
        self.assertTrue(self.company.rebuild_einvoice_test_current)
        self.assertFalse(self.company.rebuild_einvoice_test_reception_id)
        self.assertEqual(self._company_state(self.main_company), self.main_company_state)

    def test_run_the_electronic_invoice_reception_self_check_in_french(self):
        self.journey_language = "fr"
        self.test_run_the_electronic_invoice_reception_self_check()
