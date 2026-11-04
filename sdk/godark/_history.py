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

from ._generated.gdx.sequencer.v1 import sequencer_pb2 as pb
from ._hpke import _SUITE

RECORD_DOMAIN = b"gdx-record/v1\0"
RECIPIENT_USER = 1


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
