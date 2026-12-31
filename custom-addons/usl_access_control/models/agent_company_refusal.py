"""Say which record and which company make an Agent's read refused."""

from odoo import api, models
from odoo.exceptions import AccessError


class Base(models.AbstractModel):
    _inherit = "base"

    @api.model
    def _usl_agent_call_companies(self, agent):
        """The ids of the companies this call may use, as in ``_access_domain``."""
        return (
            set(self.env.context.get("allowed_company_ids") or agent.company_ids.ids)
            & set(agent.company_ids.ids)
            & set(agent.owner_id.company_ids.ids)
        )

    def _usl_agent_company_refusal(self):
        """Explain a read of ``self`` that the companies of the call refuse.

        Return the explanation and the records it covers. The caller already
        knows the ids it sent, so those are always given. A name and a company
        are given only when the Agent can read them with all its own companies:
        a refusal must not tell more than a permitted call. The owner may read
        more than the Agent, so the owner's access is not enough.
        """
        nothing = "", self.browse()
        agent = self._usl_managed_agent()
        if not agent or not agent._allows_model_operation(self._name, "read"):
            return nothing
        call_ids = self._usl_agent_call_companies(agent)
        if not call_ids:
            return nothing
        agent_ids = set(agent.company_ids.ids) & set(agent.owner_id.company_ids.ids)
        records = self.sudo().with_context(active_test=False)

        def inside(company_ids):
            domain = self._usl_agent_company_ceiling(company_ids)
            return self.browse(records.filtered_domain(domain).ids)

        # A record that passes the company test has another reason for refusal.
        outside = self - inside(agent_ids)
        other_call = (inside(agent_ids) - inside(call_ids)).with_context(
            allowed_company_ids=sorted(agent_ids),
        )._filtered_access("read").with_env(self.env)
        refused = other_call | outside
        if not refused:
            return nothing

        Company = self.env["res.company"].sudo()
        call_names = ", ".join(Company.browse(sorted(call_ids)).mapped("name"))
        lines = [self.env._(
            "This call is refused because of its companies. It uses: %(companies)s.",
            companies=call_names,
        )]
        limit = 6
        for record in refused[:limit]:
            if record in other_call:
                names = ", ".join(
                    company.name
                    for company in Company.browse(sorted(agent_ids - call_ids))
                    if record in inside({company.id})
                )
                lines.append(self.env._(
                    "- %(name)s (%(model)s, ID %(id)s) belongs to a company that this "
                    "Agent may use, but that this call does not include: %(companies)s. "
                    "Add this company to the call.",
                    name=record.sudo().display_name,
                    model=self._name,
                    id=record.id,
                    companies=names,
                ))
            else:
                lines.append(self.env._(
                    "- The record with ID %(id)s (%(model)s) belongs to no company that this "
                    "Agent may use. The owner of the Agent or an administrator can add a company "
                    "to the Agent, if the owner has access to it.",
                    model=self._name,
                    id=record.id,
                ))
        if len(refused) > limit:
            lines.append(self.env._("- %(count)s more", count=len(refused) - limit))
        lines.append(self.env._(
            "You can also select a person or a contact who belongs to: %(companies)s.",
            companies=call_names,
        ))
        # The checks above read the records with elevated access.
        refused.invalidate_recordset()
        return "\n".join(lines), refused

    def _make_access_error_message(self, operation, domain):
        # A refused assignment is a refused read of the user or the contact.
        if operation != "read" or self._name not in ("res.partner", "res.users"):
            return super()._make_access_error_message(operation, domain)
        explanation, explained = self._usl_agent_company_refusal()
        if not explained:
            return super()._make_access_error_message(operation, domain)
        others = self - explained
        if others:
            native = super(Base, others)._make_access_error_message(operation, domain)
            explanation = f"{explanation}\n\n{native}"
        return AccessError(explanation)
