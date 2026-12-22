"""Link to the live service that shares canvases and writes their files.

Odoo decides who may open a canvas and signs a short pass; the service only
checks it. Nothing here holds a personal credential.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time

import requests

from odoo import _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

PASS_SECONDS = 15 * 60


def _secret():
    secret = os.environ.get("USL_KNOWLEDGE_LIVE_SECRET")
    if not secret:
        raise UserError(_("Live canvases are not set up on this server."))
    return secret.encode()


def _signature(payload):
    digest = hmac.new(_secret(), payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def session(path, user, *, write):
    """Return the address of the live service and a pass for one canvas."""
    claims = {
        "aud": "canvas",
        "path": path,
        "name": user.name,
        "login": user.login,
        "write": write,
        "exp": int(time.time()) + PASS_SECONDS,
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
    http = os.environ.get("USL_KNOWLEDGE_LIVE_PUBLIC_URL", "http://localhost:8190/")
    return {
        "http": http,
        "url": http.replace("http", "ws", 1) + "live",
        "token": f"{payload.decode()}.{_signature(payload)}",
    }


def _send(events):
    url = os.environ.get("USL_KNOWLEDGE_LIVE_URL")
    if not url:
        return
    for event in events:
        body = json.dumps({**event, "at": time.time()}).encode()
        try:
            requests.post(
                f"{url}records/changed", data=body, headers={"X-USL-Signature": _signature(body)}, timeout=(2, 15),
            ).raise_for_status()
        except requests.RequestException as error:
            # The canvas compares with Odoo when it is opened, so nothing is lost.
            _logger.warning("A canvas could not follow record %s,%s: %s", event["model"], event["id"], error)


def announce(events):
    """Tell the live service without making the user wait for it."""
    threading.Thread(target=_send, args=(events,), daemon=True, name="usl_knowledge.announce").start()
