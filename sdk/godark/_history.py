"""Open sealed order history. The edge returns base64 `SealedRecord` envelopes.

The viewing private key stays with the caller. This module opens the HPKE
content key and the AES-256-GCM body. The byte layout matches the sequencer
(`gdx-record/v1`).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pyhpke.keys.x25519_key import X25519Key

from ._hpke import _SUITE
from ._proto import sequencer_pb2 as pb

RECORD_DOMAIN = b"gdx-record/v1\0"
RECIPIENT_USER = 1

VIEWING_KEY_HRP = "gdxview"
VIEWING_KEY_FORMAT = 1
_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32M_CONST = 0x2BC830A3


@dataclass(frozen=True)
class ViewingKey:
    """A viewing key exported from the web app (Settings, Encryption).

    It opens every record sealed to ``key_version`` and cannot trade.
    """

    account: bytes
    key_version: int
    private_key: bytes


def _bech32_polymod(values: list[int]) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def _bech32m_decode(text: str) -> tuple[str, bytes]:
    """BIP-350 bech32m decode without the 90-character limit."""
    if text != text.lower() and text != text.upper():
        raise ValueError("viewing key mixes upper and lower case")
    text = text.lower()
    pos = text.rfind("1")
    if pos < 1 or pos + 7 > len(text):
        raise ValueError("viewing key is not bech32m")
    hrp, data = text[:pos], text[pos + 1 :]
    try:
        words = [_BECH32_CHARSET.index(c) for c in data]
    except ValueError:
        raise ValueError("viewing key has a character outside bech32m") from None
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    if _bech32_polymod(expanded + words) != _BECH32M_CONST:
        raise ValueError("viewing key checksum does not match")
    acc, bits, out = 0, 0, bytearray()
    for w in words[:-6]:
        acc = (acc << 5) | w
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    if bits >= 5 or (acc & ((1 << bits) - 1)):
        raise ValueError("viewing key has bad padding")
    return hrp, bytes(out)


def parse_viewing_key(text: str) -> ViewingKey:
    """Parse the ``gdxview1...`` text: format | account | key_version (u32 BE) | key."""
    hrp, payload = _bech32m_decode(text.strip())
    if hrp != VIEWING_KEY_HRP or len(payload) != 69 or payload[0] != VIEWING_KEY_FORMAT:
        raise ValueError("not a GoDark viewing key")
    return ViewingKey(
        account=payload[1:33],
        key_version=int.from_bytes(payload[33:37], "big"),
        private_key=payload[37:],
    )


def record_aad(account: bytes, kind: int, log_offset: int, key_version: int) -> bytes:
    if len(account) != 32:
        raise ValueError("account must be 32 bytes")
    return (
        RECORD_DOMAIN
        + account
        + int(kind).to_bytes(4, "big")
        + int(log_offset).to_bytes(8, "big")
        + int(key_version).to_bytes(4, "big")
    )


def recipient_info(account: bytes, recipient: int = RECIPIENT_USER) -> bytes:
    if len(account) != 32:
        raise ValueError("account must be 32 bytes")
    return RECORD_DOMAIN + account + int(recipient).to_bytes(4, "big")


def open_sealed_record(envelope: bytes, viewing_private_key: bytes) -> bytes:
    """Plaintext inside one `SealedRecord`. The private key is 32 raw bytes."""
    if len(viewing_private_key) != 32:
        raise ValueError("viewing private key must be 32 bytes")
    record = pb.SealedRecord()
    record.ParseFromString(envelope)
    recipient = next((r for r in record.recipients if r.kind == pb.RECIPIENT_KIND_USER), None)
    if recipient is None:
        raise ValueError("record has no key for this account")
    aad = record_aad(record.account, record.kind, record.log_offset, record.key_version)
    info = recipient_info(record.account, RECIPIENT_USER)
    sk = X25519Key.from_private_bytes(viewing_private_key)
    ctx = _SUITE.create_recipient_context(recipient.encapped_key, sk, info=info)
    content_key = ctx.open(recipient.wrapped_key, aad=aad)
    return AESGCM(content_key).decrypt(record.nonce, record.ciphertext, aad)


def open_order_history(envelope: bytes, viewing_private_key: bytes) -> pb.OrderHistoryRow:
    row = pb.OrderHistoryRow()
    row.ParseFromString(open_sealed_record(envelope, viewing_private_key))
    return row


@dataclass(frozen=True)
class HistoryPage:
    """One page from `GET /api/v1/history/records`. Records are raw envelopes."""

    records: tuple[bytes, ...]
    next_cursor: str | None


def page_from_json(body: dict) -> HistoryPage:
    raw = body.get("records")
    if not isinstance(raw, list):
        raise ValueError("history response has no records array")
    cursor = body.get("next_cursor")
    return HistoryPage(
        records=tuple(base64.b64decode(item) for item in raw),
        next_cursor=cursor if isinstance(cursor, str) and cursor else None,
    )
