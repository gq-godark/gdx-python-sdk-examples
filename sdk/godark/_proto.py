"""Bridge between clean Python types and wire protobuf messages."""

from __future__ import annotations

import os
import re
import sys
import uuid
from typing import Any, TypeAlias

_GENERATED_DIR = os.path.join(os.path.dirname(__file__), "_generated")
if _GENERATED_DIR not in sys.path:
    sys.path.insert(0, _GENERATED_DIR)

from gdx.edge.v1 import edge_pb2  # noqa: E402
from gdx.health.v1 import health_pb2  # noqa: E402
from gdx.sequencer.v1 import sequencer_pb2  # noqa: E402

from . import _identity  # noqa: E402
from ._decimal import format_decimal  # noqa: E402
from ._symbols import InstrumentDecimals  # noqa: E402
from .enums import (  # noqa: E402
    _CANCEL_REASON_FROM_PROTO,
    _ORDER_STATUS_FROM_PROTO,
    _ORDER_TYPE_FROM_PROTO,
    _ORDER_TYPE_TO_PROTO,
    _ORDER_UPDATE_TYPE_FROM_PROTO,
    _REQUEST_TYPE_TO_PROTO,
    _RESPONSE_MESSAGE_TYPE_TO_PROTO,
    _SIDE_FROM_PROTO,
    _SIDE_TO_PROTO,
    _STP_MODE_TO_PROTO,
    _TIME_IN_FORCE_FROM_PROTO,
    _TIME_IN_FORCE_TO_PROTO,
    Side,
)

# Offline-safe defaults when callers omit instrument scale (unit tests).
_DEFAULT_SCALE = InstrumentDecimals(price_decimals=8, quantity_decimals=8)
from .types import (  # noqa: E402
    AccountSummary,
    AccountSummaryUpdate,
    BalanceUpdate,
    FundingRateUpdate,
    LeverageSetting,
    LeverageSettings,
    OpenOrderRow,
    OpenOrdersSnapshot,
    OrderRow,
    OrderUpdate,
    PlaceOrderOptions,
    PositionRow,
    PositionsSnapshot,
    PositionsSnapshotSource,
    PositionUpdate,
    SystemHealthUpdate,
    UnknownSequencerPush,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _correlation_id_to_int(raw: bytes) -> int:
    """Convert little-endian sequencer correlation bytes to an integer."""
    if not raw:
        return 0
    return int.from_bytes(raw, "little")


def correlation_id_body_bytes(canonical: bytes | None) -> bytes:
    """Convert canonical big-endian u128 bytes to sequencer-body little-endian."""
    return bytes(reversed(canonical)) if canonical else b""


def response_correlation_id_bytes(value: Any) -> bytes:
    """Parse an edge JSON correlation id into canonical 16-byte big-endian bytes."""
    if value is None or value == 0 or value == "":
        return b""
    try:
        if isinstance(value, int):
            parsed = value
        else:
            raw = str(value).strip()
            if "-" in raw:
                return uuid.UUID(raw).bytes
            parsed = int(raw, 10 if raw.isdigit() else 16)
        if parsed <= 0 or parsed.bit_length() > 128:
            return b""
        return parsed.to_bytes(16, "big")
    except (ValueError, TypeError, OverflowError):
        return b""


# Legacy NodeResponse oneof field numbers (pre hotpath-edge-frames REST replies).
_LEGACY_NODE_RESPONSE_FIELD_NUM: dict[str, int] = {
    "ack": 1,
    "fill": 2,
    "open_orders_snapshot": 3,
    "node_ready": 4,
    "mass_quote_ack": 5,
    "batch_cancel_ack": 6,
    "batch_modify_ack": 7,
    "positions_snapshot": 8,
    "account_summary_update": 9,
    "cancel_all_ack": 10,
    "close_all_ack": 11,
    "reverse_ack": 12,
}
_LEGACY_NODE_RESPONSE_FIELD_NAME: dict[int, str] = {
    v: k for k, v in _LEGACY_NODE_RESPONSE_FIELD_NUM.items()
}


def _read_varint(data: bytes, i: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while i < len(data):
        b = data[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, i
        shift += 7
        if shift >= 64:
            raise ValueError("varint overflow")
    raise ValueError("truncated varint")


def _write_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def wrap_legacy_node_response(variant: str, inner: bytes) -> bytes:
    """Wrap ``inner`` as a legacy ``NodeResponse`` oneof (test / mock helper)."""
    field_num = _LEGACY_NODE_RESPONSE_FIELD_NUM[variant]
    tag = (field_num << 3) | 2
    return bytes([tag]) + _write_varint(len(inner)) + inner


def _unwrap_legacy_node_response(data: bytes) -> tuple[str, bytes] | None:
    """If ``data`` is a legacy ``NodeResponse`` wrapper, return ``(variant, inner)``."""
    if not data:
        return None
    tag = data[0]
    wire_type = tag & 0x07
    field_num = tag >> 3
    variant = _LEGACY_NODE_RESPONSE_FIELD_NAME.get(field_num)
    if variant is None or wire_type != 2:
        return None
    try:
        length, i = _read_varint(data, 1)
    except ValueError:
        return None
    end = i + length
    if end != len(data):
        return None
    return variant, data[i:end]


def _resolve_rest_payload(data: bytes, expected: str | None = None) -> tuple[str, bytes]:
    """Return ``(variant, payload_bytes)`` for REST HPKE plaintext.

    A bare ``GetOrderReply`` starts with length-delimited field 2, which is also
    the legacy ``NodeResponse`` fill slot. Do not unwrap that collision.
    """
    if expected == "get_order":
        return expected, data
    unwrapped = _unwrap_legacy_node_response(data)
    if unwrapped is not None:
        return unwrapped
    if expected:
        return expected, data
    return "ack", data


def _parse_snapshot_variant(
    variant: str, payload: bytes, *, full_data: bytes | None = None
) -> tuple[str, Any]:
    if variant == "open_orders_snapshot":
        msg = sequencer_pb2.OpenOrdersSnapshot()
        msg.ParseFromString(payload)
        return "open_orders_snapshot", parse_open_orders_snapshot_proto(msg)
    if variant == "positions_snapshot":
        msg = sequencer_pb2.PositionsSnapshot()
        msg.ParseFromString(payload)
        return "positions_snapshot", parse_positions_snapshot_proto(msg)
    if variant in ("account_summary_update", "account_margin_update", "account_update"):
        msg = sequencer_pb2.AccountSummaryUpdate()
        msg.ParseFromString(payload)
        return "account_summary_update", parse_account_summary_update_proto(msg)
    if variant == "get_order":
        msg = sequencer_pb2.GetOrderReply()
        msg.ParseFromString(payload)
        return "get_order", parse_get_order_reply_proto(msg)
    if variant == "ack":
        return "ack", parse_node_response(full_data if full_data is not None else payload)
    return variant or "unknown", {"type": variant or "unknown"}


def _decode_rest_variant(variant: str, payload: bytes, *, full_data: bytes) -> tuple[str, Any]:
    count_ack_configs: dict[str, tuple[type, str, str]] = {
        "cancel_all_ack": (sequencer_pb2.CancelAllAck, "cancelled", "cancelled_order_ids"),
        "close_all_ack": (sequencer_pb2.CloseAllAck, "closed", "close_order_ids"),
        "reverse_ack": (sequencer_pb2.ReverseAck, "reversed", "reverse_order_ids"),
    }
    if variant in count_ack_configs:
        cls, count_field, ids_field = count_ack_configs[variant]
        msg = cls()
        msg.ParseFromString(payload)
        return variant, _parse_count_ack_message(
            variant, msg, count_field=count_field, ids_field=ids_field
        )
    return _parse_snapshot_variant(variant, payload, full_data=full_data)


def _parse_node_response_with_expected(data: bytes, expected: str | None) -> tuple[str, Any]:
    variant, payload = _resolve_rest_payload(data, expected)
    try:
        return _decode_rest_variant(variant, payload, full_data=data)
    except Exception:
        if expected and expected != variant:
            return _decode_rest_variant(expected, data, full_data=data)
        raise


def _account_bytes_to_str(raw: bytes) -> str:
    """Convert 32 account bytes to canonical base58."""
    if len(raw) == _identity.ACCOUNT_LEN:
        return _identity.bytes_to_account(raw)
    return ""


# Maximum legs / ids accepted in a single mass-quote, batch-cancel, or
# batch-modify request. The node fans batches out at ~constant MPC cost only up
# to this bound; larger batches are rejected client-side before hitting the wire.
_MAX_BATCH_LEGS = 20


# ---------------------------------------------------------------------------
# Builders – Python values → serialized protobuf bytes
# ---------------------------------------------------------------------------


def build_place_order_proto(
    symbol_id: int,
    side: str,
    order_type: str,
    quantity: str | None,
    account: bytes,
    price: str | None = None,
    time_in_force: str = "GTC",
    aon: bool = False,
    min_fill_size: str | None = None,
    expiry_time: int | None = None,
    correlation_id_bytes: bytes | None = None,
    options: PlaceOrderOptions | None = None,
    timestamp: int = 0,
    scale: InstrumentDecimals | None = None,
    client_order_id: str | None = None,
) -> bytes:
    """Build a bare PlaceOrderInput for HPKE sealing; return serialized bytes."""
    del timestamp  # legacy param; PlaceOrderInput no longer carries timestamp
    scale = scale or _DEFAULT_SCALE
    opts = options or PlaceOrderOptions()
    if (quantity is None) == (opts.quote_notional is None):
        raise ValueError("exactly one of quantity or options.quote_notional is required")
    if aon and min_fill_size is None:
        if quantity is None:
            raise ValueError("aon requires base quantity, not quote_notional")
        min_fill_size = quantity
    stp = opts.stp_mode.value if hasattr(opts.stp_mode, "value") else str(opts.stp_mode)
    place = sequencer_pb2.PlaceOrderInput(
        symbol_id=symbol_id,
        side=_SIDE_TO_PROTO[side if isinstance(side, str) else side.value],
        order_type=_ORDER_TYPE_TO_PROTO[
            order_type if isinstance(order_type, str) else order_type.value
        ],
        time_in_force=_TIME_IN_FORCE_TO_PROTO[
            time_in_force if isinstance(time_in_force, str) else time_in_force.value
        ],
        account=account,
        stp_mode=_STP_MODE_TO_PROTO.get(stp, 0),
        reduce_only=opts.reduce_only,
        post_only=opts.post_only,
    )
    if quantity is not None:
        place.quantity = format_decimal(quantity, scale.quantity_decimals)
    if opts.quote_notional is not None:
        place.quote_notional = format_decimal(opts.quote_notional, scale.price_decimals)
    if price is not None:
        place.price = format_decimal(price, scale.price_decimals)
    if min_fill_size is not None:
        place.min_fill_size = format_decimal(min_fill_size, scale.quantity_decimals)
    if expiry_time is not None:
        place.expiry_time = expiry_time
    if correlation_id_bytes is not None:
        place.correlation_id = correlation_id_body_bytes(correlation_id_bytes)
    if opts.peg_offset_bps is not None:
        place.peg_offset_bps = opts.peg_offset_bps
    if opts.trigger_price is not None:
        place.trigger_price = format_decimal(opts.trigger_price, scale.price_decimals)
    if opts.take_profit_price is not None:
        place.take_profit_price = format_decimal(opts.take_profit_price, scale.price_decimals)
    if opts.stop_loss_price is not None:
        place.stop_loss_price = format_decimal(opts.stop_loss_price, scale.price_decimals)
    if opts.slippage_bps is not None:
        place.slippage_bps = opts.slippage_bps
    coid = normalize_client_order_id(client_order_id)
    if coid is not None:
        place.client_order_id = coid

    return place.SerializeToString()


_CLIENT_ORDER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def normalize_client_order_id(value: str | None) -> str | None:
    """Trim and check a client order id.

    ``None`` means omitted. A present value that is blank after trim, longer
    than 64 characters, or outside ``[A-Za-z0-9_-]`` raises ``ValueError``.
    """
    if value is None:
        return None
    coid = str(value).strip()
    if not coid:
        raise ValueError("client_order_id must not be blank")
    if not _CLIENT_ORDER_ID_RE.fullmatch(coid):
        raise ValueError("client_order_id must be 1..=64 characters of [A-Za-z0-9_-]")
    return coid


def require_client_order_id(value: str | None) -> str:
    """Like :func:`normalize_client_order_id`, but the id is required."""
    coid = normalize_client_order_id(value)
    if coid is None:
        raise ValueError("client_order_id is required")
    return coid


def build_cancel_order_proto(
    order_id: int,
    account: bytes,
    symbol_id: int,
    correlation_id_bytes: bytes,
) -> bytes:
    """Build a bare CancelOrderInput for HPKE sealing; return serialized bytes."""
    cancel = sequencer_pb2.CancelOrderInput(
        order_id=order_id,
        symbol_id=symbol_id,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
        account=account,
    )
    return cancel.SerializeToString()


def build_modify_order_proto(
    order_id: int,
    account: bytes,
    symbol_id: int,
    new_price: str | None = None,
    new_quantity: str | None = None,
    new_trigger_price: str | None = None,
    correlation_id_bytes: bytes = b"",
    scale: InstrumentDecimals | None = None,
) -> bytes:
    """Build a bare ModifyOrderInput for HPKE sealing; return serialized bytes."""
    scale = scale or _DEFAULT_SCALE
    modify = sequencer_pb2.ModifyOrderInput(
        order_id=order_id,
        symbol_id=symbol_id,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
        account=account,
    )
    if new_price is not None:
        modify.new_price = format_decimal(new_price, scale.price_decimals)
    if new_quantity is not None:
        modify.new_quantity = format_decimal(new_quantity, scale.quantity_decimals)
    if new_trigger_price is not None:
        modify.new_trigger_price = format_decimal(new_trigger_price, scale.price_decimals)

    return modify.SerializeToString()


def build_get_open_orders_proto(account: bytes, correlation_id_bytes: bytes = b"") -> bytes:
    """Build a bare GetOpenOrdersRequest for HPKE sealing."""
    inner = sequencer_pb2.GetOpenOrdersRequest(
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    return inner.SerializeToString()


def build_get_positions_proto(account: bytes, correlation_id_bytes: bytes = b"") -> bytes:
    """Build a bare GetPositionsRequest for HPKE sealing."""
    inner = sequencer_pb2.GetPositionsRequest(
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    return inner.SerializeToString()


def build_get_order_proto(
    account: bytes,
    correlation_id_bytes: bytes = b"",
    *,
    order_id: int = 0,
    client_order_id: str | None = None,
) -> bytes:
    """Build a bare GetOrderRequest. Exactly one selector is set."""
    has_id = order_id != 0
    client_id = normalize_client_order_id(client_order_id) or ""
    has_client = bool(client_id)
    if has_id == has_client:
        raise ValueError("get order requires exactly one of order_id or client_order_id")
    req = sequencer_pb2.GetOrderRequest(
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    if has_client:
        req.client_order_id = client_id
    else:
        req.order_id = order_id
    return req.SerializeToString()


def build_get_account_proto(account: bytes, correlation_id_bytes: bytes = b"") -> bytes:
    """Build a bare GetAccountRequest for HPKE sealing."""
    inner = sequencer_pb2.GetAccountRequest(
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    return inner.SerializeToString()


def build_update_leverage_proto(
    account: bytes,
    symbol_id: int,
    leverage: int,
    correlation_id_bytes: bytes = b"",
) -> bytes:
    """Build a bare UpdateLeverageRequest for HPKE sealing; return serialized bytes."""
    lev = max(1, int(leverage))
    update = sequencer_pb2.UpdateLeverageRequest(
        account=account,
        symbol_id=symbol_id,
        leverage=lev,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    return update.SerializeToString()


def build_cancel_all_proto(
    symbol_id: int | None,
    account: bytes,
    correlation_id_bytes: bytes,
) -> bytes:
    """Build a bare CancelAllInput for HPKE sealing."""
    cancel_all = sequencer_pb2.CancelAllInput(
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    if symbol_id is not None:
        cancel_all.symbol_id = symbol_id
    return cancel_all.SerializeToString()


def build_close_all_proto(
    symbol_id: int | None,
    account: bytes,
    correlation_id_bytes: bytes,
) -> bytes:
    """Build a bare CloseAllInput for HPKE sealing."""
    close_all = sequencer_pb2.CloseAllInput(
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    if symbol_id is not None:
        close_all.symbol_id = symbol_id
    return close_all.SerializeToString()


def build_reverse_proto(
    symbol_id: int,
    account: bytes,
    correlation_id_bytes: bytes,
) -> bytes:
    """Build a bare ReverseInput for HPKE sealing."""
    reverse = sequencer_pb2.ReverseInput(
        symbol_id=symbol_id,
        account=account,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    return reverse.SerializeToString()


def build_amend_tpsl_proto(
    account: bytes,
    order_id: int,
    correlation_id_bytes: bytes,
    *,
    take_profit_price: str | None = None,
    stop_loss_price: str | None = None,
    symbol_id: int | None = None,
    position_side: str | Side | None = None,
    scale: InstrumentDecimals | None = None,
) -> bytes:
    """Build a bare AmendTpslRequest for HPKE sealing."""
    scale = scale or _DEFAULT_SCALE
    amend = sequencer_pb2.AmendTpslRequest(
        account=account,
        order_id=order_id,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    if take_profit_price is not None:
        amend.take_profit_price = format_decimal(take_profit_price, scale.price_decimals)
    if stop_loss_price is not None:
        amend.stop_loss_price = format_decimal(stop_loss_price, scale.price_decimals)
    if symbol_id is not None:
        amend.symbol_id = symbol_id
    if position_side is not None:
        side = position_side if isinstance(position_side, str) else position_side.value
        amend.position_side = _SIDE_TO_PROTO[side]
    return amend.SerializeToString()


def build_cancel_tpsl_proto(
    account: bytes,
    order_id: int,
    correlation_id_bytes: bytes,
    *,
    symbol_id: int | None = None,
    position_side: str | Side | None = None,
) -> bytes:
    """Build a bare CancelTpslRequest for HPKE sealing."""
    cancel = sequencer_pb2.CancelTpslRequest(
        account=account,
        order_id=order_id,
        correlation_id=correlation_id_body_bytes(correlation_id_bytes),
    )
    if symbol_id is not None:
        cancel.symbol_id = symbol_id
    if position_side is not None:
        side = position_side if isinstance(position_side, str) else position_side.value
        cancel.position_side = _SIDE_TO_PROTO[side]
    return cancel.SerializeToString()


def build_mass_quote_proto(
    symbol_id: int,
    account: bytes,
    legs: list[dict[str, Any]],
    correlation_id_bytes: bytes | None = None,
    leverage: int = 1,
    post_only: bool | None = None,
    scale: InstrumentDecimals | None = None,
) -> bytes:
    """Build a bare MassQuoteInput for HPKE sealing; return serialized bytes.

    Each leg dict supports: ``side`` (str/Side), ``price`` (decimal str),
    ``quantity`` (decimal str), ``cancel_order_id`` (int|None, 0/None = pure
    place), ``time_in_force`` (str, default GTC), ``expiry_time`` (int|None),
    ``correlation_id`` (bytes|None).

    ``post_only`` is the batch-level flag: ``None`` encodes post-only (``True``);
    ``False`` enables the relaxed path where a crossing leg takes liquidity up
    to its limit and rests the remainder.

    Raises ``ValueError`` if ``legs`` is empty or has more than 20 entries.
    """
    del leverage  # legacy param; MassQuoteInput no longer carries leverage
    scale = scale or _DEFAULT_SCALE
    if not legs:
        raise ValueError("mass quote requires at least one leg")
    if len(legs) > _MAX_BATCH_LEGS:
        raise ValueError(f"mass quote accepts at most {_MAX_BATCH_LEGS} legs, got {len(legs)}")
    mq = sequencer_pb2.MassQuoteInput(
        symbol_id=symbol_id,
        account=account,
    )
    if correlation_id_bytes is not None:
        mq.correlation_id = correlation_id_body_bytes(correlation_id_bytes)
    mq.post_only = True if post_only is None else post_only

    for leg in legs:
        side = leg["side"]
        tif = leg.get("time_in_force", "GTC")
        pb_leg = mq.legs.add()
        pb_leg.side = _SIDE_TO_PROTO[side if isinstance(side, str) else side.value]
        pb_leg.price = format_decimal(leg["price"], scale.price_decimals)
        pb_leg.quantity = format_decimal(leg["quantity"], scale.quantity_decimals)
        pb_leg.time_in_force = _TIME_IN_FORCE_TO_PROTO[tif if isinstance(tif, str) else tif.value]
        cancel_id = leg.get("cancel_order_id")
        # cancel_order_id is plain uint64; 0 means "pure place" (no cancel target).
        pb_leg.cancel_order_id = int(cancel_id) if cancel_id else 0
        if leg.get("expiry_time") is not None:
            pb_leg.expiry_time = int(leg["expiry_time"])
        # Each leg becomes its own order, so it carries a unique 16-byte
        # correlation_id (the wire requires exactly 16 bytes per leg). Callers
        # may supply one explicitly; otherwise generate a fresh one.
        leg_cid = leg.get("correlation_id")
        pb_leg.correlation_id = leg_cid if leg_cid else uuid.uuid4().bytes

    return mq.SerializeToString()


def build_batch_cancel_proto(
    symbol_id: int,
    account: bytes,
    order_ids: list[int],
    correlation_id_bytes: bytes | None = None,
) -> bytes:
    """Build a bare BatchCancelInput for HPKE sealing; return serialized bytes.

    ``order_ids`` is a list of resting order ids (plain uint64) to cancel in one
    fanned-out batch. Up to 20 ids per request, single symbol. Cancels are pure
    index removals (no MPC comparison), so the whole batch costs zero online rounds.

    Raises ``ValueError`` if ``order_ids`` is empty or has more than 20 entries.
    """
    if not order_ids:
        raise ValueError("batch cancel requires at least one order id")
    if len(order_ids) > _MAX_BATCH_LEGS:
        raise ValueError(
            f"batch cancel accepts at most {_MAX_BATCH_LEGS} ids, got {len(order_ids)}"
        )
    bc = sequencer_pb2.BatchCancelInput(
        symbol_id=symbol_id,
        account=account,
        order_ids=[int(oid) for oid in order_ids],
    )
    if correlation_id_bytes is not None:
        bc.correlation_id = correlation_id_body_bytes(correlation_id_bytes)

    return bc.SerializeToString()


def build_batch_modify_proto(
    symbol_id: int,
    account: bytes,
    legs: list[dict[str, Any]],
    correlation_id_bytes: bytes | None = None,
    scale: InstrumentDecimals | None = None,
) -> bytes:
    """Build a bare BatchModifyInput for HPKE sealing; return serialized bytes.

    Each leg dict supports: ``order_id`` (int, the resting order to amend),
    ``new_price`` (decimal str|None) and ``new_quantity`` (decimal str|None) —
    at least one must be set — and an optional ``correlation_id`` (bytes). Up
    to 20 legs per request, single symbol. Amends are post-only: a leg whose
    amended order would cross is rejected rather than taking liquidity, keeping
    the batch ~constant online MPC rounds.

    Raises ``ValueError`` if ``legs`` is empty, has more than 20 entries, or
    contains a leg with neither ``new_price`` nor ``new_quantity`` set (a no-op
    amend that the node would reject).
    """
    scale = scale or _DEFAULT_SCALE
    if not legs:
        raise ValueError("batch modify requires at least one leg")
    if len(legs) > _MAX_BATCH_LEGS:
        raise ValueError(f"batch modify accepts at most {_MAX_BATCH_LEGS} legs, got {len(legs)}")
    for i, leg in enumerate(legs):
        if leg.get("new_price") is None and leg.get("new_quantity") is None:
            raise ValueError(f"batch modify leg {i} must set new_price and/or new_quantity")
    bm = sequencer_pb2.BatchModifyInput(
        symbol_id=symbol_id,
        account=account,
    )
    if correlation_id_bytes is not None:
        bm.correlation_id = correlation_id_body_bytes(correlation_id_bytes)

    for leg in legs:
        pb_leg = bm.legs.add()
        pb_leg.order_id = int(leg["order_id"])
        if leg.get("new_price") is not None:
            pb_leg.new_price = format_decimal(leg["new_price"], scale.price_decimals)
        if leg.get("new_quantity") is not None:
            pb_leg.new_quantity = format_decimal(leg["new_quantity"], scale.quantity_decimals)
        # Each leg carries a unique 16-byte correlation_id (wire requires exactly
        # 16 bytes per leg). Callers may supply one; otherwise generate a fresh one.
        leg_cid = leg.get("correlation_id")
        pb_leg.correlation_id = leg_cid if leg_cid else uuid.uuid4().bytes

    return bm.SerializeToString()


def build_order_header_aad(
    account: bytes,
    symbol_id: int,
    request_type_str: str,
    nonce: int,
    body_length: int,
    correlation_id: bytes = b"",
    conn_id: int = 0,
) -> bytes:
    """Create an OrderHeader proto and serialize it (used as AES-GCM AAD)."""
    header = edge_pb2.OrderHeader(
        account=account,
        symbol_id=symbol_id,
        request_type=_REQUEST_TYPE_TO_PROTO[request_type_str],
        nonce=nonce,
        body_length=body_length,
        correlation_id=correlation_id,
        conn_id=conn_id,
    )
    return header.SerializeToString()


def build_response_header_aad(
    account: bytes,
    message_type_str: str,
    body_length: int,
    nonce: int,
    fencing_epoch: int = 0,
    correlation_id: bytes = b"",
    session_seq: int = 0,
    conn_id: int = 0,
) -> bytes:
    """Create a ResponseHeader proto and serialize it (used as AES-GCM AAD)."""
    header = edge_pb2.ResponseHeader(
        account=account,
        message_type=_RESPONSE_MESSAGE_TYPE_TO_PROTO[message_type_str],
        body_length=body_length,
        nonce=nonce,
        fencing_epoch=fencing_epoch,
        correlation_id=correlation_id,
        session_seq=session_seq,
        conn_id=conn_id,
    )
    return header.SerializeToString()


# ---------------------------------------------------------------------------
# Parsers – serialized protobuf bytes → Python types
# ---------------------------------------------------------------------------


def _parse_ack_message(msg: sequencer_pb2.AckMessage) -> dict[str, Any]:
    outcome = msg.ack_outcome
    if outcome and outcome.kind:
        success = outcome.kind == sequencer_pb2.ACK_OUTCOME_KIND_APPLIED
        error_code = None
        if outcome.HasField("business_error_code") and outcome.business_error_code:
            error_code = outcome.business_error_code
        elif outcome.HasField("system_error_code") and outcome.system_error_code:
            error_code = outcome.system_error_code
        if error_code is not None:
            # APPLIED with a business code (e.g. Get Order 2003) is not applied.
            success = False
        order_status = None
        if outcome.HasField("order_status"):
            order_status = _ORDER_STATUS_FROM_PROTO.get(outcome.order_status)
    else:
        success = False
        error_code = None
        order_status = None
    result: dict[str, Any] = {
        "type": "ack",
        "sequence": msg.sequence,
        "order_id": msg.order_id,
        "success": success,
        "correlation_id": msg.correlation_id,
    }
    if error_code is not None:
        result["error_code"] = error_code
    if msg.HasField("reject_text"):
        result["reject_text"] = msg.reject_text
    if order_status is not None:
        result["order_status"] = order_status
    return result


def parse_node_response(data: bytes) -> dict[str, Any]:
    """Decode REST/WS ack (or fill) plaintext into a plain dict."""
    variant, payload = _resolve_rest_payload(data, "ack")
    if variant == "ack":
        msg = sequencer_pb2.AckMessage()
        msg.ParseFromString(payload)
        return _parse_ack_message(msg)
    if variant == "fill":
        fill = sequencer_pb2.TradeMessage()
        fill.ParseFromString(payload)
        return {
            "type": "fill",
            "trade_id": fill.trade_id,
            "taker_order_id": fill.taker_order_id,
            "maker_order_id": fill.maker_order_id,
            "symbol_id": fill.symbol_id,
            "timestamp": fill.timestamp,
            "correlation_id": fill.correlation_id,
        }
    if variant == "tpsl_ack":
        return parse_tpsl_ack(data)
    return {"type": variant or "unknown"}


def parse_tpsl_ack(data: bytes) -> dict[str, Any]:
    """Decode a ``tpsl_ack`` plaintext body."""
    variant, payload = _resolve_rest_payload(data, "tpsl_ack")
    if variant != "tpsl_ack":
        return {"type": variant or "unknown"}
    msg = sequencer_pb2.TpslAck()
    msg.ParseFromString(payload)
    out: dict[str, Any] = {
        "type": "tpsl_ack",
        "parent_order_id": msg.parent_order_id,
        "correlation_id": msg.correlation_id,
    }
    if msg.HasField("take_profit"):
        out["take_profit"] = msg.take_profit
    if msg.HasField("stop_loss"):
        out["stop_loss"] = msg.stop_loss
    if msg.error_code:
        out["error_code"] = msg.error_code
    if msg.reject_text:
        out["reject_text"] = msg.reject_text
    return out


_MASS_QUOTE_LEG_STATUS_FROM_PROTO: dict[int, str] = {
    0: "unspecified",
    1: "open",
    2: "filled",
    3: "failed",
}


def parse_mass_quote_ack(data: bytes) -> dict[str, Any]:
    """Decode a MassQuoteAck (legacy NodeResponse wrapper or direct message)."""
    variant, payload = _resolve_rest_payload(data, "mass_quote_ack")
    if variant != "mass_quote_ack":
        return {"type": variant or "unknown"}

    a = sequencer_pb2.MassQuoteAck()
    a.ParseFromString(payload)
    results: list[dict[str, Any]] = []
    for r in a.results:
        results.append(
            {
                "leg_index": r.leg_index,
                "cancelled_order_id": r.cancelled_order_id or None,
                "new_order_id": r.new_order_id or None,
                "status": _MASS_QUOTE_LEG_STATUS_FROM_PROTO.get(r.status, "unknown"),
                "error_code": r.error_code if r.HasField("error_code") else None,
                "fill_count": r.fill_count,
            }
        )
    out: dict[str, Any] = {
        "type": "mass_quote_ack",
        "node_id": a.node_id,
        "sequence": a.sequence,
        "correlation_id": a.correlation_id,
        "results": results,
    }
    _add_whole_request_reject(out, a)
    return out


def _add_whole_request_reject(out: dict[str, Any], ack: Any) -> None:
    """Copy a batch-level reject. A non-zero code means no leg was applied."""
    if ack.HasField("error_code") and ack.error_code:
        out["error_code"] = ack.error_code
    if ack.HasField("reject_text"):
        out["reject_text"] = ack.reject_text


def parse_batch_cancel_ack(data: bytes) -> dict[str, Any]:
    """Decode a BatchCancelAck (legacy NodeResponse wrapper or direct message)."""
    variant, payload = _resolve_rest_payload(data, "batch_cancel_ack")
    if variant != "batch_cancel_ack":
        return {"type": variant or "unknown"}

    a = sequencer_pb2.BatchCancelAck()
    a.ParseFromString(payload)
    results: list[dict[str, Any]] = []
    for r in a.results:
        results.append(
            {
                "order_id": r.order_id,
                "cancelled": r.cancelled,
                "error_code": r.error_code if r.HasField("error_code") else None,
            }
        )
    out: dict[str, Any] = {
        "type": "batch_cancel_ack",
        "node_id": a.node_id,
        "sequence": a.sequence,
        "correlation_id": a.correlation_id,
        "results": results,
    }
    _add_whole_request_reject(out, a)
    return out


def parse_batch_modify_ack(data: bytes) -> dict[str, Any]:
    """Decode a BatchModifyAck (legacy NodeResponse wrapper or direct message)."""
    variant, payload = _resolve_rest_payload(data, "batch_modify_ack")
    if variant != "batch_modify_ack":
        return {"type": variant or "unknown"}

    a = sequencer_pb2.BatchModifyAck()
    a.ParseFromString(payload)
    results: list[dict[str, Any]] = []
    for r in a.results:
        results.append(
            {
                "order_id": r.order_id,
                "modified": r.modified,
                "error_code": r.error_code if r.HasField("error_code") else None,
            }
        )
    out: dict[str, Any] = {
        "type": "batch_modify_ack",
        "node_id": a.node_id,
        "sequence": a.sequence,
        "correlation_id": a.correlation_id,
        "results": results,
    }
    _add_whole_request_reject(out, a)
    return out


def _parse_count_ack_message(
    ack_type: str,
    msg: Any,
    *,
    count_field: str,
    ids_field: str,
) -> dict[str, Any]:
    order_ids = [str(x) for x in getattr(msg, ids_field)]
    return {
        "type": ack_type,
        "sequence": msg.sequence,
        "count": getattr(msg, count_field),
        "order_ids": order_ids,
        "error_code": (msg.error_code if msg.HasField("error_code") and msg.error_code else None),
        "reject_text": msg.reject_text if msg.HasField("reject_text") else None,
    }


def parse_cancel_all_ack(data: bytes) -> dict[str, Any]:
    """Decode a CancelAllAck (legacy NodeResponse wrapper or direct message)."""
    variant, payload = _resolve_rest_payload(data, "cancel_all_ack")
    if variant != "cancel_all_ack":
        return {"type": variant or "unknown"}
    msg = sequencer_pb2.CancelAllAck()
    msg.ParseFromString(payload)
    return _parse_count_ack_message(
        "cancel_all_ack", msg, count_field="cancelled", ids_field="cancelled_order_ids"
    )


def parse_close_all_ack(data: bytes) -> dict[str, Any]:
    """Decode a CloseAllAck (legacy NodeResponse wrapper or direct message)."""
    variant, payload = _resolve_rest_payload(data, "close_all_ack")
    if variant != "close_all_ack":
        return {"type": variant or "unknown"}
    msg = sequencer_pb2.CloseAllAck()
    msg.ParseFromString(payload)
    return _parse_count_ack_message(
        "close_all_ack", msg, count_field="closed", ids_field="close_order_ids"
    )


def parse_reverse_ack(data: bytes) -> dict[str, Any]:
    """Decode a ReverseAck (legacy NodeResponse wrapper or direct message)."""
    variant, payload = _resolve_rest_payload(data, "reverse_ack")
    if variant != "reverse_ack":
        return {"type": variant or "unknown"}
    msg = sequencer_pb2.ReverseAck()
    msg.ParseFromString(payload)
    return _parse_count_ack_message(
        "reverse_ack", msg, count_field="reversed", ids_field="reverse_order_ids"
    )


def parse_count_ack(data: bytes, expected: str) -> dict[str, Any]:
    """Decode a cancel_all_ack / close_all_ack / reverse_ack plaintext body."""
    variant, parsed = _parse_node_response_with_expected(data, expected)
    if variant == expected:
        return parsed
    if variant == "ack":
        return parsed
    reject = parse_node_response(data)
    if reject.get("type") == "ack" and not reject.get("success", True):
        return reject
    return {"type": variant or "unknown"}


def parse_leverage_settings_proto(msg: sequencer_pb2.LeverageSettings) -> LeverageSettings:
    """Decode LeverageSettings protobuf into a typed dataclass."""
    settings = tuple(
        LeverageSetting(symbol_id=row.symbol_id, leverage=row.leverage) for row in msg.settings
    )
    account = _identity.bytes_to_account(msg.account) if msg.account else ""
    server_timestamp = int(msg.server_timestamp or 0)
    return LeverageSettings(
        settings=settings,
        account=account,
        server_timestamp=server_timestamp,
    )


def parse_order_update_proto(data: bytes) -> OrderUpdate:
    """Decode an OrderUpdateMessage protobuf into an OrderUpdate dataclass."""
    msg = sequencer_pb2.OrderUpdateMessage()
    msg.ParseFromString(data)

    cancel_reason = None
    if msg.HasField("cancel_reason"):
        cancel_reason = _CANCEL_REASON_FROM_PROTO.get(msg.cancel_reason)

    reject_reason = None
    if msg.HasField("reject_reason_code"):
        reject_reason = str(msg.reject_reason_code)

    realized_pnl: str | None = None
    if msg.HasField("realized_pnl"):
        realized_pnl = str(msg.realized_pnl)

    avg_fill_price: str | None = None
    if msg.HasField("avg_fill_price"):
        avg_fill_price = str(msg.avg_fill_price)

    trading_fee: str | None = None
    if msg.HasField("trading_fee"):
        trading_fee = str(msg.trading_fee)

    from .enums import Side

    return OrderUpdate(
        order_id=str(msg.order_id),
        account=_account_bytes_to_str(msg.account),
        symbol_id=int(msg.symbol_id),
        side=_SIDE_FROM_PROTO.get(msg.side, Side.BUY),
        status=_ORDER_STATUS_FROM_PROTO.get(msg.order_status),
        update_type=_ORDER_UPDATE_TYPE_FROM_PROTO.get(msg.message_type),
        price=msg.price,
        quantity=msg.quantity,
        filled_qty=msg.filled_qty,
        remaining_qty=msg.remaining_qty,
        cum_fill=msg.cum_fill,
        cancel_reason=cancel_reason,
        reject_reason=reject_reason,
        msg=msg.msg if msg.HasField("msg") else None,
        reduce_only=msg.reduce_only,
        post_only=msg.post_only,
        correlation_id=_correlation_id_to_int(msg.correlation_id),
        timestamp=int(msg.timestamp),
        leverage=int(msg.leverage),
        realized_pnl=realized_pnl,
        avg_fill_price=avg_fill_price,
        trading_fee=trading_fee,
        triggered_order_id=(
            str(msg.triggered_order_id)
            if msg.HasField("triggered_order_id") and msg.triggered_order_id
            else None
        ),
    )


def _parse_positions_snapshot_source(value: int) -> PositionsSnapshotSource:
    if value == 1:
        return PositionsSnapshotSource.INITIAL
    if value == 2:
        return PositionsSnapshotSource.PERIODIC
    if value == 3:
        return PositionsSnapshotSource.EVENT
    return PositionsSnapshotSource.UNSPECIFIED


def parse_position_row_proto(row: sequencer_pb2.PositionRow) -> PositionRow:
    from .enums import Side

    mark_price = str(row.mark_price) if row.HasField("mark_price") else None
    unrealized = str(row.unrealized_pnl) if row.HasField("unrealized_pnl") else None
    notional = str(row.notional) if row.HasField("notional") else None
    mpts = int(row.mark_publish_time_sec) if row.HasField("mark_publish_time_sec") else None
    return PositionRow(
        symbol_id=int(row.symbol_id),
        side=_SIDE_FROM_PROTO.get(row.side, Side.BUY),
        size=row.size,
        entry_price=row.entry_price,
        leverage=int(row.leverage),
        mark_price=mark_price,
        unrealized_pnl=unrealized,
        notional=notional,
        mark_publish_time_sec=mpts,
    )


_TPSL_STATUS_FROM_PROTO = {
    1: "PENDING",
    2: "ACTIVE",
    3: "TRIGGERED",
    4: "CANCELLED",
}
_CLOSE_REASON_FROM_PROTO = {
    1: "MANUAL",
    2: "TAKE_PROFIT",
    3: "STOP_LOSS",
    4: "ADL",
    5: "LIQUIDATION",
}


def _optional_text(msg: Any, field: str) -> str | None:
    if not msg.HasField(field):
        return None
    text = str(getattr(msg, field))
    return text or None


def parse_order_row_proto(row: sequencer_pb2.OrderRow) -> OrderRow:
    """Map a decrypted ``OrderRow`` onto the public dataclass."""
    status = (
        _ORDER_STATUS_FROM_PROTO[row.order_status].value
        if row.order_status in _ORDER_STATUS_FROM_PROTO
        else ""
    )
    side = _SIDE_FROM_PROTO[row.side].value if row.side in _SIDE_FROM_PROTO else ""
    order_type = (
        _ORDER_TYPE_FROM_PROTO[row.order_type].value
        if row.order_type in _ORDER_TYPE_FROM_PROTO
        else ""
    )
    tif = (
        _TIME_IN_FORCE_FROM_PROTO[row.time_in_force].value
        if row.time_in_force in _TIME_IN_FORCE_FROM_PROTO
        else ""
    )
    cancel_reason = None
    if row.HasField("cancel_reason"):
        mapped = _CANCEL_REASON_FROM_PROTO.get(row.cancel_reason)
        cancel_reason = mapped.value if mapped is not None else None
    tpsl_status = None
    if row.HasField("tpsl_status"):
        tpsl_status = _TPSL_STATUS_FROM_PROTO.get(row.tpsl_status)
    close_reason = None
    if row.HasField("close_reason"):
        close_reason = _CLOSE_REASON_FROM_PROTO.get(row.close_reason)
    return OrderRow(
        order_id=str(row.order_id),
        symbol_id=int(row.symbol_id),
        side=side,
        order_type=order_type,
        status=status,
        price=str(row.price) if row.price else "",
        quantity=str(row.quantity) if row.quantity else "",
        filled_qty=str(row.filled_qty) if row.filled_qty else "",
        remaining_qty=str(row.remaining_qty) if row.remaining_qty else "",
        time_in_force=tif,
        leverage=int(row.leverage),
        timestamp=int(row.timestamp),
        correlation_id=_correlation_id_to_int(row.correlation_id) if row.correlation_id else 0,
        expiry_time=int(row.expiry_time) if row.HasField("expiry_time") else None,
        reduce_only=bool(row.reduce_only),
        post_only=bool(row.post_only),
        take_profit=_optional_text(row, "take_profit"),
        stop_loss=_optional_text(row, "stop_loss"),
        tpsl_status=tpsl_status,
        close_reason=close_reason,
        peg_offset_bps=int(row.peg_offset_bps) if row.HasField("peg_offset_bps") else None,
        trigger_price=_optional_text(row, "trigger_price"),
        avg_fill_price=_optional_text(row, "avg_fill_price"),
        cancel_reason=cancel_reason,
        reject_reason_code=(
            int(row.reject_reason_code) if row.HasField("reject_reason_code") else None
        ),
        realized_pnl=_optional_text(row, "realized_pnl"),
        trading_fee=_optional_text(row, "trading_fee"),
        terminal_timestamp=(
            int(row.terminal_timestamp) if row.HasField("terminal_timestamp") else None
        ),
        client_order_id=_optional_text(row, "client_order_id"),
        triggered_order_id=(
            str(row.triggered_order_id)
            if row.HasField("triggered_order_id") and row.triggered_order_id
            else None
        ),
    )


def parse_get_order_reply_proto(msg: sequencer_pb2.GetOrderReply) -> OrderRow | None:
    if not msg.HasField("order"):
        return None
    return parse_order_row_proto(msg.order)


def parse_open_orders_snapshot_proto(msg: sequencer_pb2.OpenOrdersSnapshot) -> OpenOrdersSnapshot:
    corr = _correlation_id_to_int(msg.correlation_id) if msg.correlation_id else 0
    rows = tuple(
        OpenOrderRow(
            order_id=str(r.order_id),
            symbol_id=int(r.symbol_id),
            leverage=int(r.leverage),
            price=str(r.price) if r.price else "",
            quantity=str(r.quantity) if r.quantity else "",
            remaining_qty=str(r.remaining_qty) if r.remaining_qty else "",
            filled_qty=str(r.filled_qty) if r.filled_qty else "",
            status=(
                _ORDER_STATUS_FROM_PROTO[r.order_status].value
                if r.order_status in _ORDER_STATUS_FROM_PROTO
                else ""
            ),
            side=_SIDE_FROM_PROTO[r.side].value if r.side in _SIDE_FROM_PROTO else "",
            order_type=(
                _ORDER_TYPE_FROM_PROTO[r.order_type].value
                if r.order_type in _ORDER_TYPE_FROM_PROTO
                else ""
            ),
        )
        for r in msg.rows
    )
    return OpenOrdersSnapshot(
        rows=rows,
        server_timestamp=int(msg.server_timestamp),
        correlation_id=corr,
    )


def parse_open_orders_snapshot(data: bytes) -> OpenOrdersSnapshot:
    """Decode ``open_orders_snapshot`` wire (legacy NodeResponse or direct message).

    Used by the WS client: plaintext is the bare ``OpenOrdersSnapshot`` (or a
    legacy ``NodeResponse`` wrapper). Dispatch by cleartext ``message_type``;
    do not parse a ``SequencerToEdgeMessage`` envelope.
    """
    variant, payload = _resolve_rest_payload(data, "open_orders_snapshot")
    expected = "open_orders_snapshot"
    err: Exception | None = None
    if variant == expected:
        try:
            msg = sequencer_pb2.OpenOrdersSnapshot()
            msg.ParseFromString(payload)
            return parse_open_orders_snapshot_proto(msg)
        except Exception as exc:
            err = exc
    if variant != expected:
        try:
            msg = sequencer_pb2.OpenOrdersSnapshot()
            msg.ParseFromString(data)
            return parse_open_orders_snapshot_proto(msg)
        except Exception:
            pass
    if err is not None:
        raise err
    raise ValueError(f"payload is not an open_orders_snapshot (got {variant!r})")


def parse_account_summary_update_proto(
    msg: sequencer_pb2.AccountSummaryUpdate,
) -> AccountSummaryUpdate:
    summary = None
    if msg.HasField("summary"):
        a = msg.summary
        summary = AccountSummary(
            cash_balance=str(a.cash_balance),
            unrealized_pnl=str(a.unrealized_pnl),
            equity=str(a.equity),
            position_margin=str(a.position_margin),
            order_margin=str(a.order_margin),
            initial_margin=str(a.initial_margin),
            maintenance_margin=str(a.maintenance_margin),
            available=str(a.available),
            withdrawable=str(a.withdrawable),
            pending_withdrawals=str(a.pending_withdrawals),
            realized_pnl=str(a.realized_pnl),
        )
    return AccountSummaryUpdate(
        account=_account_bytes_to_str(msg.account),
        server_timestamp=int(msg.server_timestamp),
        summary=summary,
        as_of_tx=int(msg.as_of_tx),
    )


def parse_node_response_snapshot(data: bytes, message_type: str | None = None) -> tuple[str, Any]:
    """Decode REST snapshot plaintext into ``(variant, parsed)``."""
    expected = message_type.replace("-", "_") if message_type else None
    if expected in ("account_margin", "account_margin_update", "account_update"):
        expected = "account_summary_update"
    return _parse_node_response_with_expected(data, expected)


def parse_positions_snapshot_proto(msg: sequencer_pb2.PositionsSnapshot) -> PositionsSnapshot:
    corr: int | None = None
    if msg.correlation_id:
        corr = _correlation_id_to_int(msg.correlation_id)

    rows = tuple(parse_position_row_proto(r) for r in msg.rows)
    return PositionsSnapshot(
        account=_account_bytes_to_str(msg.account),
        rows=rows,
        server_timestamp=int(msg.server_timestamp),
        source=_parse_positions_snapshot_source(int(msg.source)),
        correlation_id=corr,
        as_of_tx=int(msg.as_of_tx),
    )


def parse_system_health_proto(msg: health_pb2.HealthReport) -> SystemHealthUpdate:
    """Map the current health package report to the legacy aggregate SDK update."""
    state = int(msg.state)
    return SystemHealthUpdate(
        total_nodes=1,
        accepting_orders=bool(msg.serving),
        ready=int(state == health_pb2.HEALTH_STATE_READY),
        degraded=int(state == health_pb2.HEALTH_STATE_DEGRADED),
        exhausted=0,
        warming=int(state == health_pb2.HEALTH_STATE_WARMING),
        draining=int(state == health_pb2.HEALTH_STATE_DRAINING),
        waiting=int(state == health_pb2.HEALTH_STATE_WAITING),
    )


def parse_balance_update_proto(msg: sequencer_pb2.BalanceUpdateMessage) -> BalanceUpdate:
    return BalanceUpdate(
        account=_account_bytes_to_str(msg.account),
        balance_raw=int(msg.balance_raw),
        timestamp=int(msg.timestamp),
        balance=msg.balance,
        signed_balance_8dp=int(msg.signed_balance_8dp),
        free_collateral_8dp=int(msg.free_collateral_8dp),
    )


def parse_funding_rate_update_proto(
    msg: sequencer_pb2.FundingRateUpdateMessage,
) -> FundingRateUpdate:
    return FundingRateUpdate(
        symbol_id=int(msg.symbol_id),
        funding_rate=msg.funding_rate,
        timestamp=int(msg.timestamp),
        last_funding_rate=msg.last_funding_rate,
    )


SequencerPush: TypeAlias = (
    OrderUpdate
    | PositionUpdate
    | PositionsSnapshot
    | SystemHealthUpdate
    | BalanceUpdate
    | FundingRateUpdate
    | LeverageSettings
    | AccountSummaryUpdate
    | UnknownSequencerPush
)


def _json_str(obj: dict, key: str) -> str:
    value = obj.get(key)
    if value is None:
        return "0"
    text = str(value).strip()
    return text or "0"


def parse_account_update_json(msg: dict, account: str) -> AccountSummaryUpdate | None:
    """Map a plaintext WebSocket ``account_update``.

    ``summary`` is an :class:`AccountSummary` or JSON null. Null means the
    sequencer has not sent totals yet (unknown), not a zero account.
    """
    if not isinstance(msg, dict) or msg.get("type") != "account_update":
        return None
    raw = msg.get("summary")
    summary: AccountSummary | None
    if raw is None:
        summary = None
    elif isinstance(raw, dict):
        summary = AccountSummary(
            cash_balance=_json_str(raw, "cash_balance"),
            unrealized_pnl=_json_str(raw, "unrealized_pnl"),
            equity=_json_str(raw, "equity"),
            position_margin=_json_str(raw, "position_margin"),
            order_margin=_json_str(raw, "order_margin"),
            initial_margin=_json_str(raw, "initial_margin"),
            maintenance_margin=_json_str(raw, "maintenance_margin"),
            available=_json_str(raw, "available"),
            withdrawable=_json_str(raw, "withdrawable"),
            pending_withdrawals=_json_str(raw, "pending_withdrawals"),
            realized_pnl=_json_str(raw, "realized_pnl"),
        )
    else:
        summary = None
    timestamp = msg.get("timestamp") or msg.get("server_timestamp") or 0
    try:
        server_timestamp = int(timestamp)
    except (TypeError, ValueError):
        server_timestamp = 0
    try:
        as_of_tx = int(msg.get("as_of_tx") or 0)
    except (TypeError, ValueError):
        as_of_tx = 0
    return AccountSummaryUpdate(
        account=account,
        server_timestamp=server_timestamp,
        summary=summary,
        as_of_tx=as_of_tx,
    )


def parse_funding_rate_snapshot_json(msg: dict) -> list[FundingRateUpdate]:
    """Parse a public ``funding_rate_snapshot`` JSON push into updates."""
    if not isinstance(msg, dict) or msg.get("type") != "funding_rate_snapshot":
        return []
    rows = msg.get("rows")
    if not isinstance(rows, list):
        return []
    out: list[FundingRateUpdate] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        funding_rate = str(row.get("funding_rate") or "")
        if not funding_rate:
            continue
        out.append(
            FundingRateUpdate(
                symbol_id=int(row.get("symbol_id") or 0),
                funding_rate=funding_rate,
                timestamp=int(row.get("timestamp") or 0),
                last_funding_rate=str(row.get("last_funding_rate") or ""),
            )
        )
    return out


def parse_sequencer_to_edge_message(data: bytes, message_type: str | None = None) -> SequencerPush:
    """Decode bare HPKE push plaintext using the cleartext ``message_type``.

    Devnet seals the inner sequencer message selected by ``ResponseHeader.message_type``
    (e.g. ``order_update`` → ``OrderUpdateMessage``). Do not parse a
    ``SequencerToEdgeMessage`` envelope from the ciphertext.
    """
    mt = (message_type or "").replace("-", "_")
    if mt == "order_update":
        return parse_order_update_proto(data)
    if mt == "positions_snapshot":
        msg = sequencer_pb2.PositionsSnapshot()
        msg.ParseFromString(data)
        return parse_positions_snapshot_proto(msg)
    if mt == "system_health":
        msg = health_pb2.HealthReport()
        msg.ParseFromString(data)
        return parse_system_health_proto(msg)
    if mt in ("balance_update", "balance_and_position"):
        msg = sequencer_pb2.BalanceUpdateMessage()
        msg.ParseFromString(data)
        return parse_balance_update_proto(msg)
    if mt == "funding_rate_update":
        msg = sequencer_pb2.FundingRateUpdateMessage()
        msg.ParseFromString(data)
        return parse_funding_rate_update_proto(msg)
    if mt == "leverage_settings":
        msg = sequencer_pb2.LeverageSettings()
        msg.ParseFromString(data)
        return parse_leverage_settings_proto(msg)
    if mt in ("account_summary_update", "account_margin_update", "account_update"):
        msg = sequencer_pb2.AccountSummaryUpdate()
        msg.ParseFromString(data)
        return parse_account_summary_update_proto(msg)
    return UnknownSequencerPush(oneof_field=mt or None)
