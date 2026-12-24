from odoo import SUPERUSER_ID, http
from odoo.http import request

from ..models import live_service


class LivePass(http.Controller):
    @http.route("/usl_knowledge/pass", type="jsonrpc", auth="public", methods=["POST"], save_session=False)
    def read_pass(self, token):
        """Tell the live service what a pass says, if Odoo signed it."""
        return live_service.read_pass(request.env, token)

    @http.route("/usl_knowledge/notes", type="jsonrpc", auth="public", methods=["POST"], save_session=False)
    def take_report(self, token, notes):
        """Keep what the live service says that files hold, for searches."""
        env = request.env(user=SUPERUSER_ID, su=True)
        if (live_service.read_pass(env, token) or {}).get("aud") != "report":
            return {"known": False}
        return {"known": True, "later": env["usl.knowledge.canvas"]._take_report(notes)}
