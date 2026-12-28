"""A colleague who works in the projects they are invited to, and sees nothing else of the company.

Every employee can read many models: orders, products, contacts, taxes. Taking those rights away one
by one would leave the next module open, so this role starts from nothing and lists what it needs.
The record rules of the role then keep it to its own projects.
"""

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError
from odoo.fields import Command, Domain

CONTRIBUTOR = "usl_access_control.group_project_contributor"
OTHERS = f"!{CONTRIBUTOR}"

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
    "usl.project.milestone.create",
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
# Odoo writes these itself, on the activities, the favorites and the project tabs of this role. They tell nothing.
PLAIN = {"ir.actions.actions", "ir.actions.act_window", "ir.model"}
# What a message or an activity they see can be about.
DOCUMENTS = (
    "project.project", "project.task", "project.update", "project.milestone", "discuss.channel", "usl.knowledge.comment",
)
# Odoo adds people here with every right, and whoever is added becomes readable or is written to.
PEOPLE = {"discuss.channel.member": "partner_id", "mail.followers": "partner_id", "mail.message": "partner_ids"}
# The only other groups of the person that count: they say what the person is and what a page shows, and give no right.
KEPT = (
    "base.group_multi_company", "base.group_portal", "base.group_public", "mail.group_mail_notification_type_inbox",
    "usl_access_control.group_ai_agent",
)
MENUS = ("usl_home.menu_usl_home_root", "project.menu_main_pm", "usl_knowledge.menu_root")


def check_private(records, field, operation):
    # Odoo looks for the name of the groups in its message, and fails on a group that is left out.
    if field.groups == OTHERS and not records.has_field_access(field, operation):
        raise AccessError(records.env._("You can only see the name, the email and the phone of a contact."))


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
            if not field or not field.relational or field.comodel_name in PLAIN or (self.env.su and name != PEOPLE.get(self._name)):
                continue
            if isinstance(value, models.BaseModel):
                ids = value._ids
            elif field.type == "many2one":
                # The number may come alone, in a pair or in the values of a form: the field knows.
                ids = [field.convert_to_cache(value, self.browse(), validate=False)]
            else:
                ids = []
                for one in value or ():
                    if not isinstance(one, (list, tuple, dict)):
                        ids.append(one)
                    elif not isinstance(one, dict) and one[0] == Command.SET:
                        ids += one[2] or ()
                    elif not isinstance(one, dict) and one[0] in (Command.LINK, Command.UPDATE):
                        ids.append(one[1])
            if ids := [*self._usl_numbers(ids)]:
                yield name, self.env[field.comodel_name].sudo(False).browse(ids)

    def _usl_numbers(self, ids):
        """The numbers of the saved records among these, however they are written."""
        for id_ in ids:
            while isinstance(id_, api.NewId):
                id_ = id_.origin
            # A form gives such a name to a line that is not saved yet.
            if id_ and not (isinstance(id_, str) and id_.startswith("virtual_")):
                yield int(id_)

    def _usl_without_closed_links(self, vals):
        """Refuse a record this person cannot read. Leave out one of a model closed to them: Odoo proposed it."""
        closed = set()
        for name, linked in self._usl_links(vals):
            if linked._name not in READ:
                closed.add(name)
            else:
                # A form sends again what the record already had.
                self._usl_check_linked(linked - self._origin.sudo()[name])
        return {name: value for name, value in vals.items() if name not in closed and not self._usl_seen_empty(name, value)}

    def _usl_seen_empty(self, name, value):
        """Whether a form may send this link as empty because they see it so. Odoo then fills it as for anybody."""
        field = self._fields.get(name)
        return not value and not self.env.su and field and field.type == "many2one" and field.comodel_name not in READ | PLAIN

    def _usl_check_linked(self, linked):
        if self.env.su and linked._name == "res.partner":
            # Odoo adds the followers of the project to its tasks, also those of another company.
            linked = linked.filtered(lambda person: not person.sudo().usl_takes_part)
        linked.check_access("read")

    # Creating, writing and filling a form all go through these three.
    def _prepare_create_values(self, vals_list):
        if self._usl_is_contributor():
            defaults = {name: value for name, value in self.env.context.items() if name.startswith("default_")}
            kept = self._usl_without_closed_links({name.removeprefix("default_"): value for name, value in defaults.items()})
            closed = {name for name in defaults if name.removeprefix("default_") not in kept}
            if closed:
                self = self.with_context({name: value for name, value in self.env.context.items() if name not in closed})  # noqa: PLW0642
            vals_list = [self._usl_without_closed_links(vals) for vals in vals_list]
        return super()._prepare_create_values(vals_list)

    def _validate_fields(self, field_names, excluded_names=()):
        if self._usl_is_contributor():
            if isinstance(field_names, dict):
                # A write gives its values here, once they are set.
                for _name, linked in self._usl_links(field_names):
                    self._usl_check_linked(linked)
            else:
                field_names = set(field_names)
            if not self.env.su:
                self._usl_check_documents(set(field_names))
        return super()._validate_fields(field_names, excluded_names)

    def _usl_check_documents(self, names):
        """Refuse an activity or a file on a record this person cannot read: Odoo would show the name of that record."""
        for name, field in self._fields.items():
            if field.type != "many2one_reference":
                continue
            model = self._fields[field.model_field]
            if names.isdisjoint({name, model.name, *(path.partition(".")[0] for path in self.pool.field_depends[model])}):
                continue
            for one in self:
                if one[name] and one[model.name] in self.env:
                    self.env[one[model.name]].browse(one[name]).check_access("read")

    def _update_cache(self, values, validate=True):
        if self._usl_is_contributor():
            values = self._usl_without_closed_links(values)
        return super()._update_cache(values, validate)

    def _usl_closed(self, linked):
        """Those of these linked records that this person cannot read."""
        return linked.browse() if linked._name in PLAIN else linked - linked.sudo(False)._filtered_access("read")

    # Reading, saving and filling a form all give their values here.
    def _read_format(self, fnames, load="_classic_read"):
        """Leave out a link to a record that is closed to them, and what comes from this record."""
        rows = super()._read_format(fnames, load)
        if self.env.su or not rows or not self._usl_is_contributor():
            return rows
        records = self.sudo().browse(row["id"] for row in rows)
        for name in fnames:
            field = self._fields[name]
            link = name if field.type == "many2one" else not field.store and field.related and field.related.partition(".")[0]
            if not link or self._fields[link].type != "many2one":
                continue
            if closed := self._usl_closed(records[link]):
                for record, row in zip(records, rows):
                    if record[link] & closed:
                        row[name] = [] if field.type in ("one2many", "many2many") else False
        return rows

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        # What a view holds may depend on the models one can read. Do not give theirs to the others.
        return (*super()._get_view_cache_key(view_id, view_type, **options), self._usl_is_contributor())

    def _web_read_group_groupby_formatter(self, groupby_spec, values):
        formatter = super()._web_read_group_groupby_formatter(groupby_spec, values)
        linked = [value for value in values if isinstance(value, models.BaseModel) and value]
        if not linked or self.env.su or not self._usl_is_contributor():
            return formatter
        closed = set(self._usl_closed(linked[0].browse({value.id for value in linked}))._ids)

        def formatter_without_closed(value):
            shown, domain = formatter(value)
            return ((value.id, self.env._("No access")) if isinstance(value, models.BaseModel) and value.id in closed else shown), domain

        return formatter_without_closed

    def _usl_on_closed_documents(self, model_field):
        """Those in a form, not saved yet, that are on a record this person cannot read."""
        if not self._usl_is_contributor():
            return self.browse()
        return self.filtered(lambda one: (
            not one.id and one.res_id and one[model_field] in self.env
            and not self.env[one[model_field]].sudo(False).browse(one.res_id).has_access("read")
        ))

    def _usl_on_open_documents(self, model_field):
        """On no record, or on one this person can read."""
        return Domain.OR([Domain(model_field, "=", False), *(
            Domain(model_field, "=", model) & Domain("res_id", "in", self.env[model].with_context(active_test=False)._search([]))
            for model in DOCUMENTS if model in self.env
        )])

    # Who Odoo proposes to write to: no new contact, and nobody who has left the project.
    def _message_get_suggested_recipients_batch(self, reply_discussion=False, reply_message=None, no_create=True, **kwargs):
        if self._usl_is_contributor():
            no_create = True
            if reply_message and not reply_message.author_id.has_access("read"):
                reply_message = None
        return super()._message_get_suggested_recipients_batch(
            reply_discussion=reply_discussion, reply_message=reply_message, no_create=no_create, **kwargs,
        )

    def _sort_suggested_messages(self, messages):
        messages = super()._sort_suggested_messages(messages)
        if self._usl_is_contributor():
            authors = messages.author_id._filtered_access("read")
            return messages.filtered(lambda message: message.author_id <= authors)
        return messages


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

    def _web_push_get_partners_parameters(self, partner_ids):
        # A call rings here, and is no message.
        return super()._web_push_get_partners_parameters([*set(partner_ids) - self._usl_kept_out(partner_ids)])

    def _usl_who_can_read(self, recipients):
        """Do not send them what is said on a record that is closed to them, even when they follow it."""
        kept_out = self._usl_kept_out(one["id"] for one in recipients if one["id"])
        return [one for one in recipients if one["id"] not in kept_out]

    def _usl_kept_out(self, partner_ids):
        """Those of these partners whose users all have the role and cannot read this record."""
        partners = self.env["res.partner"].sudo().browse(partner_ids).filtered("user_ids") if self else ()
        return {partner.id for partner in partners if all(
            user.has_group(CONTRIBUTOR)
            and not self.with_user(user).with_context(allowed_company_ids=user.company_ids.ids).has_access("read")
            for user in partner.user_ids
        )}

    def _partner_find_from_emails_single(self, emails, *args, **kwargs):
        # An address typed at random must not give the name behind it.
        people = super()._partner_find_from_emails_single(emails, *args, **kwargs)
        return people.sudo(False)._filtered_access("read").with_env(people.env) if self._usl_is_contributor() else people


class ProjectProject(models.Model):
    _inherit = "project.project"

    def _compute_google_map_iframe(self):
        # The map is the address of the customer.
        if self._usl_is_contributor():
            self.google_map_iframe = False
        else:
            super()._compute_google_map_iframe()


class ProjectTask(models.Model):
    _inherit = "project.task"

    @api.model
    def get_unusual_days(self, date_from, date_to=None):
        # The calendar asks which days the company does not work. It gets the dates and nothing else.
        tasks = self.sudo() if self._usl_is_contributor() else self
        return super(ProjectTask, tasks).get_unusual_days(date_from, date_to)

    def write(self, vals):
        # The form sends back the sales order item that Odoo proposes.
        return super().write(self._usl_without_closed_links(vals) if self._usl_is_contributor() else vals)

    def copy(self, default=None):
        copies = super().copy(default)
        if self._usl_is_contributor():
            # This person does not see the order lines: Odoo gave the copies the one of the project.
            copied_from = dict(zip(self._ids, copies))
            if "child_ids" not in (default or {}):
                # Odoo copies the active sub-tasks only.
                copied_from |= self.with_context(active_test=True)._create_task_mapping(copies)[0]
            for original, copied in copied_from.items():
                if copied not in copies or "sale_line_id" not in (default or {}):
                    copied.sudo().with_context(tracking_disable=True).sale_line_id = self.sudo().browse(original).sale_line_id
        return copies

    def _inverse_partner_id(self):
        # Odoo takes the task off the order of the former customer, which this person cannot do themselves.
        tasks = self.sudo() if self._usl_is_contributor() else self
        super(ProjectTask, tasks)._inverse_partner_id()


class ProjectTaskRecurrence(models.Model):
    _inherit = "project.task.recurrence"

    @api.model
    def _create_next_occurrences_values(self, recurrence_by_task):
        vals_list = super()._create_next_occurrences_values(recurrence_by_task)
        if self._usl_is_contributor():
            # Odoo copies what this person reads. The next task keeps the links they do not see.
            for task, vals in zip(recurrence_by_task, vals_list):
                for name in self._get_recurring_fields_to_copy():
                    if task._fields[name].type == "many2one":
                        vals[name] = task.sudo()[name].id
        return vals_list


class ProjectMilestone(models.Model):
    _inherit = "project.milestone"

    @api.model
    def default_get(self, fields):
        # Odoo searches the orders for a line to propose.
        if self._usl_is_contributor():
            fields = [name for name in fields if name != "sale_line_id"]
        return super().default_get(fields)

    def copy(self, default=None):
        copies = super().copy(default)
        if self._usl_is_contributor() and "sale_line_id" not in (default or {}):
            for original, copied in zip(self.sudo(), copies.sudo()):
                # Odoo computes the share again when the line alone changes.
                copied.write({"sale_line_id": original.sale_line_id.id, "quantity_percentage": copied.quantity_percentage})
        return copies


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


class ResCompany(models.Model):
    _inherit = "res.company"

    @api.model
    def check_field_access(self, field, operation):
        check_private(self, field, operation)
        super().check_field_access(field, operation)


class ResUsers(models.Model):
    _inherit = "res.users"

    @api.depends("group_ids.all_implied_ids")
    def _compute_all_group_ids(self):
        """Every right comes from here: to models, records, fields, views and menus."""
        super()._compute_all_group_ids()
        named = self.env["res.groups"]._get_group_definitions()
        # An upgrade adds users to groups before it creates this one.
        if not (contributor := named.get_id(CONTRIBUTOR)):
            return
        role = {*self.env["res.groups"].browse(contributor).all_implied_ids._ids, *map(named.get_id, KEPT)}
        for user in self:
            if contributor in user.all_group_ids._origin._ids:
                user.all_group_ids = user.all_group_ids.filtered(lambda group: group._origin.id in role)

    def _get_group_ids(self):
        # Odoo keeps the answer for everybody, and this role may be the first to ask about somebody else.
        return super(ResUsers, self.sudo())._get_group_ids()

    @api.depends("group_ids")
    def _compute_role(self):
        """The form saves what it shows here: it must show the administrator who has the role as one."""
        super()._compute_role()
        administrator = self.env.ref("base.group_system")
        self.filtered(lambda user: administrator in user.group_ids.all_implied_ids._origin).role = "group_system"

    @api.model
    def check_field_access(self, field, operation):
        check_private(self, field, operation)
        super().check_field_access(field, operation)

    @api.model
    def sign_oca_request_user_count(self):
        # Every page asks. They sign from the link of an email, as somebody outside the company does.
        return [] if self._usl_is_contributor() else super().sign_oca_request_user_count()


class MailMessage(models.Model):
    _inherit = "mail.message"

    @api.model
    def _access_domain(self, operation):
        """Not what was said to them, or by them, on a record that is closed to them now."""
        domain = super()._access_domain(operation)
        return domain & self._usl_on_open_documents("model") if self._usl_is_contributor() and not self.env.su else domain

    def _compute_record_name(self):
        closed = self._usl_on_closed_documents("model")
        closed.record_name = False
        super(MailMessage, self - closed)._compute_record_name()

    def _compute_channel_id(self):
        closed = self._usl_on_closed_documents("model")
        closed.channel_id = False
        super(MailMessage, self - closed)._compute_channel_id()


class MailActivity(models.Model):
    _inherit = "mail.activity"

    @api.model
    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        return domain & self._usl_on_open_documents("res_model") if self._usl_is_contributor() and not self.env.su else domain

    def _compute_res_name(self):
        closed = self._usl_on_closed_documents("res_model")
        closed.res_name = False
        super(MailActivity, self - closed)._compute_res_name()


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

    # This role reaches somebody by their name, their email and their phone. The rest is private.
    city = fields.Char(groups=OTHERS)
    comment = fields.Html(groups=OTHERS)
    ref = fields.Char(groups=OTHERS)
    street = fields.Char(groups=OTHERS)
    street2 = fields.Char(groups=OTHERS)
    vat = fields.Char(groups=OTHERS)
    zip = fields.Char(groups=OTHERS)

    usl_takes_part = fields.Boolean(
        "Customer or follower of a project or a task that the current person can read", groups=fields.NO_ACCESS,
        compute="_compute_usl_takes_part", search="_search_usl_takes_part", compute_sudo=True,
    )

    @api.model
    def check_field_access(self, field, operation):
        check_private(self, field, operation)
        super().check_field_access(field, operation)

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        if view_type == "form" and self._usl_is_contributor():
            view_id = self.env.ref("usl_access_control.view_partner_contributor").id
        return super()._get_view(view_id, view_type, **options)

    def _compute_display_name(self):
        if not self._usl_is_contributor():
            super()._compute_display_name()
            return
        plain = self.with_context(show_address=False, show_vat=False)
        super(ResPartner, plain)._compute_display_name()
        for partner, named in zip(self, plain):
            partner.display_name = named.display_name

    @api.model
    def _search_display_name(self, operator, value):
        domain = super()._search_display_name(operator, value)
        if not self._usl_is_contributor() or self.env.su:
            return domain
        # Odoo also looks for a name in the references and the VAT numbers.
        nothing = Domain.TRUE if operator in Domain.NEGATIVE_OPERATORS else Domain.FALSE
        return Domain(domain).map_conditions(
            lambda condition: nothing if condition.field_expr in ("ref", "vat") else condition,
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
