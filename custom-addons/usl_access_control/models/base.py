import json
import logging
import uuid

from lxml import etree

from odoo import SUPERUSER_ID, api, models
from odoo.exceptions import AccessError
from odoo.fields import Domain

from ..exceptions import AgentPolicyAccessError
from .action_policy import (
    ActionPolicyConfigurationError,
    load_action_policy,
    load_agent_readonly_policy,
)
from .agent_policy_tokens import (
    get_agent_operation_scope,
    has_agent_collaboration_token,
)
from .agent_secrets import is_agent_secret_field
from .api_doc_scope import api_doc_index_lookup

_logger = logging.getLogger(__name__)

_AGENT_AUDIT_EXCLUDED_MODELS = frozenset(
    {
        "bus.bus",
        "ir.logging",
        "mail.mail",
        "mail.notification",
        "usl.audit.event",
    },
)

_AGENT_GOVERNED_SIDE_EFFECT_MODELS = frozenset(
    {
        "bus.bus",
        "mail.activity",
        "mail.followers",
        "mail.mail",
        "mail.notification",
    },
)

_SENSITIVE_MARKERS = (
    "api_key",
    "credential",
    "password",
    "private_key",
    "secret",
    "token",
)

_AGENT_HIDDEN_MODELS = frozenset(
    {
        "res.users.apikeys",
        "res.users.apikeys.description",
        "usl.agent",
        "usl.agent.credential",
        "usl.agent.key.wizard",
        "usl.agent.transfer.wizard",
        "ir.config_parameter",
    },
)

_AGENT_IDENTITY_MUTATION_MODELS = frozenset(
    {
        "auth.oauth.provider",
        "auth.passkey.key",
        "ir.model.access",
        "ir.rule",
        "res.groups",
        "res.groups.privilege",
        "res.users",
        "res.users.apikeys",
        "res.users.identitycheck",
        "usl.agent",
        "usl.agent.credential",
        "usl.oidc.identity",
    },
)


class Base(models.AbstractModel):
    _inherit = "base"

    @api.model
    def _usl_managed_agent(self):
        if self.env.uid == SUPERUSER_ID or not self._usl_actor_is_agent():
            return self.env["usl.agent"]
        return api_doc_index_lookup(
            ("managed_agent", self.env.uid),
            lambda: self.env["usl.agent"].sudo().with_context(active_test=False).search(
                [("user_id", "=", self.env.uid)],
                limit=1,
            ),
        )

    @api.model
    def _api_doc_access(self):
        access = super()._api_doc_access()
        agent = self._usl_managed_agent()
        if not agent:
            return access
        return {
            operation: bool(access[operation] and agent._api_method_access(self._name, operation))
            for operation in access
        }

    @api.model
    def _api_doc_public_method_allowed(self, method_name):
        if not super()._api_doc_public_method_allowed(method_name):
            return False
        agent = self._usl_managed_agent()
        return not agent or bool(agent._api_method_access(self._name, method_name))

    @api.model
    def _api_doc_cache_vary(self):
        vary = super()._api_doc_cache_vary()
        agent = self._usl_managed_agent()
        if not agent:
            return vary
        try:
            policy_digest = load_agent_readonly_policy().policy_digest
        except ActionPolicyConfigurationError:
            policy_digest = "invalid"
        return (*vary, {
            "agent_policy": policy_digest,
            "read_only_group_ids": sorted(agent.read_only_group_ids.ids),
            "company_ids": sorted(
                set(agent.company_ids.ids) & set(agent.owner_id.company_ids.ids),
            ),
        })

    @api.model
    def _usl_agent_operation_scope(self, agent=None):
        agent = agent or self._usl_managed_agent()
        if not agent:
            return None
        return get_agent_operation_scope(
            self.env.context,
            agent_user_id=agent.user_id.id,
        )

    @api.model
    def _usl_scoped_agent_sudo(self, agent=None):
        return bool(self.env.su and self._usl_agent_operation_scope(agent))

    @api.model
    def _access_domain(self, operation):
        agent = self._usl_managed_agent()
        if not agent:
            return super()._access_domain(operation)
        if self._name in _AGENT_HIDDEN_MODELS:
            return Domain.FALSE
        if self._usl_scoped_agent_sudo(agent):
            return super()._access_domain(operation)
        if agent.owner_id.has_group("usl_access_control.group_project_contributor"):
            # This role has no Agent. One made for them, or before they got it, reaches nothing.
            return Domain.FALSE
        if (
            operation != "read"
            and not agent._allows_model_operation(self._name, operation)
            and not has_agent_collaboration_token(self.env.context)
            and not self._usl_agent_ephemeral_effect_allowed(operation)
        ):
            return Domain.FALSE
        if operation == "read" and not agent._allows_model_operation(self._name, "read"):
            return Domain.FALSE
        owner_context = dict(self.env.context)
        requested_companies = set(owner_context.get("allowed_company_ids") or agent.company_ids.ids)
        allowed_companies = (
            requested_companies
            & set(agent.company_ids.ids)
            & set(agent.owner_id.company_ids.ids)
        )
        if not allowed_companies:
            return Domain.FALSE
        owner_context["allowed_company_ids"] = list(allowed_companies)
        owner_env = self.env(user=agent.owner_id, context=owner_context)
        owner_model = self.with_env(owner_env)
        native_relationship = self._name in {"ir.attachment", "mail.message"}
        if native_relationship:
            # Creator/author/recipient rules use the acting identity. Linked
            # business-record checks recurse through the owner's delegation.
            if self._name not in owner_env["ir.model.access"]._get_allowed_models(operation):
                return Domain.FALSE
            owner_domain = super()._access_domain(operation)
        else:
            owner_domain = owner_model._access_domain(operation)
        if not native_relationship and not owner_domain.is_true() and not owner_domain.is_false():
            # Match native rule evaluation: sudo compiles rules without changing
            # their actor UID. Field search methods must retain the owner's UID.
            owner_rule_model = owner_model.sudo().with_context(active_test=False)
            # Native empty-record has_access resolves these dynamic operators
            # before deciding model access. Preserve FALSE before wrapping.
            owner_rule_domain = owner_domain.map_conditions(
                lambda condition: condition.optimize_dynamic(owner_rule_model)
                if condition.operator == "access" else condition,
            )
            if owner_rule_domain.is_false():
                return self._usl_agent_union_domain(operation, Domain.FALSE, allowed_companies)

            def optimize_owner_rule(_domain, evaluation_model):
                # Defer full expansion: native mail rules need the actual caller
                # search domain to bound their work. Caller predicates keep
                # their original identity; only this owner rule is rebound.
                return owner_rule_domain.optimize_full(
                    owner_rule_model,
                    search_domain=evaluation_model.env.context.get("search_domain"),
                )

            def owner_has_access(record):
                # Filtering/write checks use native operation-specific owner
                # access, rather than Domain.custom's default read query.
                return record.with_env(owner_env).has_access(operation)

            owner_domain = Domain.custom(
                optimize=optimize_owner_rule, predicate=owner_has_access,
            )
        # Business records use the owner's personal follower/assignment rules;
        # shared records retain their native acting-identity relationships.
        # Both remain within the owner's current company and model access.
        owner_domain = Domain.AND([
            owner_domain, self._usl_agent_company_ceiling(allowed_companies),
        ])
        if native_relationship:
            return owner_domain
        return self._usl_agent_union_domain(operation, owner_domain, allowed_companies)

    @api.model
    def _usl_agent_company_ceiling(self, allowed_companies):
        """The records of the allowed companies, as a domain; true without a company."""
        if "company_id" not in self._fields:
            return Domain.TRUE
        return Domain([
            "|",
            ("company_id", "=", False),
            ("company_id", "in", sorted(allowed_companies)),
        ])

    @api.model
    def _usl_agent_union_domain(self, operation, delegated_domain, allowed_companies):
        """Add what the Agent may reach itself to what its owner delegates.

        An Agent sees every record its owner can see, within the delegated
        applications and companies, and also every record shared with the
        Agent's own identity, for example a project it follows. Both sets stay
        within the same companies: native rules such as the internal-user
        partner rule ignore company, so the ceiling is applied here too.
        """
        own_model = self.with_context(allowed_company_ids=sorted(allowed_companies))
        own_domain = super(Base, own_model)._access_domain(operation)
        own_domain = Domain.AND([
            own_domain, self._usl_agent_company_ceiling(allowed_companies),
        ])
        return Domain.OR([delegated_domain, own_domain])

    @api.model
    def _has_field_access(self, field, operation):
        if not super()._has_field_access(field, operation):
            return False
        agent = self._usl_managed_agent()
        if not agent:
            return True
        if self._usl_scoped_agent_sudo(agent):
            return True
        owner_context = dict(self.env.context)
        requested_companies = set(
            owner_context.get("allowed_company_ids") or agent.company_ids.ids,
        )
        allowed_companies = (
            requested_companies
            & set(agent.company_ids.ids)
            & set(agent.owner_id.company_ids.ids)
        )
        if not allowed_companies:
            return False
        owner_context["allowed_company_ids"] = list(allowed_companies)
        owner_env = self.env(user=agent.owner_id, context=owner_context)
        return self.with_env(owner_env)._has_field_access(field, operation)

    @api.model
    def _usl_agent_ephemeral_effect_allowed(self, operation):
        """Cooperative native technical effects; business models grant none."""
        return False

    @api.model
    def _usl_reject_readonly_agent_mutation(self, operation):
        operation_labels = {
            "create": self.env._("create"),
            "write": self.env._("modify"),
            "unlink": self.env._("delete"),
        }
        agent = self._usl_managed_agent()
        scoped_sudo = self._usl_scoped_agent_sudo(agent)
        if (
            agent
            and (
                self.env.su
                or self._name in _AGENT_GOVERNED_SIDE_EFFECT_MODELS
                or not agent._allows_model_operation(self._name, operation)
            )
            and not has_agent_collaboration_token(self.env.context)
            and not scoped_sudo
            and not self._usl_agent_ephemeral_effect_allowed(operation)
        ):
            scope = self._usl_agent_operation_scope(agent)
            _logger.warning(
                "Agent policy denied mutation root=%s.%s access=%s "
                "target=%s operation=%s scoped=%s sudo=%s",
                scope.root_model if scope else "-",
                scope.root_method if scope else "-",
                scope.access if scope else "-",
                self._name,
                operation,
                bool(scope),
                self.env.su,
            )
            raise AgentPolicyAccessError(
                self.env._(
                    "This Agent has no read/write access for %(model)s and cannot %(operation)s records.",
                    model=self._name,
                    operation=operation_labels.get(operation, operation),
                ),
                "agent_read_only_action_denied",
            )

    @api.model
    def _usl_reject_agent_identity_mutation(self, operation):
        if self._name in _AGENT_IDENTITY_MUTATION_MODELS and self._usl_managed_agent():
            raise AgentPolicyAccessError(
                self.env._(
                    "Agents cannot %(operation)s identities, access rights, Agents, or credentials.",
                    operation=operation,
                ),
                "approval_required",
            )

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        result = super().fields_get(allfields=allfields, attributes=attributes)
        agent = self._usl_managed_agent()
        if agent:
            owner_context = dict(self.env.context)
            owner_context["allowed_company_ids"] = sorted(
                set(agent.company_ids.ids) & set(agent.owner_id.company_ids.ids),
            )
            owner_fields = self.with_env(
                self.env(user=agent.owner_id, context=owner_context),
            ).fields_get(allfields=allfields, attributes=attributes)
            result = {
                field_name: definition
                for field_name, definition in result.items()
                if field_name in owner_fields
                and not is_agent_secret_field(field_name, model_name=self._name)
            }
        return result

    @api.model
    def get_view(self, view_id=None, view_type="form", **options):
        result = super().get_view(view_id, view_type, **options)
        if (
            self._name.startswith("account.")
            and self.env.user.has_group("account.group_account_readonly")
            and not self.env.user.has_group("account.group_account_user")
        ):
            arch = etree.fromstring(result["arch"])
            arch.set("create", "false")
            arch.set("edit", "false")
            arch.set("delete", "false")
            if view_type == "form":
                for control in arch.xpath("//header/button | //header/widget"):
                    control.getparent().remove(control)
            result["arch"] = etree.tostring(arch, encoding="unicode")
        return result

    @api.model
    def _usl_access_group(self, xmlid):
        return self.env.ref(xmlid, raise_if_not_found=False)

    @api.model
    def _usl_actor_is_agent(self):
        # ``has_group`` uses Odoo's membership cache without computing the
        # complete Distribution access summary on every cold ORM read. API-key
        # authentication begins before Odoo installs a request user, so that
        # unauthenticated environment must remain an ordinary non-Agent actor.
        if not self.env.uid:
            return False
        return self.env.user.has_group("usl_access_control.group_ai_agent")

    @api.model
    def _usl_actor_may_perform_irreversible_actions(self):
        if self._usl_actor_is_agent():
            return False
        if self.env.uid == SUPERUSER_ID:
            return True
        group = self._usl_access_group(
            "usl_access_control.group_irreversible_actions",
        )
        return bool(group and group in self.env.user.all_group_ids)

    @api.model
    def _usl_audit_origin(self):
        return (
            self.env.context.get("usl_agent_origin")
            or self.env.context.get("usl_action_origin")
            or "rpc_or_server"
        )

    @api.model
    def _usl_audit_correlation_id(self):
        return (
            self.env.context.get("usl_correlation_id")
            or self.env.context.get("request_id")
            or str(uuid.uuid4())
        )

    @api.model
    def _usl_log_denied_protected_action(
        self,
        *,
        action_key,
        action_name,
        policy_digest,
    ):
        _logger.warning(
            "USL_PROTECTED_ACTION_DENIED %s",
            json.dumps(
                {
                    "action": action_name,
                    "action_key": action_key,
                    "actor_id": self.env.uid,
                    "actor_is_agent": self._usl_actor_is_agent(),
                    "correlation_id": self._usl_audit_correlation_id(),
                    "model": self._name,
                    "origin": self._usl_audit_origin(),
                    "policy_digest": policy_digest,
                    "record_ids": self.ids,
                },
                sort_keys=True,
            ),
        )

    @api.model
    def _usl_qualified_action_policy(self):
        try:
            return load_action_policy()
        except ActionPolicyConfigurationError as error:
            _logger.error("USL_ACTION_POLICY_INVALID %s", error)
            raise AccessError(
                self.env._(
                    "The protected-action policy is invalid. "
                    "Contact a product administrator before retrying this action.",
                ),
            ) from error

    def _usl_require_irreversible_action(
        self,
        guard_key,
        action_name=None,
        *,
        exact_policy_key=False,
    ):
        # UID 1 is Odoo's non-interactive internal service identity. Module
        # loading, migrations and registry repair must remain possible even
        # when a policy artifact is absent or malformed. Ordinary sudo() keeps
        # the caller's uid, so it does not enter this recovery boundary.
        if self.env.uid == SUPERUSER_ID:
            return
        policy = self._usl_qualified_action_policy()
        try:
            entry = (
                policy.protected_action(guard_key)
                if exact_policy_key
                else policy.protected_guard(guard_key)
            )
        except ActionPolicyConfigurationError as error:
            _logger.error("USL_ACTION_POLICY_INVALID %s", error)
            raise AccessError(
                self.env._(
                    "The protected-action policy is invalid. "
                    "Contact a product administrator before retrying this action.",
                ),
            ) from error
        action_name = action_name or entry.action_name or entry.action_key
        if not self._usl_actor_may_perform_irreversible_actions():
            self._usl_log_denied_protected_action(
                action_key=entry.action_key,
                action_name=action_name,
                policy_digest=policy.policy_digest,
            )
            if self._usl_actor_is_agent():
                raise AgentPolicyAccessError(
                    self.env._(
                        "AI Agents cannot perform irreversible actions. "
                        "Use a recoverable workflow or ask an authorized human.",
                    ),
                    "agent_irreversible_action_denied",
                )
            raise AccessError(
                self.env._(
                    "This action requires the Irreversible Actions permission.",
                ),
            )
        self.env["usl.audit.event"]._record_event(
            {
                "actor_id": self.env.uid,
                "actor_is_agent": self._usl_actor_is_agent(),
                "event_type": "protected_action",
                "model_name": self._name,
                "record_ids": json.dumps(self.ids),
                "record_count": len(self),
                "operation": "action",
                "action_name": action_name,
                "action_key": entry.action_key,
                "policy_digest": policy.policy_digest,
                "origin": self._usl_audit_origin(),
                "correlation_id": self._usl_audit_correlation_id(),
            },
        )

    @api.model
    def _usl_agent_audit_enabled(self):
        return bool(
            not self.env.context.get("usl_skip_distribution_audit")
            and not self._abstract
            and not self._transient
            and self._name not in _AGENT_AUDIT_EXCLUDED_MODELS
            and self._usl_actor_is_agent(),
        )

    @api.model
    def _usl_audit_json_value(self, field_name, value):
        if any(marker in field_name.lower() for marker in _SENSITIVE_MARKERS):
            return "[REDACTED]"
        field = self._fields.get(field_name)
        if field and field.type == "binary":
            return "[BINARY]"
        if hasattr(value, "isoformat"):
            return value.isoformat()
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        if isinstance(value, (list, tuple)):
            return [self._usl_audit_json_value(field_name, item) for item in value[:100]]
        if isinstance(value, dict):
            return {
                str(key): self._usl_audit_json_value(str(key), item)
                for key, item in list(value.items())[:100]
            }
        return str(value)

    def _usl_audit_before_values(self, field_names):
        readable = [name for name in field_names if name in self._fields]
        if not self or not readable:
            return {}
        result = {}
        for record in self[:100]:
            values = {}
            for name in readable:
                value = record[name]
                field = self._fields[name]
                if field.type == "many2one":
                    value = value.id
                elif field.type in ("one2many", "many2many"):
                    value = value.ids[:100]
                values[name] = self._usl_audit_json_value(name, value)
            result[str(record.id)] = values
        return result

    def _usl_record_agent_mutation(self, operation, values=None, before=None, ids=None):
        if not self._usl_agent_audit_enabled():
            return
        agent = self._usl_managed_agent()
        record_ids = list(ids if ids is not None else self.ids)
        changes = {}
        if before:
            changes["before"] = before
        if values is not None:
            changes["submitted"] = self._usl_audit_json_value("values", values)
        event_values = {
            "actor_id": self.env.uid,
            "actor_is_agent": True,
            "event_type": "mutation",
            "model_name": self._name,
            "record_ids": json.dumps(record_ids),
            "record_count": len(record_ids),
            "operation": operation,
            "action_name": f"{self._name}.{operation}",
            "changes_json": json.dumps(changes, sort_keys=True),
            "origin": self._usl_audit_origin(),
            "correlation_id": self._usl_audit_correlation_id(),
        }
        if agent:
            event_values.update(
                {
                    "agent_id": agent.id,
                    "owner_id": agent.owner_id.id,
                    "company_id": self.env.company.id,
                },
            )
        self.env["usl.audit.event"]._record_event(event_values)

    @api.model_create_multi
    def create(self, vals_list):
        if not vals_list:
            return super().create(vals_list)
        self._usl_reject_readonly_agent_mutation("create")
        self._usl_reject_agent_identity_mutation("create")
        # Guard only a call that stores something.  `create([])` returns
        # before Odoo reads an ACL or touches a row, and it is what a values
        # list built from a comprehension that matched nothing produces, so
        # demanding the irreversible permission for it refuses an operation
        # with no consequence.  `unlink` below already tested what it acts on.
        policy_entry = (
            self._usl_qualified_action_policy().model_operation_guard(
                self._name,
                "create",
            )
            if vals_list and self.env.uid != SUPERUSER_ID
            else None
        )
        if policy_entry:
            self._usl_require_irreversible_action(
                policy_entry.action_key,
                policy_entry.action_name or f"create {self._name}",
                exact_policy_key=True,
            )
        records = super().create(vals_list)
        if records._usl_agent_audit_enabled():
            records._usl_record_agent_mutation("create", values=vals_list)
        return records

    def write(self, vals):
        if not self:
            return super().write(vals)
        self._usl_reject_readonly_agent_mutation("write")
        self._usl_reject_agent_identity_mutation("modify")
        # Likewise for a write that stores nothing.  Writing on the result of
        # a `filtered` without testing it first is ordinary Odoo: mail's
        # `_compute_notification_type` ends on `new_portal_users.write(...)`,
        # empty for an internal user, and guarding that shape is what denied
        # people their own preferences in `res.users`.
        policy_entry = (
            self._usl_qualified_action_policy().model_operation_guard(
                self._name,
                "write",
            )
            if self and self.env.uid != SUPERUSER_ID
            else None
        )
        if policy_entry:
            self._usl_require_irreversible_action(
                policy_entry.action_key,
                policy_entry.action_name or f"modify {self._name}",
                exact_policy_key=True,
            )
        audit_enabled = self._usl_agent_audit_enabled()
        before = self._usl_audit_before_values(vals) if audit_enabled else None
        result = super().write(vals)
        if audit_enabled:
            self._usl_record_agent_mutation("write", values=vals, before=before)
        return result

    def unlink(self):
        if not self:
            return super().unlink()
        self._usl_reject_readonly_agent_mutation("unlink")
        self._usl_reject_agent_identity_mutation("delete")
        policy_entry = (
            self._usl_qualified_action_policy().model_operation_guard(
                self._name,
                "unlink",
            )
            if self and self.env.uid != SUPERUSER_ID
            else None
        )
        if policy_entry:
            self._usl_require_irreversible_action(
                policy_entry.action_key,
                policy_entry.action_name or f"permanently delete {self._name}",
                exact_policy_key=True,
            )
        audit_enabled = self._usl_agent_audit_enabled()
        record_ids = self.ids
        before = (
            self._usl_audit_before_values(
                [name for name in ("display_name", "name", "state", "active") if name in self._fields],
            )
            if audit_enabled
            else None
        )
        result = super().unlink()
        if audit_enabled:
            self._usl_record_agent_mutation("unlink", before=before, ids=record_ids)
        return result
