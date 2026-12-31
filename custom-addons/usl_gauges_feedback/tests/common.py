import base64
import io
import json
import time
import uuid
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt
from PIL import Image

from odoo import Command

from odoo.addons.usl_gauges_feedback.models.intake_settings import (
    ACCOUNT_DAY_KEY,
    ACCOUNT_HOUR_KEY,
    ENABLED_KEY,
    FIREBASE_PROJECT_KEY,
    TOTAL_DAY_KEY,
    _create_service_identity,
    service_identity,
)
from odoo.addons.usl_gauges_feedback.services import firebase

FIREBASE_PROJECT = "demo-gauges"
KEY_ID = "synthetic-key"


def _private_pem():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


GOOGLE_PEM = _private_pem()
STRANGER_PEM = _private_pem()


def google_keys():
    public = jwk.construct(GOOGLE_PEM.decode(), "RS256").public_key().to_dict()
    public = {name: value.decode() if isinstance(value, bytes) else value for name, value in public.items()}
    return {"keys": [{**public, "kid": KEY_ID, "use": "sig", "alg": "RS256"}]}


class FakeGoogle:
    """Stands in for the one address the entry point may call."""

    def __init__(self):
        self.calls = []
        self.down = False

    def __call__(self, url, **kwargs):
        self.calls.append(url)
        if self.down:
            raise firebase.requests.ConnectionError("offline")
        response = firebase.requests.Response()
        response.status_code = 200
        response.headers["Cache-Control"] = "public, max-age=19000, must-revalidate"
        response.raw = io.BytesIO(json.dumps(google_keys()).encode())
        return response


def proof(uid="account-one", pem=GOOGLE_PEM, algorithm="RS256", kid=KEY_ID, **claims):
    now = int(time.time())
    values = {
        "iss": f"https://securetoken.google.com/{FIREBASE_PROJECT}",
        "aud": FIREBASE_PROJECT,
        "auth_time": now - 60,
        "iat": now - 30,
        "exp": now + 3600,
        "sub": uid,
        "user_id": uid,
        "email": "login@example.com",
        **claims,
    }
    values = {name: value for name, value in values.items() if value is not None}
    return jwt.encode(values, pem, algorithm=algorithm, headers={"kid": kid})


def picture(size=(320, 200), image_format="JPEG", colour=(200, 30, 30), **options):
    stream = io.BytesIO()
    Image.new("RGB", size, colour).save(stream, image_format, **options)
    return stream.getvalue()


def feedback(**values):
    body = {
        "reference": str(uuid.uuid4()),
        "kind": "problem",
        "message": "The gauge stays at zero.\nI tried twice.",
        "app_version": "2.4.0",
        "platform": "ios",
    }
    body.update(values)
    if isinstance(body.get("image_jpeg_base64"), bytes):
        body["image_jpeg_base64"] = base64.b64encode(body["image_jpeg_base64"]).decode()
    return body


class IntakeFixture:
    """A board, an open entry point and a synthetic Google. Mix into a test case."""

    @classmethod
    def prepare_intake(cls):
        cls.manager = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Board owner",
            "login": "gauges.board.owner",
            "email": "owner@example.com",
            "group_ids": [Command.set([cls.env.ref("project.group_project_manager").id])],
        })
        Project = cls.env["project.project"].with_context(mail_create_nolog=True)
        cls.env["project.project"].search([("usl_gauges_feedback_board", "=", True)]).usl_gauges_feedback_board = False
        cls.board = Project.create({
            "name": "Gauges fixture",
            "company_id": False,
            "user_id": cls.manager.id,
            "privacy_visibility": "portal",
            "usl_gauges_feedback_board": True,
            "type_ids": [
                Command.create({"name": "Fixture inbox", "sequence": 1}),
                Command.create({"name": "Fixture build", "sequence": 2}),
            ],
        })
        cls.inbox = cls.board.type_ids.sorted("sequence")[0]
        cls.build = cls.board.type_ids.sorted("sequence")[1]
        cls.other_board = Project.create({"name": "Other fixture board", "company_id": False})
        cls.parameters = cls.env["ir.config_parameter"].sudo()
        cls.parameters.set_bool(ENABLED_KEY, True)
        cls.parameters.set_str(FIREBASE_PROJECT_KEY, FIREBASE_PROJECT)
        cls.parameters.set_int(ACCOUNT_HOUR_KEY, 3)
        cls.parameters.set_int(ACCOUNT_DAY_KEY, 10)
        cls.parameters.set_int(TOTAL_DAY_KEY, 50)
        cls.env["usl.gauges.feedback.day"].search([]).unlink()
        cls.service = service_identity(cls.env) or _create_service_identity(cls.env)

    def start_google(self):
        firebase.forget_keys()
        self.google = FakeGoogle()
        patcher = patch.object(firebase.requests, "get", self.google)
        patcher.start()
        self.addCleanup(firebase.forget_keys)
        self.addCleanup(patcher.stop)

    def cards(self):
        return self.env["project.task"].search([("project_id", "=", self.board.id)])

    def capture(self, card):
        return self.env["ir.attachment"].search([("res_model", "=", "project.task"), ("res_id", "=", card.id)])
