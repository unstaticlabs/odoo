from werkzeug.exceptions import Unauthorized

from odoo import models
from odoo.http import request

# A key with this scope opens the canvas routes and nothing else in Odoo.
OBSIDIAN_SCOPE = "usl_knowledge.obsidian"


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    @classmethod
    def _auth_method_usl_knowledge(cls):
        scheme, _, key = request.httprequest.headers.get("Authorization", "").partition(" ")
        uid = scheme.lower() == "bearer" and key and request.env["res.users.apikeys"]._check_credentials(scope=OBSIDIAN_SCOPE, key=key)
        if not uid:
            raise Unauthorized("This Obsidian is not linked to Odoo, or its link has expired.")
        request.update_env(user=uid)
        request.update_context(lang=request.env.user.lang, tz=request.env.user.tz)
        request.session.can_save = False
