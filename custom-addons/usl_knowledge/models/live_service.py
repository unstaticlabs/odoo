"""Link to the live service that shares canvases and writes their files.

Odoo decides who may open a canvas and signs a short pass. The service asks Odoo
whether a pass is genuine, so the two share no key.
"""

import logging
import os
import threading
import time
from datetime import timedelta

import requests

from odoo import _
from odoo.exceptions import UserError
from odoo.tools.misc import hash_sign, verify_hash_signed

_logger = logging.getLogger(__name__)

SCOPE = "usl_knowledge.live"
PASS_SECONDS = 15 * 60
NOTICE_SECONDS = 60
PUBLIC_PATH = "/usl_knowledge/live/"


def is_set_up():
    return bool(os.environ.get("USL_KNOWLEDGE_LIVE_URL"))


def _sign(env, claims, seconds):
    claims = {**claims, "exp": int(time.time()) + seconds}
    return hash_sign(env(su=True), SCOPE, claims, expiration=timedelta(seconds=seconds))


def read_pass(env, token):
    """Return what Odoo signed, or None when it did not or when it is too old."""
    try:
        return verify_hash_signed(env(su=True), SCOPE, token)
    except ValueError:
        return None


def session(canvas, *, write):
    """Return the address of the live service and a pass for one canvas."""
    if not os.environ.get("USL_KNOWLEDGE_LIVE_URL"):
        raise UserError(_("Live canvases are not set up on this server."))
    user = canvas.env.user
    claims = {"aud": "canvas", "path": canvas.path, "name": user.name, "login": user.login, "write": write}
    http = (os.environ.get("USL_KNOWLEDGE_LIVE_PUBLIC_URL") or canvas.get_base_url() + PUBLIC_PATH).rstrip("/") + "/"
    return {
        "http": http,
        "url": http.replace("http", "ws", 1) + "live",
        "token": _sign(canvas.env, claims, PASS_SECONDS),
    }


def repositories(env, wanted):
    """Give the list of Git repositories, and return how each one does."""
    url = os.environ.get("USL_KNOWLEDGE_LIVE_URL")
    if not url:
        raise UserError(_("Live canvases are not set up on this server."))
    token = _sign(env, {"aud": "repositories", "repositories": wanted}, NOTICE_SECONDS)
    # The service answers with what it knows after 12 seconds at most.
    answer = requests.post(f"{url.rstrip('/')}/repositories", data=token, timeout=(3, 30))
    answer.raise_for_status()
    return answer.json()


def _send(url, notices):
    for event, token in notices:
        try:
            requests.post(f"{url.rstrip('/')}/records/changed", data=token, timeout=(2, 15)).raise_for_status()
        except requests.RequestException as error:
            # The canvas compares with Odoo when it is opened, so nothing is lost.
            _logger.warning("A canvas could not follow record %s,%s: %s", event["model"], event["id"], error)


def announce(env, events):
    """Tell the live service without making the user wait for it."""
    url = os.environ.get("USL_KNOWLEDGE_LIVE_URL")
    if not url:
        return
    notices = [(event, _sign(env, {"aud": "change", **event}, NOTICE_SECONDS)) for event in events]
    threading.Thread(target=_send, args=(url, notices), daemon=True, name="usl_knowledge.announce").start()
