"""Resolve an unknown place by encrypted Get Order. No local dedup cache."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from .errors import OrderError, UnknownOutcome
from .types import OrderAck, OrderRow

_NOT_FOUND_CODES = frozenset({"ORDER_NOT_FOUND", "2003"})


def is_order_not_found(exc: BaseException) -> bool:
    """Unknown ids and other owners share this code. Do not split them."""
    if not isinstance(exc, OrderError):
        return False
    return (exc.error_code or "").strip().upper() in _NOT_FOUND_CODES


def order_not_found_error() -> OrderError:
    return OrderError(
        "order not found",
        error_code="ORDER_NOT_FOUND",
        user_message="order not found",
    )


def place_absent_error() -> OrderError:
    """Get Order confirmed the place is absent. The caller may retry it."""
    return OrderError(
        "place was not accepted; retry with the same client_order_id",
        error_code="ORDER_NOT_FOUND",
        user_message=(
            "No order exists for this client_order_id. "
            "Retry the place with the same client_order_id."
        ),
    )


def order_row_from_query(variant: str, parsed: object) -> OrderRow:
    """Turn a decrypted Get Order body into a row, or the shared not-found error."""
    if variant == "ack":
        if isinstance(parsed, dict) and not parsed.get("success", True):
            from .order_error_code import make_order_error_from_json

            raw_code = parsed.get("error_code")
            raise make_order_error_from_json(
                parsed.get("reject_text") or parsed.get("message"),
                str(raw_code) if raw_code is not None else None,
            )
        raise OrderError("unexpected Get Order acknowledgement")
    if variant != "get_order" or not isinstance(parsed, OrderRow):
        raise order_not_found_error()
    if not parsed.order_id or parsed.order_id == "0":
        raise order_not_found_error()
    return parsed


async def resolve_unknown_place(
    query: Callable[[], Awaitable[OrderRow]],
    original: BaseException,
) -> OrderAck:
    """Query Get Order after a place with no definitive ack.

    A found order is returned and must not be placed again. A confirmed miss
    is ``ORDER_NOT_FOUND`` so the caller may retry. A failed query is
    :class:`UnknownOutcome` and must not be retried blindly.
    """
    try:
        row = await query()
    except OrderError as exc:
        if is_order_not_found(exc):
            raise place_absent_error() from original
        raise UnknownOutcome(
            "place outcome is unknown because Get Order failed; do not retry the place"
        ) from exc
    except Exception as exc:
        raise UnknownOutcome(
            "place outcome is unknown because Get Order failed; do not retry the place"
        ) from exc
    return OrderAck(order_id=str(row.order_id), success=True, sequence="")
