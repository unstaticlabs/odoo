"""A colleague who works in the projects they are invited to, and sees nothing else of the company.

Every employee can read many models: orders, products, contacts, taxes. Taking those rights away one
by one would leave the next module open, so this role starts from nothing and lists what it needs.
The record rules of the role then keep it to its own projects.
"""

from odoo import api, fields, models, tools
from odoo.fields import Domain

CONTRIBUTOR = "usl_access_control.group_project_contributor"

# What this role changes, on top of reading it.
WORK = frozenset({
    # How they sign in.
    "auth.passkey.key",
    "auth.passkey.key.create",
    "auth_totp.device",
    "auth_totp.wizard",
    "change.password.own",
    "res.users.identitycheck",
    # What they work on.
    "discuss.channel",
    "discuss.channel.member",
    "ir.attachment",
    "ir.filters",
    "mail.activity",
    "mail.activity.schedule",
    "mail.activity.todo.create",
    "mail.compose.message",
    "mail.followers.edit",
    "mail.message",
    "mail.notification",
    "mail.scheduled.message",
    "project.milestone",
    "project.tags",
    "project.task",
    "project.task.recurrence",
    "project.task.stage.personal",
    "project.task.type",
    "project.update",
    "res.users.settings",
    "res.users.settings.embedded.action",
    "usl.home.favorite",
    "usl.knowledge.canvas",
    "usl.knowledge.comment",
})
READ = WORK | {
    "hr.department",
    "ir.actions.act_window",
    "ir.embedded.actions",
    "ir.ui.menu",
    "mail.activity.type",
    "mail.alias.domain",
    "mail.canned.response",
    "mail.followers",
    "mail.message.subtype",
    "mail.template",
    "project.project",
    "project.project.stage",
    "project.role",
    "project.task.burndown.chart.report",
    "report.project.task.user",
    "res.company",
    "res.country",
    "res.device",
    "res.lang",
    "res.partner",
    "res.role",
    "res.session",
    "res.users",
    "usl.knowledge.record",
}
MENUS = ("usl_home.menu_usl_home_root", "project.menu_main_pm", "usl_knowledge.menu_root")


class IrModelAccess(models.Model):
    _inherit = "ir.model.access"

    @tools.ormcache("self.env.uid", "mode")
    def _get_allowed_models(self, mode="read"):
        allowed = super()._get_allowed_models(mode)
        if self.env.user.has_group(CONTRIBUTOR):
            allowed &= READ if mode == "read" else WORK
        return allowed


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def session_info(self):
        contributor = self.env.user._is_internal() and self.env.user.has_group(CONTRIBUTOR)
        return {**super().session_info(), "usl_project_contributor": contributor}


class IrUiMenu(models.Model):
    _inherit = "ir.ui.menu"

    @api.model
    @tools.ormcache("self.env.uid", "debug")
    def _visible_menu_ids(self, debug=False):
        visible = super()._visible_menu_ids(debug)
        if self.env.user.has_group(CONTRIBUTOR):
            roots = [menu.id for menu in (self.env.ref(name, raise_if_not_found=False) for name in MENUS) if menu]
            visible = frozenset(visible) & set(self.sudo().search([("id", "child_of", roots)])._ids)
        return visible


class DiscussChannel(models.Model):
    _inherit = "discuss.channel"

    def _subscribe_users_automatically_get_members(self):
        """Do not send them what is said in the channels of the whole company."""
        contributors = self.env.ref(CONTRIBUTOR).all_user_ids.partner_id
        return {
            channel: [partner for partner in partners if partner not in contributors._ids]
            for channel, partners in super()._subscribe_users_automatically_get_members().items()
        }


class HrEmployee(models.Model):
    _inherit = "hr.employee"

    def get_formview_action(self, access_uid=None):
        # The card of a colleague leads to their contact, which has no employee record behind it.
        if self.env.user.has_group(CONTRIBUTOR):
            return self.sudo().user_partner_id.sudo(False).get_formview_action(access_uid=access_uid)
        return super().get_formview_action(access_uid=access_uid)


class ResUsers(models.Model):
    _inherit = "res.users"

    @api.model
    def sign_oca_request_user_count(self):
        # Every page asks. They sign from the link of an email, as somebody outside the company does.
        return [] if self.env.user.has_group(CONTRIBUTOR) else super().sign_oca_request_user_count()


class MailFollowers(models.Model):
    _inherit = "mail.followers"

    usl_can_read_followed = fields.Boolean(
        "On a project or a task this person can read", groups=fields.NO_ACCESS,
        compute="_compute_usl_can_read_followed", search="_search_usl_can_read_followed", compute_sudo=True,
    )

    @api.depends_context("uid")
    def _compute_usl_can_read_followed(self):
        found = self.search([("id", "in", self.ids), ("usl_can_read_followed", "=", True)])
        for follower in self:
            follower.usl_can_read_followed = follower in found

    @api.model
    def _search_usl_can_read_followed(self, operator, value):
        if operator != "in":
            return NotImplemented
        followed = Domain.OR(
            Domain("res_model", "=", model) & Domain("res_id", "in", self.env[model].sudo(False)._search([]))
            for model in ("project.project", "project.task", "project.update")
        )
        return followed if True in value else ~followed


class ResPartner(models.Model):
    _inherit = "res.partner"

    usl_takes_part = fields.Boolean(
        "Follows a project or a task that the current person can read", groups=fields.NO_ACCESS,
        compute="_compute_usl_takes_part", search="_search_usl_takes_part", compute_sudo=True,
    )

    @api.depends_context("uid")
    def _compute_usl_takes_part(self):
        found = self.search([("id", "in", self.ids), ("usl_takes_part", "=", True)])
        for partner in self:
            partner.usl_takes_part = partner in found

    @api.model
    def _search_usl_takes_part(self, operator, value):
        if operator != "in":
            return NotImplemented
        followers = self.env["mail.followers"].sudo()._search([("usl_can_read_followed", "=", True)])
        return Domain("id", "in" if True in value else "not in", followers.subselect("partner_id"))
