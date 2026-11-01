from __future__ import annotations

from enum import Enum


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    PEG = "PEG"
    STOP_MARKET = "STOP_MARKET"
    STOP_LIMIT = "STOP_LIMIT"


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
    "UNSPECIFIED": 0,
    "CANCEL_RESTING": 1,
    "CANCEL_AGGRESSOR": 2,
    "CANCEL_BOTH": 3,
}


class OrderStatus(str, Enum):
    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    TRIGGERED = "TRIGGERED"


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


class PositionUpdateType(str, Enum):
    SNAPSHOT = "SNAPSHOT"
    OPEN = "OPEN"
    INCREASE = "INCREASE"
    DECREASE = "DECREASE"
    CLOSE = "CLOSE"
    FUNDING_APPLIED = "FUNDING_APPLIED"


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
    1: Side.BUY,
    2: Side.SELL,
}

_ORDER_TYPE_FROM_PROTO: dict[int, OrderType] = {
    1: OrderType.MARKET,
    2: OrderType.LIMIT,
    3: OrderType.PEG,
    4: OrderType.STOP_MARKET,
    5: OrderType.STOP_LIMIT,
}

_TIME_IN_FORCE_FROM_PROTO: dict[int, TimeInForce] = {
    1: TimeInForce.GTC,
    2: TimeInForce.IOC,
    3: TimeInForce.FOK,
    4: TimeInForce.GTD,
}

_ORDER_STATUS_FROM_PROTO: dict[int, OrderStatus] = {
    1: OrderStatus.NEW,
    2: OrderStatus.PARTIALLY_FILLED,
    3: OrderStatus.FILLED,
    4: OrderStatus.CANCELLED,
    5: OrderStatus.REJECTED,
    6: OrderStatus.TRIGGERED,
}

_ORDER_UPDATE_TYPE_FROM_PROTO: dict[int, OrderUpdateType] = {
    1: OrderUpdateType.OPEN,
    2: OrderUpdateType.FILLED,
    3: OrderUpdateType.PARTIALLY_FILLED,
    4: OrderUpdateType.CANCELLED,
    5: OrderUpdateType.REJECTED,
    6: OrderUpdateType.MODIFIED,
    7: OrderUpdateType.CANCEL_REJECTED,
    8: OrderUpdateType.MODIFY_REJECTED,
    9: OrderUpdateType.ACK,
}

#: Statuses that end an order. A TRIGGERED stop parent is terminal; its child
#: has its own venue id.
TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(
    {
        OrderStatus.FILLED.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.REJECTED.value,
        OrderStatus.TRIGGERED.value,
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


_POSITION_UPDATE_TYPE_FROM_PROTO: dict[int, PositionUpdateType] = {
    1: PositionUpdateType.SNAPSHOT,
    2: PositionUpdateType.OPEN,
    3: PositionUpdateType.INCREASE,
    4: PositionUpdateType.DECREASE,
    5: PositionUpdateType.CLOSE,
    6: PositionUpdateType.FUNDING_APPLIED,
}

_CANCEL_REASON_FROM_PROTO: dict[int, CancelReason] = {
    1: CancelReason.USER_REQUESTED,
    2: CancelReason.IOC_REMAINDER,
    3: CancelReason.FOK_NOT_FILLED,
    4: CancelReason.EXPIRED,
    5: CancelReason.SYSTEM,
    6: CancelReason.ADL,
    7: CancelReason.LIQUIDATED_CANCELED,
    8: CancelReason.MARGIN_CANCELED,
    9: CancelReason.REDUCE_ONLY,
    10: CancelReason.STP_EXPIRE_TAKER,
    11: CancelReason.STP_CANCEL_RESTING,
    12: CancelReason.MIN_FILL_REMAINDER,
}

# ---------------------------------------------------------------------------
# Python enum / string -> proto int mappings (for building protos)
# ---------------------------------------------------------------------------

_SIDE_TO_PROTO: dict[str, int] = {
    "BUY": 1,
    "SELL": 2,
}

_ORDER_TYPE_TO_PROTO: dict[str, int] = {
    "MARKET": 1,
    "LIMIT": 2,
    "PEG": 3,
    "STOP_MARKET": 4,
    "STOP_LIMIT": 5,
}

_TIME_IN_FORCE_TO_PROTO: dict[str, int] = {
    "GTC": 1,
    "IOC": 2,
    "FOK": 3,
    "GTD": 4,
}

_REQUEST_TYPE_TO_PROTO: dict[str, int] = {
    "place": 1,
    "cancel": 2,
    "modify": 3,
    "subscribe": 4,
    "get_open_orders": 5,
    "update_leverage": 6,
    "adjust_margin": 7,
    "mass_quote": 8,
    "batch_cancel": 9,
    "batch_modify": 10,
    "cancel_tpsl": 11,
    "amend_tpsl": 12,
    "update_margin_mode": 13,
    "get_positions": 14,
    "get_account": 15,
    "cancel_all": 16,
    "close_all": 17,
    "reverse": 18,
    "get_order": 19,
    "set_referrer": 20,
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
    "update_margin_mode": Partition.BOOK,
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
    "order_update": 1,
    "system_health": 2,
    "ack": 3,
    "open_orders_snapshot": 4,
    "positions_snapshot": 5,
    "balance_and_position": 6,
    "account_summary_update": 7,
    # Older edge names; same wire value as account_summary_update.
    "account_margin_update": 7,
    "account_update": 7,
    "mass_quote_ack": 8,
    "batch_cancel_ack": 9,
    "batch_modify_ack": 10,
    "tpsl_update": 11,
    "leverage_settings": 12,
    "cancel_all_ack": 13,
    "close_all_ack": 14,
    "reverse_ack": 15,
    "tpsl_ack": 16,
    "get_order": 17,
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


def position_update_type_from_proto(value: int) -> PositionUpdateType:
    return _POSITION_UPDATE_TYPE_FROM_PROTO[value]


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
