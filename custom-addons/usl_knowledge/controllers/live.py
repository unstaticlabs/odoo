from odoo import http
from odoo.http import request

from ..models import live_service


class LivePass(http.Controller):
    @http.route("/usl_knowledge/pass", type="jsonrpc", auth="public", methods=["POST"], save_session=False)
    def read_pass(self, token):
        """Tell the live service what a pass says, if Odoo signed it."""
        return live_service.read_pass(request.env, token)
