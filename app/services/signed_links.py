"""Short-lived signed tokens for links in emails.

Each token is bound to one purpose and carries only the ids that purpose
needs. They are not access tokens: the API's bearer authentication never
accepts them, so a forwarded email gives no access to anyone's account.
"""

import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

from app.config import get_settings


class InvalidLink(Exception):
    pass


def _key(purpose: str) -> bytes:
    secret = get_settings().SECRET_KEY.encode()
    return hmac.new(secret, f"signed-link:{purpose}".encode(), hashlib.sha256).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(purpose: str, claims: dict[str, str], valid_for: timedelta) -> str:
    expires = int((datetime.now(timezone.utc) + valid_for).timestamp())
    body = _b64(json.dumps({**claims, "x": expires}, separators=(",", ":")).encode())
    mac = hmac.new(_key(purpose), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def verify(purpose: str, token: str) -> dict[str, str]:
    try:
        body, mac = token.split(".")
        expected = hmac.new(_key(purpose), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(mac)):
            raise InvalidLink("bad signature")
        claims = json.loads(_unb64(body))
    except (ValueError, TypeError) as exc:
        raise InvalidLink("malformed link") from exc
    if claims.pop("x", 0) < datetime.now(timezone.utc).timestamp():
        raise InvalidLink("expired link")
    return claims
