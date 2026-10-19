"""Resolve an unknown place by encrypted Get Order. No local dedup cache."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from .enums import OrderStatus, is_live_order_status, is_terminal_order_status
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


def check_cancellable_row(row: OrderRow) -> None:
    """Refuse a cancel-by-client-id when the row cannot be cancelled.

    Terminal rows (FILLED, CANCELLED, REJECTED, TRIGGERED) and rows with an
    unknown status or no symbol raise :class:`OrderError` before any cancel.
    """
    status = str(row.status or "").strip().upper()
    if is_terminal_order_status(status):
        raise OrderError(
            f"order {row.order_id} is {status} and cannot be cancelled",
            error_code="ORDER_NOT_CANCELLABLE",
            user_message=f"The order is already {status.lower()}.",
        )
    if not is_live_order_status(status):
        raise OrderError(
            f"order {row.order_id} has an unrecognized status; cancel by order id instead",
            error_code="ORDER_STATUS_UNKNOWN",
        )
    if not row.symbol_id:
        raise OrderError(f"order {row.order_id} has no symbol; cancel by order id instead")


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
    """Turn a decrypted Get Order body into a row.

    Only an explicit ``ORDER_NOT_FOUND`` acknowledgement proves absence.
    Malformed bodies and unexpected variants leave the place outcome unknown.
    """
    if variant == "ack":
        if isinstance(parsed, dict) and not parsed.get("success", True):
            from .order_error_code import make_order_error_from_json

            raw_code = parsed.get("error_code")
            error = make_order_error_from_json(
                parsed.get("reject_text") or parsed.get("message"),
                str(raw_code) if raw_code is not None else None,
            )
            if is_order_not_found(error):
                raise error
            raise UnknownOutcome(
                "place outcome is unknown because Get Order returned a rejection "
                "other than ORDER_NOT_FOUND"
            ) from error
        raise UnknownOutcome("place outcome is unknown because Get Order returned an invalid ack")
    if variant != "get_order" or not isinstance(parsed, OrderRow):
        raise UnknownOutcome(
            f"place outcome is unknown because Get Order returned an unexpected {variant!r} reply"
        )
    # An admission reject read by client id has no order, so its id is 0.
    rejected = str(parsed.status or "").strip().upper() == OrderStatus.REJECTED.value
    if not rejected and (not parsed.order_id or parsed.order_id == "0"):
        raise UnknownOutcome(
            "place outcome is unknown because Get Order returned a malformed order row"
        )
    return parsed


async def resolve_unknown_place(
    query: Callable[[], Awaitable[OrderRow]],
    original: BaseException,
    *,
    timeout: float | None = None,
) -> OrderAck:
    """Query Get Order after a place with no definitive ack.

    A found order is returned and must not be placed again. A confirmed miss
    is ``ORDER_NOT_FOUND`` so the caller may retry. A failed query is
    :class:`UnknownOutcome` and must not be retried blindly.

    ``timeout`` bounds the query on its own clock. The place already used its
    budget, so the query must not inherit what is left of it.
    """
    try:
        if timeout is None:
            row = await query()
        else:
            row = await asyncio.wait_for(query(), timeout=timeout)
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
    status = str(row.status or "").strip().upper()
    if not (is_live_order_status(status) or is_terminal_order_status(status)):
        raise UnknownOutcome(
            "place outcome is unknown because Get Order returned an unrecognized status"
        ) from original
    if status == OrderStatus.REJECTED.value:
        code = getattr(row, "reject_reason_code", None)
        if code is not None:
            from .order_error_code import make_order_error_from_code

            raise make_order_error_from_code(int(code)) from original
        raise OrderError(
            "order rejected", error_code="REJECTED", user_message="order rejected"
        ) from original
    return OrderAck(order_id=str(row.order_id), success=True, sequence="")
