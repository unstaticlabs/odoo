import re

AGENT_HIDDEN_API_MODELS = frozenset(
    {
        "auth.passkey.key",
        "auth.passkey.key.create",
        "certificate.key",
        "ir.config_parameter",
        "mail.ice.server",
        "mail.push.device",
        "payment.token",
        "res.users.apikeys",
        "res.users.apikeys.description",
        "res.users.apikeys.show",
        "usl.agent.credential",
        "usl.agent.key.wizard",
    },
)

_MODEL_SECRET_FIELDS = {
    # The first five models are hidden: a reference still reaches their records.
    "auth.passkey.key": frozenset({"credential_identifier", "public_key"}),
    "certificate.key": frozenset({"content", "password", "pem_key"}),
    "mail.ice.server": frozenset({"credential", "uri", "username"}),
    "mail.push.device": frozenset({"endpoint", "keys"}),
    "payment.token": frozenset({"payment_details", "provider_ref"}),
    "account_edi_proxy_client.user": frozenset({"private_key_id", "refresh_token"}),
    "certificate.certificate": frozenset(
        {
            "content",
            "pem_certificate",
            "pkcs12_password",
            "private_key_id",
            "public_key_id",
        },
    ),
    "fetchmail.server": frozenset(
        {
            "google_gmail_access_token",
            "google_gmail_refresh_token",
            "microsoft_outlook_access_token",
            "microsoft_outlook_refresh_token",
            "password",
            "user",
        },
    ),
    "ir.mail_server": frozenset(
        {
            "google_gmail_access_token",
            "google_gmail_refresh_token",
            "microsoft_outlook_access_token",
            "microsoft_outlook_refresh_token",
            "smtp_pass",
            "smtp_user",
        },
    ),
    "res.config.settings": frozenset(
        {
            "usl_document_renderer_private_key_path",
        },
    ),
}

_EXACT_SECRET_FIELDS = frozenset(
    {
        "api_key",
        "api_secret",
        "client_secret",
        "credential",
        "credentials",
        "imap_password",
        "imap_pass",
        "imap_user",
        "key",
        "oauth_secret",
        "password",
        "passwd",
        "private_key",
        "refresh_token",
        "secret",
        "smtp_password",
        "smtp_pass",
        "smtp_user",
        "token",
        "webhook_secret",
    },
)
_SECRET_SUFFIX = re.compile(
    r"(?:^|_)(?:api_key|api_secret|client_secret|credential|credentials|pass|password|passwd|private_key|refresh_token|secret|token)$",
)
_SECRET_MATERIAL = re.compile(
    r"(?:^|_)(?:access_token|api_key|api_secret|auth_token|bearer_token|client_secret|"
    r"id_token|invitation_token|otp_exchange_token|password|passwd|private_key|"
    r"refresh_token|secret|session_token|verification_token|webhook_secret)"
    r"(?:$|_(?:digest|hash|sha256)$)",
)


def is_agent_secret_field(field_name, *, model_name=None):
    normalized = str(field_name or "").strip().lower().replace("-", "_")
    path_parts = tuple(
        part
        for part in re.split(r"[./]", normalized)
        if part
    )
    return bool(
        normalized in _MODEL_SECRET_FIELDS.get(model_name, ())
        or any(
            part in _EXACT_SECRET_FIELDS
            or _SECRET_SUFFIX.search(part)
            or _SECRET_MATERIAL.search(part)
            for part in path_parts
        ),
    )


def specification_selects_agent_secret(env, model_name, specification):
    """Tell whether a nested read selects a value that a direct call refuses.

    A specification names its fields at every depth, each under its own model.
    Of a model hidden from Agents, a relation still gives the id and the name,
    as it does in a flat read. Only the record tells the model of a reference,
    so the secret fields of every model count there.
    """
    try:
        # As ``web_read`` does: a list of pairs selects fields too.
        specification = dict(specification)
    except (TypeError, ValueError):
        return False
    if model_name in AGENT_HIDDEN_API_MODELS and set(specification) - {"id", "display_name"}:
        return True
    model_names = (model_name,) if model_name else _MODEL_SECRET_FIELDS
    model_fields = env[model_name]._fields if model_name in env else {}
    for field_name, field_spec in specification.items():
        if any(is_agent_secret_field(field_name, model_name=name) for name in model_names):
            return True
        if isinstance(field_spec, dict) and field_spec.get("fields"):
            comodel_name = getattr(model_fields.get(field_name), "comodel_name", None)
            if specification_selects_agent_secret(env, comodel_name, field_spec["fields"]):
                return True
    return False


def sanitize_agent_payload(value, *, model_name=None):
    if isinstance(value, dict):
        return {
            key: sanitize_agent_payload(item, model_name=model_name)
            for key, item in value.items()
            if not is_agent_secret_field(key, model_name=model_name)
        }
    if isinstance(value, list):
        return [sanitize_agent_payload(item, model_name=model_name) for item in value]
    if isinstance(value, tuple):
        return tuple(
            sanitize_agent_payload(item, model_name=model_name)
            for item in value
        )
    return value
