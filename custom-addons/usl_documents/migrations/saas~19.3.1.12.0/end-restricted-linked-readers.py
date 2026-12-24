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
    noupdate flag, and this script writes the same rules. The readers come from
    the linked records, so every module must be loaded: keep this an `end-`
    script. An activity stores the title of its document, so set it again too.
    """
    del version
    env = api.Environment(cr, SUPERUSER_ID, {})
    for xmlid, prefix in USER_RULES.items():
        rule = env.ref(xmlid, raise_if_not_found=False)
        if rule:
            rule.domain_force = DOMAIN.format(prefix)

    env["usl.document"]._refresh_all_linked_readers(resend_hr=True)
    activities = env["mail.activity"].with_context(active_test=False).search(
        [("res_model", "=", "usl.document")],
    )
    env["usl.document"].browse(set(activities.mapped("res_id")))._refresh_activity_titles()
    env.flush_all()
