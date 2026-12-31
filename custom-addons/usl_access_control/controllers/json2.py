import inspect
import json
import logging
import random
import time
import uuid

from werkzeug.exceptions import NotFound, UnprocessableEntity

from odoo import SUPERUSER_ID, _, api, http
from odoo.exceptions import AccessDenied, AccessError
from odoo.http import request
from odoo.models import get_public_method
from odoo.sql_db import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY

from ..exceptions import AgentPolicyAccessError
from ..models.agent_policy_tokens import (
    AGENT_OPERATION_SCOPE_CONTEXT_KEY,
    create_agent_operation_scope,
)
from ..models.agent_secrets import (
    AGENT_HIDDEN_API_MODELS,
    is_agent_secret_field,
    sanitize_agent_payload,
    specification_selects_agent_secret,
)
from .json2_field_errors import field_error_message
from odoo.addons.rpc.controllers.json2 import WebJson2Controller

_logger = logging.getLogger(__name__)

_AUDIT_RECORD_ATTEMPTS = 5


class UslAgentJson2Controller(WebJson2Controller):
    _ORM_PAYLOAD_PARAMETERS = {
        "create": "vals_list",
        "write": "vals",
    }

    @http.route()
    def web_json_2_rpc(self, __model__, __method__, ids=(), context=None, **kwargs):
        kwargs = self._normalize_orm_payload_kwargs(
            env=request.env,
            model_name=__model__,
            method_name=__method__,
            kwargs=kwargs,
        )
        agent = request.env["usl.agent"].sudo().search(
            [("user_id", "=", request.env.uid)],
            limit=1,
        )
        if not agent:
            return self._call_native_json2(
                __model__,
                __method__,
                ids=ids,
                context=context or {},
                kwargs=kwargs,
            )
        identity_probe = __model__ == "usl.agent" and __method__ == "current_identity"
        request_id = request.httprequest.headers.get("X-Request-Id") or str(uuid.uuid4())
        correlation_id = (
            request.httprequest.headers.get("X-Correlation-Id")
            or (context or {}).get("usl_correlation_id")
            or request_id
        )
        outcome = "succeeded"
        try:
            access = self._check_agent_call(
                agent=agent,
                model_name=__model__,
                method_name=__method__,
                kwargs=kwargs,
            )
            call_context = self._agent_call_context(
                context=context,
                agent=agent,
                model_name=__model__,
                method_name=__method__,
                access=access,
            )
            # HTML collaboration and deferred ORM work also use request.env,
            # not only the recordset context passed to the public method.
            # Keep the authorized scope through precommit without sudoing the
            # request or bypassing any root/non-sudo operation checks.
            request.update_env(context=call_context)
            result = self._call_native_json2(
                __model__,
                __method__,
                ids=ids,
                context=call_context,
                kwargs=kwargs,
            )
            return (
                result
                if identity_probe
                else sanitize_agent_payload(result, model_name=__model__)
            )
        except Exception as error:
            outcome = "denied" if isinstance(error, (AccessDenied, AccessError)) else "failed"
            raise
        finally:
            if not identity_probe:
                self._record_agent_api_call(
                    agent=agent,
                    model_name=__model__,
                    method_name=__method__,
                    record_ids=ids,
                    outcome=outcome,
                    request_id=request_id,
                    correlation_id=correlation_id,
                )

    def _call_native_json2(self, model_name, method_name, *, ids, context, kwargs):
        """Call the native route; answer a caller's wrong field name with a 422.

        The ORM raises the same ``ValueError`` when the request names a field
        that does not exist, or filters or sorts on one that has no SQL, as
        when our own code does.  Only the first is the caller's mistake, so the
        error becomes a 422 only when ``field_error_message`` proves that the
        request named that field and the registry confirms the claim.  Any
        other error goes on unchanged and stays a 500 with its traceback.

        Raising, not returning, keeps the rollback of a partial write.
        """
        try:
            return super().web_json_2_rpc(
                model_name,
                method_name,
                ids=ids,
                context=context,
                **kwargs,
            )
        except ValueError as error:
            message = field_error_message(
                request.registry, model_name, self._json2_caller_arguments(), error,
            )
            if message is None:
                raise
            raise UnprocessableEntity(message) from error

    @staticmethod
    def _json2_caller_arguments():
        """Return the request arguments exactly as the caller sent them.

        The model method receives the same lists and dicts as ``kwargs``, and
        server code may change them in place: an override that adds a field
        to ``vals`` or a condition to ``domain``.  Such a field is ours, not
        the caller's, so the classifier must not see it.  Parse the request
        body again; Werkzeug caches the raw body, so only the error path pays
        for the parse.
        """
        try:
            arguments = request.get_json_data()
        except Exception:  # noqa: BLE001 - no readable body: nothing was named
            return {}
        return arguments if isinstance(arguments, dict) else {}

    @classmethod
    def _normalize_orm_payload_kwargs(
        cls,
        *,
        env,
        model_name,
        method_name,
        kwargs,
    ):
        """Adapt canonical ORM payload names to legacy override signatures."""
        canonical_name = cls._ORM_PAYLOAD_PARAMETERS.get(method_name)
        if canonical_name not in kwargs:
            return kwargs

        try:
            method = get_public_method(env[model_name], method_name)
        except (AccessError, AttributeError, KeyError):
            # Preserve the base JSON-2 controller's canonical error response.
            return kwargs
        # `follow_wrapped=False` reads the callable the controller actually
        # calls.  `@api.model_create_multi` wraps an override with `@wraps`, so
        # a followed signature reports the *inner* parameter name while the
        # wrapper itself only accepts `vals_list`; renaming the payload to the
        # inner name then raises TypeError inside the wrapper.
        parameters = list(
            inspect.signature(method, follow_wrapped=False).parameters.values(),
        )
        if parameters and parameters[0].name in {"self", "cls"}:
            parameters = parameters[1:]
        if canonical_name in {parameter.name for parameter in parameters}:
            return kwargs
        if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters):
            return kwargs

        payload_parameters = [
            parameter
            for parameter in parameters
            if parameter.kind
            in {
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            }
        ]
        if len(payload_parameters) != 1:
            return kwargs
        actual_name = payload_parameters[0].name
        if actual_name in kwargs or actual_name in {"ids", "context"}:
            return kwargs

        normalized = dict(kwargs)
        normalized[actual_name] = normalized.pop(canonical_name)
        return normalized

    @staticmethod
    def _assert_public_method_exists(*, env, model_name, method_name):
        """Answer an unknown model or method as the base controller does.

        The Agent policy classifies methods that exist.  Reporting a name it
        has never heard of as missing application access reads as a governance
        decision about a real capability, and an Agent then asks its owner for
        access to something Odoo does not implement.  Existence is already
        public to any authenticated bearer through the base controller.
        """
        try:
            model = env[model_name]
        except KeyError as error:
            raise NotFound(f"the model {model_name!r} does not exist") from error
        try:
            get_public_method(model, method_name)
        except AttributeError as error:
            raise NotFound(error.args[0]) from error

    @classmethod
    def _check_agent_call(cls, *, agent, model_name, method_name, kwargs):
        if model_name in AGENT_HIDDEN_API_MODELS:
            raise AgentPolicyAccessError(
                _("Agent credentials and secrets are not exposed through the API."),
                "agent_read_only_action_denied",
            )
        cls._assert_public_method_exists(
            env=agent.env,
            model_name=model_name,
            method_name=method_name,
        )
        requested_fields = []
        for parameter_name in ("fields", "fields_to_export"):
            value = kwargs.get(parameter_name)
            if isinstance(value, (list, tuple)):
                requested_fields.extend(value)
        if method_name in {"formatted_read_group", "formatted_read_grouping_sets"}:
            # Native grouping specs carry field identities outside ``fields``.
            # Apply the existing secret boundary to those same identities.
            for parameter_name in ("groupby", "aggregates"):
                value = kwargs.get(parameter_name)
                if isinstance(value, (list, tuple)):
                    requested_fields.extend(
                        spec.split(":", 1)[0] for spec in value if isinstance(spec, str)
                    )
            grouping_sets = kwargs.get("grouping_sets")
            if isinstance(grouping_sets, (list, tuple)):
                for groupby in grouping_sets:
                    if isinstance(groupby, (list, tuple)):
                        requested_fields.extend(
                            spec.split(":", 1)[0] for spec in groupby if isinstance(spec, str)
                        )
        if any(
            is_agent_secret_field(field_name, model_name=model_name)
            for field_name in requested_fields
        ) or specification_selects_agent_secret(
            agent.env, model_name, kwargs.get("specification"),
        ):
            raise AgentPolicyAccessError(
                _("Secret fields are not available to Agents."),
                "agent_read_only_action_denied",
            )
        access = agent._api_method_access(model_name, method_name)
        if not access:
            raise AgentPolicyAccessError(
                _(
                    "This Agent has no approved application access for %(model)s.%(method)s.",
                    model=model_name,
                    method=method_name,
                ),
                "agent_read_only_action_denied",
            )
        return access

    @staticmethod
    def _agent_call_context(*, context, agent, model_name, method_name, access):
        call_context = dict(context or {})
        call_context.pop(AGENT_OPERATION_SCOPE_CONTEXT_KEY, None)
        if access in {"collaboration", "write"}:
            call_context[AGENT_OPERATION_SCOPE_CONTEXT_KEY] = (
                create_agent_operation_scope(
                    agent_user_id=agent.user_id.id,
                    root_model=model_name,
                    root_method=method_name,
                    access=access,
                )
            )
        return call_context

    def _record_agent_api_call(
        self,
        *,
        agent,
        model_name,
        method_name,
        record_ids,
        outcome,
        request_id,
        correlation_id,
    ):
        values = {
            "actor_id": agent.user_id.id,
            "actor_is_agent": True,
            "agent_id": agent.id,
            "owner_id": agent.owner_id.id,
            "credential_id": getattr(request, "usl_agent_credential_id", None),
            "company_id": request.env.company.id,
            "event_type": "api_call",
            "outcome": outcome,
            "model_name": model_name,
            "record_ids": json.dumps(list(record_ids or ())[:100]),
            "record_count": len(record_ids or ()),
            "operation": self._operation_for_method(method_name),
            "action_name": f"{model_name}.{method_name}",
            "origin": "json2",
            "correlation_id": str(correlation_id)[:128],
            "request_id": str(request_id)[:128],
            "remote_address": (request.httprequest.remote_addr or "")[:128],
            "user_agent": (request.httprequest.user_agent.string or "")[:512],
        }
        # Never write from a second connection while the request transaction
        # is still open. The insert checks foreign keys against rows that this
        # transaction may have locked (the credential usage touch, the Agent
        # authority), so the second connection waits on the first one, which
        # itself waits for this request: a deadlock that PostgreSQL cannot
        # detect and that holds an HTTP worker until its time limit. Record
        # the evidence once the transaction has committed or rolled back.
        registry = request.registry
        cr = request.env.cr

        def record(outcome_override=None):
            recorded = dict(values, outcome=outcome_override or values["outcome"])
            # Two calls with the same key can run at once. The usage touch of
            # one updates the credential row that the other's foreign-key
            # check reads, and PostgreSQL refuses that insert with a
            # serialization failure. A new transaction sees the committed row
            # and succeeds, so try again as Odoo does for HTTP requests.
            for attempt in range(1, _AUDIT_RECORD_ATTEMPTS + 1):
                try:
                    with registry.cursor() as cursor:
                        env = api.Environment(
                            cursor, SUPERUSER_ID, {"usl_skip_distribution_audit": True},
                        )
                        env["usl.audit.event"]._record_event(recorded)
                        cursor.commit()
                    return
                except Exception as error:
                    retryable = isinstance(error, PG_CONCURRENCY_EXCEPTIONS_TO_RETRY)
                    if not retryable or attempt == _AUDIT_RECORD_ATTEMPTS:
                        _logger.exception(
                            "Agent API audit event was not recorded: %s %s",
                            recorded.get("action_name"), recorded.get("request_id"),
                        )
                        return
                time.sleep(random.uniform(0.0, 0.05 * 2 ** attempt))

        cr.postcommit.add(record)
        # A request that succeeded in the controller can still roll back at
        # commit time. Keep the evidence, but do not call it a success.
        cr.postrollback.add(
            lambda: record("failed" if values["outcome"] == "succeeded" else None),
        )

    @staticmethod
    def _operation_for_method(method_name):
        if method_name in {"read", "search", "search_read", "read_group", "formatted_read_group", "context_get"}:
            return "read"
        if method_name in {"create", "write", "unlink"}:
            return method_name
        return "call"
