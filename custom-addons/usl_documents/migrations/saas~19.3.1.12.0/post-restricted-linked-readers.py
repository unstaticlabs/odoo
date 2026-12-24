from odoo import SUPERUSER_ID, api

USER_RULES = {
    "usl_documents.rule_document_user_policy": "",
    "usl_documents.rule_document_version_user_policy": "document_id.",
}
DOMAIN = """[
    ('{0}company_id', '!=', False),
    '|',
        '&',
            ('{0}access_scope', '=', 'company'),
            '|',
                ('{0}confidentiality', 'in', ('internal', 'accounting')),
                '&',
                    ('{0}confidentiality', '=', 'private'),
                    ('{0}create_uid', '=', user.id),
        '&', '&',
            ('{0}access_scope', '=', 'linked_record'),
            ('{0}confidentiality', '!=', 'hr'),
            ('{0}permitted_user_ids', 'in', [user.id])
]"""


def migrate(cr, version):
    """Apply the HR archive role to linked documents in existing databases.

    An upgrade loads these rules from the security file, which has no
    noupdate flag, and this script writes the same rules. Paperless keeps its
    own copy of the readers, so the documents concerned are marked for the
    permission retry that runs with the next synchronization.
    """
    del version
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xmlid, prefix in USER_RULES.items():
        rule = env.ref(xmlid, raise_if_not_found=False)
        if rule:
            rule.domain_force = DOMAIN.format(prefix)

    documents = env["usl.document"].sudo().search(
        [("access_scope", "=", "linked_record")],
    )
    before = {document.id: set(document.permitted_user_ids.ids) for document in documents}
    documents._recompute_linked_record_access(sync_permissions=False)
    if not env["usl.paperless.user.mapping"].sudo().search_count(
        [("active", "=", True), ("sync_state", "=", "synchronized")], limit=1,
    ):
        return
    documents.filtered(
        lambda document: document.paperless_id
        and document.availability_state in ("available", "permission_error")
        and (
            document.confidentiality == "hr"
            or before[document.id] != set(document.permitted_user_ids.ids)
        ),
    ).with_context(
        usl_documents_cache_write=True,
        skip_permission_invalidation=True,
    ).write(
        {
            "permission_sync_state": "failed",
            "permission_sync_error": False,
            "permission_checked_at": False,
        },
    )
