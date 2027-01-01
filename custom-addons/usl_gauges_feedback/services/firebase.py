"""Check the proof that Firebase gives to a signed-in Gauges user.

Only Google's public signing keys are needed, so this service holds no secret.
"""
import json
import logging
import re
import threading
import time

import requests
from jose import JWTError, jwt

_logger = logging.getLogger(__name__)

KEYS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
ISSUER = "https://securetoken.google.com/"
PROJECT_PATTERN = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")

_ALGORITHM = "RS256"
_MAX_TOKEN = 4096
_MAX_KEYS_BYTES = 64 * 1024
_CLOCK_SKEW = 60
_TIMEOUT = (3, 5)
_KEEP_KEYS = 3600
_RETRY_AFTER = 30

_lock = threading.Lock()
_cache = {"keys": None, "until": 0.0}


class InvalidProof(Exception):
    """The caller did not prove that they are signed in to the app."""


class KeysUnavailable(Exception):
    """Google's keys cannot be read, so no proof can be checked."""


def account_of(token, project):
    """Return the Firebase account id that ``token`` proves for ``project``."""
    if not isinstance(token, str) or not token.isascii() or not 0 < len(token) <= _MAX_TOKEN:
        raise InvalidProof
    try:
        header = jwt.get_unverified_header(token)
    except JWTError as error:
        raise InvalidProof from error
    if header.get("alg") != _ALGORITHM or not isinstance(header.get("kid"), str):
        raise InvalidProof
    # An unknown key id is refused: refreshing for it would let any caller make
    # Odoo call Google. Google publishes a key before it signs with it.
    key = _signing_keys().get(header["kid"])
    if key is None:
        raise InvalidProof
    try:
        claims = jwt.decode(
            token, key, algorithms=[_ALGORITHM], audience=project, issuer=ISSUER + project,
            options={"leeway": _CLOCK_SKEW, "require_exp": True, "require_iat": True, "require_sub": True},
        )
    except JWTError as error:
        raise InvalidProof from error
    latest = time.time() + _CLOCK_SKEW
    for name in ("iat", "auth_time"):
        value = claims.get(name)
        if type(value) not in (int, float) or value > latest:
            raise InvalidProof
    account = claims.get("sub")
    if claims.get("aud") != project or not isinstance(account, str) or not 0 < len(account) <= 128:
        raise InvalidProof
    return account


def forget_keys():
    with _lock:
        _cache.update(keys=None, until=0.0)


def _signing_keys():
    with _lock:
        now = time.monotonic()
        if now >= _cache["until"]:
            try:
                keys, lifetime = _fetch_keys()
                _cache.update(keys=keys, until=now + lifetime)
            except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as error:
                _logger.warning("Gauges feedback: Google signing keys are unavailable (%s)", type(error).__name__)
                _cache.update(keys=None, until=now + _RETRY_AFTER)
        if not _cache["keys"]:
            raise KeysUnavailable
        return _cache["keys"]


def _fetch_keys():
    response = requests.get(KEYS_URL, timeout=_TIMEOUT, allow_redirects=False, stream=True)
    try:
        if response.status_code != 200:
            raise ValueError("unexpected status")
        body = b""
        for chunk in response.iter_content(8192):
            body += chunk
            if len(body) > _MAX_KEYS_BYTES:
                raise ValueError("answer too large")
    finally:
        response.close()
    keys = {
        key["kid"]: key for key in json.loads(body)["keys"]
        if key.get("kty") == "RSA" and key.get("alg", _ALGORITHM) == _ALGORITHM
    }
    if not keys:
        raise ValueError("no key")
    max_age = re.search(r"max-age=(\d{1,9})", response.headers.get("Cache-Control", ""))
    return keys, min(int(max_age[1]) if max_age else _RETRY_AFTER, _KEEP_KEYS) or _RETRY_AFTER
