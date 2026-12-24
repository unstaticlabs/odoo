"""A colleague who works in the projects they are invited to, and sees nothing else of the company.

Every employee can read many models: orders, products, contacts, taxes. Taking those rights away one
by one would leave the next module open, so this role starts from nothing and lists what it needs.
The record rules of the role then keep it to its own projects.
"""

from odoo import api, fields, models, tools
from odoo.fields import Command, Domain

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
    "res.partner",
    "res.users",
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
    "project.collaborator",
    "project.project",
    "project.project.stage",
    "project.role",
    "project.task.burndown.chart.report",
    "report.project.task.user",
    "res.company",
    "res.country",
    "res.device",
    "res.lang",
    "res.role",
    "res.session",
    "usl.knowledge.record",
}
# Odoo writes these itself, on the activities and the favorites of this role. They tell nothing.
PLAIN = {"ir.actions.actions", "ir.model"}
# Odoo adds people here with every right, and whoever is added becomes readable or is written to.
PEOPLE = {"discuss.channel.member": "partner_id", "mail.followers": "partner_id", "mail.message": "partner_ids"}
MENUS = ("usl_home.menu_usl_home_root", "project.menu_main_pm", "usl_knowledge.menu_root")


class Base(models.AbstractModel):
    _inherit = "base"

    @api.model
    def _usl_is_contributor(self):
        return bool(self.env.uid) and self.env.user.has_group(CONTRIBUTOR)

    def _usl_links(self, vals):
        """Each field of these values that links to records, with these records.

        Odoo shows the name behind a link without checking it, and lets who follows a record see it.
        A number would be enough to read the name of any contact, or to open their whole card.
        """
        for name, value in vals.items():
            field = self._fields.get(name)
            if not value or not field or not field.relational or field.comodel_name in PLAIN or (self.env.su and name != PEOPLE.get(self._name)):
                continue
            ids = []
            if isinstance(value, models.BaseModel):
                ids = value.ids
            elif field.type == "many2one":
                ids = [value[0] if isinstance(value, (list, tuple)) else value]
            else:
                for one in value:
                    if isinstance(one, int):
                        ids.append(one)
                    elif not isinstance(one, dict):
                        ids += one[2] if one[0] == Command.SET else [one[1]] if one[0] in (Command.LINK, Command.UPDATE) else []
            linked = self.env[field.comodel_name].sudo(False).browse(id_ for id_ in ids if isinstance(id_, int))
            if linked:
                yield name, linked

    def _usl_without_closed_links(self, vals):
        """Refuse a record this person cannot read. Leave out one of a model closed to them: Odoo proposed it."""
        closed = set()
        for name, linked in self._usl_links(vals):
            if linked._name not in READ:
                closed.add(name)
            else:
                # A form sends again what the record already had.
                (linked - self._origin.sudo()[name]).check_access("read")
        return {name: value for name, value in vals.items() if name not in closed}

    # Creating, writing and filling a form all go through these three.
    def _prepare_create_values(self, vals_list):
        if self._usl_is_contributor():
            given = {key.removeprefix("default_"): value for key, value in self.env.context.items() if key.startswith("default_")}
            self._usl_without_closed_links(given)
            vals_list = [self._usl_without_closed_links(vals) for vals in vals_list]
        return super()._prepare_create_values(vals_list)

    def _validate_fields(self, field_names, excluded_names=()):
        # A write gives its values here, once they are set.
        if isinstance(field_names, dict) and self._usl_is_contributor():
            for _name, linked in self._usl_links(field_names):
                linked.check_access("read")
        return super()._validate_fields(field_names, excluded_names)

    def _update_cache(self, values, validate=True):
        if self._usl_is_contributor():
            values = self._usl_without_closed_links(values)
        return super()._update_cache(values, validate)


class IrModelAccess(models.Model):
    _inherit = "ir.model.access"

    @tools.ormcache("self.env.uid", "mode")
    def _get_allowed_models(self, mode="read"):
        allowed = super()._get_allowed_models(mode)
        if self._usl_is_contributor():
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
        if self._usl_is_contributor():
            roots = [menu.id for menu in (self.env.ref(name, raise_if_not_found=False) for name in MENUS) if menu]
            visible = frozenset(visible) & set(self.sudo().search([("id", "child_of", roots)])._ids)
        return visible


class DiscussChannel(models.Model):
    _inherit = "discuss.channel"

    def _notify_get_recipients(self, message, msg_vals=False, **kwargs):
        # Channels find who to notify without asking the thread.
        return self._usl_who_can_read(super()._notify_get_recipients(message, msg_vals=msg_vals, **kwargs))

    def _subscribe_users_automatically_get_members(self):
        """Do not send them what is said in the channels of the whole company."""
        members = super()._subscribe_users_automatically_get_members()
        # An upgrade adds users to groups before it creates this one.
        if not (contributor := self.env.ref(CONTRIBUTOR, raise_if_not_found=False)):
            return members
        contributors = set(contributor.all_user_ids.partner_id.ids)
        return {channel: [partner for partner in partners if partner not in contributors] for channel, partners in members.items()}


class MailThread(models.AbstractModel):
    _inherit = "mail.thread"

    def _notify_get_recipients(self, message, msg_vals=False, **kwargs):
        return self._usl_who_can_read(super()._notify_get_recipients(message, msg_vals=msg_vals, **kwargs))

    def _usl_who_can_read(self, recipients):
        """Do not send them what is said on a record that is closed to them, even when they follow it."""
        if not self:
            return recipients
        users = self.env["res.users"].sudo().browse(one["uid"] for one in recipients if one.get("uid"))
        kept_out = {
            user.id for user in users
            if user.has_group(CONTRIBUTOR)
            and not self.with_user(user).with_context(allowed_company_ids=user.company_ids.ids).has_access("read")
        }
        return [one for one in recipients if one.get("uid") not in kept_out]

    def _partner_find_from_emails_single(self, emails, *args, **kwargs):
        # An address typed at random must not give the name behind it.
        people = super()._partner_find_from_emails_single(emails, *args, **kwargs)
        return people._filtered_access("read") if self._usl_is_contributor() else people


class ProjectTask(models.Model):
    _inherit = "project.task"

    def write(self, vals):
        # The form sends back the sales order item that Odoo proposes.
        return super().write(self._usl_without_closed_links(vals) if self._usl_is_contributor() else vals)


class PortalMixin(models.AbstractModel):
    _inherit = "portal.mixin"

    def get_portal_url(self, *args, **kwargs):
        # The address holds a token that opens the record to whoever has it.
        if self._usl_is_contributor():
            self.sudo(False).check_access("read")
        return super().get_portal_url(*args, **kwargs)


class KpiProvider(models.AbstractModel):
    _inherit = "kpi.provider"

    @api.model
    def get_account_kpi_summary(self):
        return [] if self._usl_is_contributor() else super().get_account_kpi_summary()


class HrEmployee(models.Model):
    _inherit = "hr.employee"

    def get_formview_action(self, access_uid=None):
        # The card of a colleague leads to their contact, which has no employee record behind it.
        if self._usl_is_contributor():
            return self.sudo().user_partner_id.sudo(False).get_formview_action(access_uid=access_uid)
        return super().get_formview_action(access_uid=access_uid)


class ResUsers(models.Model):
    _inherit = "res.users"

    @api.model
    def sign_oca_request_user_count(self):
        # Every page asks. They sign from the link of an email, as somebody outside the company does.
        return [] if self._usl_is_contributor() else super().sign_oca_request_user_count()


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
        "Customer or follower of a project or a task that the current person can read", groups=fields.NO_ACCESS,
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
        found = [
            self.env["mail.followers"].sudo()._search([("usl_can_read_followed", "=", True)]),
            *(self.env[model].sudo(False)._search([("partner_id", "!=", False)]) for model in ("project.project", "project.task")),
        ]
        people = Domain.OR(Domain("id", "in", query.subselect(query.table.partner_id)) for query in found)
        return people if True in value else ~people
