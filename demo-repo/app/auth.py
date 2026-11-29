"""Authentication & JWT session helpers for DemoShop."""

import time
import hmac
import hashlib
import base64
import json


def verify_access_token(token: str, secret_key: str) -> dict | None:
    """Verify HMAC-signed token payload and expiration."""
    try:
        payload_b64, sig = token.split(".", 1)
        expected = hmac.new(secret_key.encode(), payload_b64.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + "=="))
        if payload.get("exp", 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None

