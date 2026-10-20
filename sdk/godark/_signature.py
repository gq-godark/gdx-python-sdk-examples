"""Ed25519 request signatures shared by REST and WebSocket login.

The signed message is the decimal Unix timestamp in milliseconds, the HTTP
method, the full path including any query string, and the raw body bytes.
An empty body contributes no bytes. The edge accepts a 5 second clock skew.
The private key is a PKCS#8 PEM string or a path to that file.
"""

from __future__ import annotations

import base64
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

# Largest clock difference the edge accepts (``MAX_CLOCK_SKEW_MS``).
MAX_CLOCK_SKEW_MS = 5_000


def load_private_key(material: str) -> Ed25519PrivateKey:
    """Load an Ed25519 PKCS#8 PEM from a string or a filesystem path.

    A one-line PEM with literal ``\\n`` escapes (common in ``.env`` files) is
    accepted.
    """
    text = material.strip()
    if not text:
        raise ValueError("private_key is empty")
    if "BEGIN " in text:
        if "\n" not in text:
            text = text.replace("\\n", "\n")
        pem = text.encode("utf-8")
    else:
        path = Path(text).expanduser()
        if not path.is_file():
            raise ValueError("private_key must be a PKCS#8 PEM string or a path to one")
        pem = path.read_bytes()
    try:
        key = load_pem_private_key(pem, password=None)
    except ValueError:
        # The edge writes PKCS#8 v2 (seed plus public key). Some cryptography
        # builds reject that as extra data. The seed is still the 32 bytes
        # after the Ed25519 algorithm id.
        key = _ed25519_from_pkcs8_v2(pem)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("private_key must be an Ed25519 PKCS#8 PEM")
    return key


def _ed25519_from_pkcs8_v2(pem: bytes) -> Ed25519PrivateKey:
    body = pem.decode("ascii", errors="ignore")
    b64 = "".join(line for line in body.splitlines() if line and not line.startswith("-----"))
    der = base64.b64decode(b64)
    marker = bytes.fromhex("06032b657004220420")
    at = der.find(marker)
    if at < 0 or len(der) < at + len(marker) + 32:
        raise ValueError("private_key must be an Ed25519 PKCS#8 PEM")
    seed = der[at + len(marker) : at + len(marker) + 32]
    return Ed25519PrivateKey.from_private_bytes(seed)


def sign_request(
    private_key: Ed25519PrivateKey,
    timestamp_ms: int,
    method: str,
    path: str,
    body: bytes = b"",
) -> str:
    """Base64 Ed25519 signature of ``{timestamp_ms}{METHOD}{path}{body}``."""
    message = f"{timestamp_ms}{method}{path}".encode() + body
    return base64.b64encode(private_key.sign(message)).decode("ascii")
