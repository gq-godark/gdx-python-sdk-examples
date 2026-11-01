"""Canonical numeric order error codes (shared registry across GoDark SDKs)."""

from __future__ import annotations

from .errors import OrderError
from .order_error_catalog import ORDER_ERROR_CODES, OrderErrorEntry

_ORDER_BY_CODE = {e.code: e for e in ORDER_ERROR_CODES}


def find(code: int) -> OrderErrorEntry | None:
    """Look up an entry by its numeric wire code."""
    return _ORDER_BY_CODE.get(code)


def find_symbolic(symbolic: str) -> OrderErrorEntry | None:
    """Look up by SCREAMING_SNAKE_CASE symbolic name."""
    for entry in ORDER_ERROR_CODES:
        if entry.symbolic == symbolic:
            return entry
    return None


def make_order_error_from_code(numeric: int | None) -> OrderError:
    """Map protobuf `AckMessage.error_code` → rich :class:`~godark.errors.OrderError`."""
    if numeric is None:
        return OrderError("order rejected", error_code=None)
    raw = numeric
    if 0 <= raw <= 65535:
        entry = find(raw)
        if entry:
            msg = f"{entry.reason} ({entry.symbolic}, code={entry.code})"
            return OrderError(
                msg, error_code=entry.symbolic, user_message=entry.reason, code=entry.code
            )
    return OrderError("order rejected", error_code=str(raw), code=raw)


def make_order_error_from_json(
    reason: str | None,
    code: str | None,
) -> OrderError:
    """JSON ack path — wire may carry numeric or symbolic `error_code` strings."""
    final_reason = reason if reason else "order rejected"
    final_code = code
    numeric: int | None = None

    if code and code.strip():
        stripped = code.strip()
        if stripped.lstrip("-").isdigit():
            parsed = int(stripped)
            numeric = parsed
            if 0 <= parsed <= 65535:
                entry = find(parsed)
                if entry:
                    final_code = entry.symbolic
                    if not reason or reason == "order rejected":
                        final_reason = f"{entry.reason} ({entry.symbolic}, code={entry.code})"
            else:
                final_code = str(parsed)
        else:
            entry = find_symbolic(stripped)
            if entry:
                numeric = entry.code
                if not reason or reason == "order rejected":
                    final_reason = f"{entry.reason} ({entry.symbolic}, code={entry.code})"

    return OrderError(final_reason, error_code=final_code, code=numeric)


def raise_whole_request_reject(parsed: dict) -> None:
    """Raise when a batch ack carries a batch-level code. No leg was applied."""
    code = parsed.get("error_code")
    if code:
        raise make_order_error_from_json(parsed.get("reject_text"), str(code))


def raise_if_ack_reject(message_type: object, plaintext: bytes) -> None:
    """Raise the decoded reject when the reply is an ``ack`` instead of the expected body.

    The cleartext ``message_type`` names the body. A refused batch, count or
    TP/SL request answers with an ``AckMessage``; parsing it as the expected
    type would hide the error.
    """
    if message_type != "ack":
        return
    from ._proto import parse_node_response

    ack = parse_node_response(plaintext)
    if not ack.get("success", False):
        code = ack.get("error_code")
        raise make_order_error_from_json(
            ack.get("reject_text") or "request rejected",
            str(code) if code is not None else None,
        )
    raise OrderError("expected a batch ack, got a plain ack")
