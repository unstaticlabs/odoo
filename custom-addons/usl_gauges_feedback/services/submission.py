"""Read one feedback request: a closed list of fields, bounded and plain."""
import base64
import binascii
import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass

from .jpeg import MAX_BYTES

KINDS = ("problem", "idea", "other")
PLATFORMS = ("ios", "android", "web")

_REFERENCE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_JOINERS = "\u200c\u200d"  # emoji and several scripts need them
_LINE_ENDS = re.compile(r"\r\n?|[\u2028\u2029]")
# These can carry a hidden message. The basic selectors, up to U+FE0F, stay for emoji.
_HIDDEN_SELECTORS = re.compile(r"[\U000e0100-\U000e01ef]")


class InvalidSubmission(Exception):
    """The request does not follow the contract."""


@dataclass(frozen=True)
class Submission:
    reference: str
    kind: str
    message: str
    app_version: str
    platform: str
    email: str
    include_support_code: bool
    error_text: str
    image: bytes | None

    @property
    def fingerprint(self):
        content = asdict(self)
        content["image"] = self.image is not None and hashlib.sha256(self.image).hexdigest()
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def parse(body):
    """Return the ``Submission`` in ``body``. Fields outside the contract are ignored."""
    try:
        fields = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise InvalidSubmission from error
    if not isinstance(fields, dict):
        raise InvalidSubmission
    reference = fields.get("reference")
    if not isinstance(reference, str) or not _REFERENCE.fullmatch(reference.lower()):
        raise InvalidSubmission
    support_code = fields.get("include_account_id")
    if support_code is not None and not isinstance(support_code, bool):
        raise InvalidSubmission
    return Submission(
        reference=reference.lower(),
        kind=_choice(fields.get("kind"), KINDS),
        message=_text(fields.get("message"), 4000, required=True),
        app_version=_line(fields.get("app_version"), 32, required=True),
        platform=_choice(fields.get("platform"), PLATFORMS),
        email=_line(fields.get("email"), 254),
        include_support_code=bool(support_code),
        error_text=_text(fields.get("error_text"), 2000),
        image=_image(fields.get("image_jpeg_base64")),
    )


def _choice(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise InvalidSubmission
    return value


def _text(value, limit, required=False):
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise InvalidSubmission
    value = _HIDDEN_SELECTORS.sub("", _LINE_ENDS.sub("\n", value))
    # Categories C*: control, format (direction marks, tags), surrogate.
    value = "".join(
        letter for letter in value
        if letter in "\n\t" or letter in _JOINERS or unicodedata.category(letter) not in ("Cc", "Cf", "Cs")
    ).strip()
    if len(value) > limit or (required and not value):
        raise InvalidSubmission
    return value


def _line(value, limit, required=False):
    # The words are joined before the check, so that a line feed is not free.
    return _text(" ".join(value.split()) if isinstance(value, str) else value, limit, required)


def _image(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > (MAX_BYTES + 2) // 3 * 4:
        raise InvalidSubmission
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise InvalidSubmission from error
    if len(data) > MAX_BYTES:
        raise InvalidSubmission
    return data
