"""HMAC-SHA256 request signatures shared by REST and WebSocket login.

The HMAC key is the raw 32-byte SHA-256 digest of the API secret UTF-8.
The signed message is the decimal Unix timestamp in milliseconds, the HTTP
method, the full path including any query string, and the raw body bytes.
An empty body contributes no bytes. The edge accepts a 5 second clock skew.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

# Largest clock difference the edge accepts (``MAX_CLOCK_SKEW_MS``).
MAX_CLOCK_SKEW_MS = 5_000


def sign_request(
    secret: str,
    timestamp_ms: int,
    method: str,
    path: str,
    body: bytes = b"",
) -> str:
    """Base64 HMAC-SHA256 of ``{timestamp_ms}{METHOD}{path}{body}``."""
    mac_key = hashlib.sha256(secret.encode("utf-8")).digest()
    message = f"{timestamp_ms}{method}{path}".encode("utf-8") + body
    digest = hmac.new(mac_key, message, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")
