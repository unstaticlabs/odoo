"""Link to the live service that shares canvases and writes their files.

Odoo decides who may open a canvas and signs a short pass. The service asks Odoo
whether a pass is genuine, so the two share no key.
"""

import logging
import os
import threading
import time
from collections import namedtuple
from datetime import timedelta

import requests

from odoo import _
from odoo.exceptions import UserError
from odoo.tools.misc import hash_sign, verify_hash_signed

_logger = logging.getLogger(__name__)

SCOPE = "usl_knowledge.live"
PASS_SECONDS = 15 * 60
NOTICE_SECONDS = 60
# How long the service may report what files say, without a new list of repositories.
REPORT_SECONDS = 24 * 60 * 60
PUBLIC_PATH = "/usl_knowledge/live/"
# With more tasks changed at once, a plan hears of its project instead of each of them.
MOST_TASKS = 5

Waiting = namedtuple("Waiting", "events plans")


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
    if not is_set_up():
        raise UserError(_("Live canvases are not set up on this server."))
    user = canvas.env.user
    claims = {"aud": "canvas", "id": canvas.id, "path": canvas.path, "uid": user.id, "name": user.name, "login": user.login, "write": write}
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
    claims = {"aud": "repositories", "repositories": wanted, "key": _sign(env, {"aud": "report"}, REPORT_SECONDS)}
    token = _sign(env, claims, NOTICE_SECONDS)
    # The service answers with what it knows after 12 seconds at most.
    answer = requests.post(f"{url.rstrip('/')}/repositories", data=token, timeout=(3, 30))
    answer.raise_for_status()
    return answer.json()


def move(env, old, path, edits, **said):
    """Give a note another file, together with the links that lead to it, or refuse and change nothing."""
    url = os.environ.get("USL_KNOWLEDGE_LIVE_URL")
    if not url:
        raise UserError(_("Live canvases are not set up on this server."))
    token = _sign(env, {"aud": "move", "from": old, "to": path, "edits": edits, **said}, NOTICE_SECONDS)
    try:
        answer = requests.post(f"{url.rstrip('/')}/move", data=token, timeout=(3, 30))
    except requests.RequestException as error:
        _logger.warning("The live service did not move a note: %s", error)
        raise UserError(_("The notes service does not answer, so nothing changed. Try again in a moment.")) from error
    if answer.status_code == 409:
        raise UserError(_("Somebody just moved or deleted this note, or made another one with this name. Reload the page and try again."))
    if not answer.ok:
        _logger.warning("The live service refused to move a note: %s", answer.status_code)
        raise UserError(_("The notes service could not do this, so nothing changed. Try again in a moment."))


class CannotRead(UserError):
    """The live service answered, but cannot give this one canvas: it just moved, or it could not read it."""


def read(canvas, *, cannot=UserError):
    """What a canvas says now, also what people on it have not saved yet.

    Call it once Odoo has checked who asks. The pass only reads this one canvas, for a minute,
    and never leaves Odoo: the live service takes it on no other route.

    `cannot` is the error when the service answers but cannot give this canvas. A caller gets a
    `UserError` in any case; the job of the index asks for `CannotRead`, to go on with the others.
    """
    url = os.environ.get("USL_KNOWLEDGE_LIVE_URL")
    if not url:
        raise UserError(canvas.env._("Live canvases are not set up on this server."))
    token = _sign(canvas.env, {"aud": "read", "path": canvas.path}, NOTICE_SECONDS)
    try:
        answer = requests.post(f"{url.rstrip('/')}/read", data=token, timeout=(3, 30))
    except requests.RequestException as error:
        _logger.warning("The live service did not read a canvas: %s", error)
        # Without its cause: the error that the caller gets would name the address of the service.
        raise UserError(canvas.env._("The canvas service does not answer. Try again in a moment.")) from None
    if answer.status_code == 409:
        raise cannot(canvas.env._("This canvas has just moved. Try again in a moment."))
    try:
        said = answer.json() if answer.ok else None
    except ValueError:
        said = None
    if (
        not isinstance(said, dict)
        or not all(isinstance(said.get(kind), list) for kind in ("nodes", "edges"))
        or said.get("problem") not in (None, "unreadable")
    ):
        _logger.warning("The live service could not read a canvas: %s", answer.status_code)
        raise cannot(canvas.env._("The canvas service could not read this canvas. Try again in a moment."))
    return said


def _send(url, notices):
    for event, token in notices:
        try:
            requests.post(f"{url.rstrip('/')}/records/changed", data=token, timeout=(2, 15)).raise_for_status()
        except requests.RequestException as error:
            # The canvas compares with Odoo when it is opened, so nothing is lost.
            _logger.warning("A canvas could not follow record %s,%s: %s", event["model"], event["id"], error)


def waiting(env):
    """What the live service hears of this transaction once it is saved.

    `events` are the changes of records that canvases show. `plans` maps the file of the plan
    of a project to (this project, the records that changed there).
    """
    postcommit = env.cr.postcommit
    if "usl_knowledge" not in postcommit.data:
        postcommit.data["usl_knowledge"] = Waiting({}, {})
        postcommit.add(lambda: announce(env, _notices(*postcommit.data.pop("usl_knowledge"))))
    return postcommit.data["usl_knowledge"]


def _notices(events, plans):
    """One request a record, also for the plan. `still`: its tasks are in no zone that the service knows of."""
    notices = list(events.values())
    for path, (project, records) in plans.items():
        whole = ("project.project", project)
        for model, record_id in [whole] if whole in records or len(records) > MOST_TASKS else sorted(records):
            said = [event for event in notices if (event["model"], event["id"]) == (model, record_id)]
            if not said:
                notices.append({"model": model, "id": record_id, "field": None, "value": None, "at": 0, "paths": [path], "still": [path]})
            elif path not in said[0]["paths"]:
                # Somebody may also have put a card of this task on the plan, which then goes with its zone.
                said[0].update(paths=[*said[0]["paths"], path], still=[*said[0]["still"], path])
    return notices


def announce(env, events):
    """Tell the live service without making the user wait for it."""
    url = os.environ.get("USL_KNOWLEDGE_LIVE_URL")
    if not url:
        return
    notices = [(event, _sign(env, {"aud": "change", **event}, NOTICE_SECONDS)) for event in events]
    threading.Thread(target=_send, args=(url, notices), daemon=True, name="usl_knowledge.announce").start()
