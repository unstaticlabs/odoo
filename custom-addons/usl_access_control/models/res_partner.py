from odoo import api, models
from odoo.fields import Domain


class ResPartner(models.Model):
    _inherit = "res.partner"

    @api.model
    def _usl_agent_company_ceiling(self, allowed_companies):
        # A user's contact keeps a default company, which is not where the user
        # belongs. An Agent scoped to one company must still read the contact of
        # a user who belongs to it, or it cannot assign that user: the
        # assignment message lists the contact. This is the membership test
        # res.users has used since the same rule was applied there; a contact
        # without a user keeps the company test.
        return Domain.OR([
            super()._usl_agent_company_ceiling(allowed_companies),
            Domain("user_ids.company_ids", "in", sorted(allowed_companies)),
        ])
