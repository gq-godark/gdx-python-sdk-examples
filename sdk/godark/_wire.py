"""Trading WebSocket binary frames (``TradingWsBinaryFrame``)."""

from __future__ import annotations

import base64
from enum import Enum
from typing import Any

from godark._generated.gdx.edge.v1 import edge_pb2

from ._hpke import WIRE_VERSION
from .enums import request_type_to_proto


class DecodedBinary(Enum):
    ENCRYPTED_PUSH = "encrypted_push"
    ENCRYPTED_ORDER = "encrypted_order"
    HPKE_SETUP = "hpke_setup"
    HPKE_SETUP_REPLY = "hpke_setup_reply"
    IGNORED = "ignored"


def encode_hpke_setup(account: bytes, conn_id: int, encapped_key: bytes) -> bytes:
    frame = edge_pb2.TradingWsBinaryFrame()
    frame.hpke_setup.account = account
    frame.hpke_setup.conn_id = conn_id
    frame.hpke_setup.encapped_key = encapped_key
    return frame.SerializeToString()


def encode_hpke_setup_reply(conn_id: int, established: bool) -> bytes:
    frame = edge_pb2.TradingWsBinaryFrame()
    frame.hpke_setup_reply.conn_id = conn_id
    frame.hpke_setup_reply.established = established
    return frame.SerializeToString()


def encrypted_order_request(
    header: edge_pb2.RequestHeader, encrypted_body: bytes
) -> edge_pb2.EncryptedEdgeRequest:
    return edge_pb2.EncryptedEdgeRequest(
        version=WIRE_VERSION,
        header=header,
        encrypted_body=encrypted_body,
    )


def encode_encrypted_order(req: edge_pb2.EncryptedEdgeRequest) -> bytes:
    frame = edge_pb2.TradingWsBinaryFrame()
    frame.encrypted_order.CopyFrom(req)
    return frame.SerializeToString()


def encode_encrypted_push(resp: edge_pb2.EncryptedEdgeResponse) -> bytes:
    frame = edge_pb2.TradingWsBinaryFrame()
    frame.encrypted_push.CopyFrom(resp)
    return frame.SerializeToString()


_MESSAGE_TYPE_NAMES = {
    1: "order_update",
    2: "system_health",
    3: "ack",
    4: "open_orders_snapshot",
    5: "positions_snapshot",
    6: "balance_and_position",
    7: "account_summary_update",
    8: "mass_quote_ack",
    9: "batch_cancel_ack",
    10: "batch_modify_ack",
    11: "tpsl_update",
    12: "leverage_settings",
    13: "cancel_all_ack",
    14: "close_all_ack",
    15: "reverse_ack",
    16: "tpsl_ack",
    17: "get_order",
}


def encrypted_push_to_json(push: edge_pb2.EncryptedEdgeResponse) -> dict[str, Any] | None:
    if not push.HasField("header"):
        return None
    h = push.header
    message_type = _MESSAGE_TYPE_NAMES.get(h.message_type, "unknown")
    if not h.correlation_id:
        corr: str | None = None
    else:
        buf = bytearray(16)
        raw = h.correlation_id
        n = min(len(raw), 16)
        # Right-align the last n bytes, matching the JS encrypted-push decoder.
        buf[16 - n :] = raw[-n:]
        corr = f"{int.from_bytes(buf, 'big'):032x}"
    return {
        "type": "encrypted_push",
        "message_type": message_type,
        "encrypted_body": base64.b64encode(push.encrypted_body).decode("ascii"),
        "nonce": h.nonce,
        "fencing_epoch": h.fencing_epoch,
        "correlation_id": corr,
        "session_seq": h.session_seq,
        "conn_id": h.conn_id,
        "body_length": h.body_length,
    }


def decode_binary_frame(data: bytes) -> tuple[DecodedBinary, Any]:
    from google.protobuf.message import DecodeError

    frame = edge_pb2.TradingWsBinaryFrame()
    try:
        frame.ParseFromString(data)
    except DecodeError:
        return DecodedBinary.IGNORED, None
    body = frame.WhichOneof("body")
    if body == "encrypted_push":
        return DecodedBinary.ENCRYPTED_PUSH, frame.encrypted_push
    if body == "hpke_setup_reply":
        return DecodedBinary.HPKE_SETUP_REPLY, frame.hpke_setup_reply
    if body == "encrypted_order":
        return DecodedBinary.ENCRYPTED_ORDER, frame.encrypted_order
    if body == "hpke_setup":
        return DecodedBinary.HPKE_SETUP, frame.hpke_setup
    return DecodedBinary.IGNORED, None


def build_request_header(
    *,
    account: bytes,
    symbol_id: int | None,
    request_type_str: str,
    nonce: int,
    body_length: int,
    correlation_id: bytes,
    conn_id: int,
) -> edge_pb2.RequestHeader:
    """Cleartext header of an encrypted request. Its serialized bytes are the AAD.

    ``symbol_id`` is the partition key from :func:`godark.enums.header_symbol_for`;
    ``None`` leaves it unset for the account lane.
    """
    header = edge_pb2.RequestHeader(
        account=account,
        request_type=request_type_to_proto(request_type_str),
        nonce=nonce,
        body_length=body_length,
        correlation_id=correlation_id,
        conn_id=conn_id,
    )
    if symbol_id is not None:
        header.symbol_id = symbol_id
    return header
