"""Lets the Obsidian plugin act as the person who linked it.

Linking happens in the browser, where the person is already signed in to Odoo:
the plugin shows a challenge, Odoo hands back a short code, and only the plugin
that made the challenge can exchange it. The resulting key is a native API key,
limited to the routes below, listed and removable in the user's preferences.
"""

import base64
import hashlib
import re
from datetime import datetime, timedelta

from werkzeug.exceptions import BadRequest, Forbidden, NotFound
from werkzeug.urls import url_encode

from odoo import _, http
from odoo.exceptions import AccessDenied
from odoo.http import request
from odoo.tools import consteq
from odoo.tools.misc import hash_sign, verify_hash_signed

from ..models.ir_http import OBSIDIAN_SCOPE

CODE_LIFE = timedelta(minutes=2)
# How many links one call may ask about.
MOST_LINKS = 100
CANVAS_METHODS = {"open_info", "open_session", "read_records", "preview_link", "search_records", "create_record", "set_field", "read_comments", "add_comment", "change_tasks", "search_people"}


class ObsidianLink(http.Controller):
    @http.route("/usl_knowledge/obsidian/link", type="http", auth="user", methods=["GET", "POST"])
    def link(self, challenge="", vault="", **_kw):
        if not re.fullmatch(r"[\w-]{43}", challenge):
            raise BadRequest(_("Start again from Obsidian."))
        # The link is a key: only for who can take it back in their preferences.
        if not request.env.user._is_internal() or not request.env["res.users.apikeys"].has_access("read"):
            raise Forbidden
        values = {"challenge": challenge, "vault": vault, "person": request.env.user}
        if request.httprequest.method == "POST":
            code = hash_sign(request.env(su=True), OBSIDIAN_SCOPE, [request.env.uid, challenge], expiration=CODE_LIFE)
            values["back"] = "obsidian://usl-canvas?" + url_encode({"vault": vault, "code": code})
        return request.render("usl_knowledge.obsidian_link", values)

    @http.route("/usl_knowledge/obsidian/key", type="jsonrpc", auth="public", save_session=False)
    def key(self, code, verifier, device=""):
        try:
            signed = verify_hash_signed(request.env(su=True), OBSIDIAN_SCOPE, code)
        except ValueError:
            signed = None
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if not signed or not consteq(signed[1], digest):
            raise AccessDenied(_("This link has expired. Start again from Obsidian."))
        user = request.env["res.users"].sudo().browse(signed[0])
        days = max(user.all_group_ids.mapped("api_key_duration"), default=0) or 1
        keys = request.env(user=user.id, su=False)["res.users.apikeys"]
        return keys._generate(OBSIDIAN_SCOPE, f"Obsidian {device}".strip()[:60], datetime.now() + timedelta(days=days))

    @http.route("/usl_knowledge/obsidian/canvases", type="jsonrpc", auth="usl_knowledge", save_session=False)
    def canvases(self):
        Files = request.env["usl.knowledge.canvas"]
        canvases = Files.search([("kind", "=", "canvas")])
        return {
            "user": request.env.user.name,
            "uid": request.env.uid,
            "write": Files._may_change(),
            # The addresses that links to this Odoo may have.
            "sites": Files._sites(),
            "canvases": [
                {"id": canvas.id, "name": canvas.name, "path": canvas.path, "project": canvas.project_id.display_name}
                for canvas in canvases
            ],
        }

    @http.route("/usl_knowledge/obsidian/links", type="jsonrpc", auth="usl_knowledge", save_session=False)
    def links(self, urls):
        """What the records behind the links of a note say to this person."""
        if len(urls) > MOST_LINKS:
            raise BadRequest(f"At most {MOST_LINKS} links in one call.")
        return request.env["usl.knowledge.canvas"].read_links(urls)

    @http.route("/usl_knowledge/obsidian/canvas/<int:canvas_id>/<string:method>", type="jsonrpc", auth="usl_knowledge", save_session=False)
    def canvas(self, canvas_id, method, args=()):
        if method not in CANVAS_METHODS:
            raise NotFound
        return getattr(request.env["usl.knowledge.canvas"].browse(canvas_id), method)(*args)
