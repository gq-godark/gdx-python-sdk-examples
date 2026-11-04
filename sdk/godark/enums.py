from __future__ import annotations

from enum import Enum

from godark._generated.gdx.common.v1 import types_pb2 as _pb


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    PEG = "PEG"


class TimeInForce(str, Enum):
    GTC = "GTC"
    IOC = "IOC"
    FOK = "FOK"
    GTD = "GTD"


class StpMode(str, Enum):
    UNSPECIFIED = "UNSPECIFIED"
    CANCEL_RESTING = "CANCEL_RESTING"
    CANCEL_AGGRESSOR = "CANCEL_AGGRESSOR"
    CANCEL_BOTH = "CANCEL_BOTH"


_STP_MODE_TO_PROTO: dict[str, int] = {
    "UNSPECIFIED": _pb.STP_MODE_UNSPECIFIED,
    "CANCEL_RESTING": _pb.STP_MODE_CANCEL_RESTING,
    "CANCEL_AGGRESSOR": _pb.STP_MODE_CANCEL_AGGRESSOR,
    "CANCEL_BOTH": _pb.STP_MODE_CANCEL_BOTH,
}


class OrderStatus(str, Enum):
    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class OrderUpdateType(str, Enum):
    OPEN = "OPEN"
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    MODIFIED = "MODIFIED"
    CANCEL_REJECTED = "CANCEL_REJECTED"
    MODIFY_REJECTED = "MODIFY_REJECTED"
    #: Sequencer recorded the order; validation is pending and it is not on the book.
    ACK = "ACK"


class CancelReason(str, Enum):
    USER_REQUESTED = "USER_REQUESTED"
    IOC_REMAINDER = "IOC_REMAINDER"
    FOK_NOT_FILLED = "FOK_NOT_FILLED"
    EXPIRED = "EXPIRED"
    SYSTEM = "SYSTEM"
    ADL = "ADL"
    LIQUIDATED_CANCELED = "LIQUIDATED_CANCELED"
    MARGIN_CANCELED = "MARGIN_CANCELED"
    REDUCE_ONLY = "REDUCE_ONLY"
    STP_EXPIRE_TAKER = "STP_EXPIRE_TAKER"
    STP_CANCEL_RESTING = "STP_CANCEL_RESTING"
    MIN_FILL_REMAINDER = "MIN_FILL_REMAINDER"


# ---------------------------------------------------------------------------
# Proto int -> Python enum mappings
# ---------------------------------------------------------------------------

_SIDE_FROM_PROTO: dict[int, Side] = {
    _pb.SIDE_BUY: Side.BUY,
    _pb.SIDE_SELL: Side.SELL,
}

_ORDER_TYPE_FROM_PROTO: dict[int, OrderType] = {
    _pb.ORDER_TYPE_MARKET: OrderType.MARKET,
    _pb.ORDER_TYPE_LIMIT: OrderType.LIMIT,
    _pb.ORDER_TYPE_PEG: OrderType.PEG,
}

_TIME_IN_FORCE_FROM_PROTO: dict[int, TimeInForce] = {
    _pb.TIME_IN_FORCE_GTC: TimeInForce.GTC,
    _pb.TIME_IN_FORCE_IOC: TimeInForce.IOC,
    _pb.TIME_IN_FORCE_FOK: TimeInForce.FOK,
    _pb.TIME_IN_FORCE_GTD: TimeInForce.GTD,
}

_ORDER_STATUS_FROM_PROTO: dict[int, OrderStatus] = {
    _pb.ORDER_STATUS_NEW: OrderStatus.NEW,
    _pb.ORDER_STATUS_PARTIALLY_FILLED: OrderStatus.PARTIALLY_FILLED,
    _pb.ORDER_STATUS_FILLED: OrderStatus.FILLED,
    _pb.ORDER_STATUS_CANCELLED: OrderStatus.CANCELLED,
    _pb.ORDER_STATUS_REJECTED: OrderStatus.REJECTED,
}

_ORDER_UPDATE_TYPE_FROM_PROTO: dict[int, OrderUpdateType] = {
    _pb.ORDER_UPDATE_TYPE_OPEN: OrderUpdateType.OPEN,
    _pb.ORDER_UPDATE_TYPE_FILLED: OrderUpdateType.FILLED,
    _pb.ORDER_UPDATE_TYPE_PARTIALLY_FILLED: OrderUpdateType.PARTIALLY_FILLED,
    _pb.ORDER_UPDATE_TYPE_CANCELLED: OrderUpdateType.CANCELLED,
    _pb.ORDER_UPDATE_TYPE_REJECTED: OrderUpdateType.REJECTED,
    _pb.ORDER_UPDATE_TYPE_MODIFIED: OrderUpdateType.MODIFIED,
    _pb.ORDER_UPDATE_TYPE_CANCEL_REJECTED: OrderUpdateType.CANCEL_REJECTED,
    _pb.ORDER_UPDATE_TYPE_MODIFY_REJECTED: OrderUpdateType.MODIFY_REJECTED,
    _pb.ORDER_UPDATE_TYPE_ACK: OrderUpdateType.ACK,
}

#: Statuses that end an order.
TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(
    {
        OrderStatus.FILLED.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.REJECTED.value,
    }
)

#: Statuses of an order that can still rest or fill.
LIVE_ORDER_STATUSES: frozenset[str] = frozenset(
    {OrderStatus.NEW.value, OrderStatus.PARTIALLY_FILLED.value}
)


def _status_text(status: str | OrderStatus | None) -> str:
    if status is None:
        return ""
    if isinstance(status, OrderStatus):
        return status.value
    return str(status).strip().upper()


def is_terminal_order_status(status: str | OrderStatus | None) -> bool:
    """True only for a known terminal status. Empty or unknown is not terminal."""
    return _status_text(status) in TERMINAL_ORDER_STATUSES


def is_live_order_status(status: str | OrderStatus | None) -> bool:
    """True only for a known live status. Empty or unknown is never live."""
    return _status_text(status) in LIVE_ORDER_STATUSES


_CANCEL_REASON_FROM_PROTO: dict[int, CancelReason] = {
    _pb.CANCEL_REASON_USER_REQUESTED: CancelReason.USER_REQUESTED,
    _pb.CANCEL_REASON_IOC_REMAINDER: CancelReason.IOC_REMAINDER,
    _pb.CANCEL_REASON_FOK_NOT_FILLED: CancelReason.FOK_NOT_FILLED,
    _pb.CANCEL_REASON_EXPIRED: CancelReason.EXPIRED,
    _pb.CANCEL_REASON_SYSTEM: CancelReason.SYSTEM,
    _pb.CANCEL_REASON_ADL: CancelReason.ADL,
    _pb.CANCEL_REASON_LIQUIDATED_CANCELED: CancelReason.LIQUIDATED_CANCELED,
    _pb.CANCEL_REASON_MARGIN_CANCELED: CancelReason.MARGIN_CANCELED,
    _pb.CANCEL_REASON_REDUCE_ONLY: CancelReason.REDUCE_ONLY,
    _pb.CANCEL_REASON_STP_EXPIRE_TAKER: CancelReason.STP_EXPIRE_TAKER,
    _pb.CANCEL_REASON_STP_CANCEL_RESTING: CancelReason.STP_CANCEL_RESTING,
    _pb.CANCEL_REASON_MIN_FILL_REMAINDER: CancelReason.MIN_FILL_REMAINDER,
}

# ---------------------------------------------------------------------------
# Python enum / string -> proto int mappings (for building protos)
# ---------------------------------------------------------------------------

_SIDE_TO_PROTO: dict[str, int] = {
    "BUY": _pb.SIDE_BUY,
    "SELL": _pb.SIDE_SELL,
}

_ORDER_TYPE_TO_PROTO: dict[str, int] = {
    "MARKET": _pb.ORDER_TYPE_MARKET,
    "LIMIT": _pb.ORDER_TYPE_LIMIT,
    "PEG": _pb.ORDER_TYPE_PEG,
}

_TIME_IN_FORCE_TO_PROTO: dict[str, int] = {
    "GTC": _pb.TIME_IN_FORCE_GTC,
    "IOC": _pb.TIME_IN_FORCE_IOC,
    "FOK": _pb.TIME_IN_FORCE_FOK,
    "GTD": _pb.TIME_IN_FORCE_GTD,
}

_REQUEST_TYPE_TO_PROTO: dict[str, int] = {
    name: _pb.RequestType.Value(f"REQUEST_TYPE_{name.upper()}")
    for name in (
        "place",
        "cancel",
        "modify",
        "subscribe",
        "get_open_orders",
        "update_leverage",
        "adjust_margin",
        "mass_quote",
        "batch_cancel",
        "batch_modify",
        "cancel_tpsl",
        "amend_tpsl",
        "get_positions",
        "get_account",
        "cancel_all",
        "close_all",
        "reverse",
        "get_order",
        "set_referrer",
    )
}


class Partition(Enum):
    """Where core routes a request type (``RequestType::partition``)."""

    #: One market's book. The header names the market.
    BOOK = "book"
    #: The account lane. The header names no market.
    ACCOUNT = "account"
    #: One market's book, or the account lane for every market.
    BOOK_OR_ACCOUNT = "book_or_account"


_REQUEST_PARTITION: dict[str, Partition] = {
    "place": Partition.BOOK,
    "cancel": Partition.BOOK,
    "modify": Partition.BOOK,
    "update_leverage": Partition.BOOK,
    "adjust_margin": Partition.BOOK,
    "mass_quote": Partition.BOOK,
    "batch_cancel": Partition.BOOK,
    "batch_modify": Partition.BOOK,
    "cancel_tpsl": Partition.BOOK,
    "amend_tpsl": Partition.BOOK,
    "reverse": Partition.BOOK,
    "cancel_all": Partition.BOOK_OR_ACCOUNT,
    "close_all": Partition.BOOK_OR_ACCOUNT,
    "subscribe": Partition.ACCOUNT,
    "get_open_orders": Partition.ACCOUNT,
    "get_positions": Partition.ACCOUNT,
    "get_account": Partition.ACCOUNT,
    "get_order": Partition.ACCOUNT,
    "set_referrer": Partition.ACCOUNT,
}


def header_symbol_for(request_type: str, symbol_id: int | None) -> int | None:
    """Header ``symbol_id`` for ``request_type``, or ``None`` for the account lane.

    Core refuses a header whose key does not fit the request type, so the
    mismatch is raised here before anything is sent.
    """
    partition = _REQUEST_PARTITION[request_type]
    if symbol_id is not None and symbol_id <= 0:
        raise ValueError(f"{request_type}: symbol id must be positive, got {symbol_id}")
    if partition is Partition.BOOK and symbol_id is None:
        raise ValueError(f"{request_type} goes to one market's book and must name it")
    if partition is Partition.ACCOUNT and symbol_id is not None:
        raise ValueError(f"{request_type} goes to the account lane and names no market")
    return symbol_id


_RESPONSE_MESSAGE_TYPE_TO_PROTO: dict[str, int] = {
    "order_update": _pb.RESPONSE_MESSAGE_TYPE_ORDER_UPDATE,
    "ack": _pb.RESPONSE_MESSAGE_TYPE_ACK,
    "open_orders_snapshot": _pb.RESPONSE_MESSAGE_TYPE_OPEN_ORDERS_SNAPSHOT,
    "positions_snapshot": _pb.RESPONSE_MESSAGE_TYPE_POSITIONS_SNAPSHOT,
    "account_update": _pb.RESPONSE_MESSAGE_TYPE_ACCOUNT_SUMMARY_UPDATE,
    "mass_quote_ack": _pb.RESPONSE_MESSAGE_TYPE_MASS_QUOTE_ACK,
    "batch_cancel_ack": _pb.RESPONSE_MESSAGE_TYPE_BATCH_CANCEL_ACK,
    "batch_modify_ack": _pb.RESPONSE_MESSAGE_TYPE_BATCH_MODIFY_ACK,
    "tpsl_update": _pb.RESPONSE_MESSAGE_TYPE_TPSL_UPDATE,
    "leverage_settings": _pb.RESPONSE_MESSAGE_TYPE_LEVERAGE_SETTINGS,
    "cancel_all_ack": _pb.RESPONSE_MESSAGE_TYPE_CANCEL_ALL_ACK,
    "close_all_ack": _pb.RESPONSE_MESSAGE_TYPE_CLOSE_ALL_ACK,
    "reverse_ack": _pb.RESPONSE_MESSAGE_TYPE_REVERSE_ACK,
    "tpsl_ack": _pb.RESPONSE_MESSAGE_TYPE_TPSL_ACK,
    "get_order": _pb.RESPONSE_MESSAGE_TYPE_GET_ORDER,
}


def side_from_proto(value: int) -> Side:
    return _SIDE_FROM_PROTO[value]


def order_type_from_proto(value: int) -> OrderType:
    return _ORDER_TYPE_FROM_PROTO[value]


def time_in_force_from_proto(value: int) -> TimeInForce:
    return _TIME_IN_FORCE_FROM_PROTO[value]


def order_status_from_proto(value: int) -> OrderStatus | None:
    return _ORDER_STATUS_FROM_PROTO.get(value)


def order_update_type_from_proto(value: int) -> OrderUpdateType | None:
    return _ORDER_UPDATE_TYPE_FROM_PROTO.get(value)


def cancel_reason_from_proto(value: int) -> CancelReason | None:
    return _CANCEL_REASON_FROM_PROTO.get(value)


def side_to_proto(value: str | Side) -> int:
    return _SIDE_TO_PROTO[str(value) if isinstance(value, Side) else value]


def order_type_to_proto(value: str | OrderType) -> int:
    return _ORDER_TYPE_TO_PROTO[str(value) if isinstance(value, OrderType) else value]


def time_in_force_to_proto(value: str | TimeInForce) -> int:
    return _TIME_IN_FORCE_TO_PROTO[str(value) if isinstance(value, TimeInForce) else value]


def request_type_to_proto(value: str) -> int:
    return _REQUEST_TYPE_TO_PROTO[value]


def response_message_type_to_proto(value: str) -> int:
    return _RESPONSE_MESSAGE_TYPE_TO_PROTO[value]
