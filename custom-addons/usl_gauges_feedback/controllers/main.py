import logging

from psycopg2 import OperationalError
from werkzeug.exceptions import abort

from odoo import SUPERUSER_ID, http
from odoo.exceptions import ConcurrencyError
from odoo.http import request

from ..services import firebase, jpeg, submission

_logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 2 * 1024 * 1024
STATUS_CODES = {
    "created": 201,
    "already_received": 200,
    "reference_conflict": 409,
    "too_many": 429,
}


def _answer(status, code, reference=None):
    """The app learns a status and its own reference, never a card or an error."""
    content = {"status": status, **({"reference": reference} if reference else {})}
    return request.make_json_response(content, headers={"Cache-Control": "no-store"}, status=code)


def _receipts():
    # auth="none" leaves the transaction without a user, and Odoo needs one to
    # flush and to check links. The card is still written by the narrow identity.
    request.update_env(user=SUPERUSER_ID)
    return request.env["usl.gauges.feedback.receipt"]


def _admit(_controller):
    """Refuse on the request head. Odoo calls this before it reads the body."""
    if not _receipts()._policy():
        abort(_answer("unavailable", 503))
    head = request.httprequest
    if head.mimetype != "application/json":
        abort(_answer("rejected", 415))
    if head.content_length is None:
        abort(_answer("rejected", 411))
    if head.content_length > MAX_REQUEST_BYTES:
        abort(_answer("rejected", 413))
    return MAX_REQUEST_BYTES


class GaugesFeedbackController(http.Controller):

    # auth="none" and save_session=False: an Odoo cookie gives no identity here
    # and no cookie is set. The proof in the Authorization header is the only
    # credential, so there is nothing for a cross-site request to borrow.
    @http.route(
        "/usl/gauges-feedback/v1", type="http", auth="none", methods=["POST"], csrf=False,
        cors="*", save_session=False, readonly=False, max_content_length=_admit,
    )
    def receive(self, **_ignored):
        try:
            return self._receive()
        except (OperationalError, ConcurrencyError):
            raise  # Odoo runs the request again after a conflict between two transactions
        except firebase.InvalidProof:
            answer = _answer("unauthenticated", 401)
        except (submission.InvalidSubmission, jpeg.InvalidImage):
            answer = _answer("rejected", 400)
        except firebase.KeysUnavailable:
            answer = _answer("unavailable", 503)
        except Exception as error:  # noqa: BLE001 - the text of the error may hold content
            _logger.error("Gauges feedback: the request failed (%s)", type(error).__name__)  # noqa: TRY400
            answer = _answer("unavailable", 503)
        request.env.cr.rollback()
        return answer

    def _receive(self):
        receipts = _receipts()
        policy = receipts._policy()
        if not policy:
            return _answer("unavailable", 503)
        scheme, _separator, token = request.httprequest.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise firebase.InvalidProof
        account = firebase.account_of(token, policy.firebase_project)
        received = submission.parse(request.httprequest.get_data(cache=True))
        status = receipts._receive(received, account, policy)
        reference = received.reference if status != "too_many" else None
        return _answer(status, STATUS_CODES[status], reference)
