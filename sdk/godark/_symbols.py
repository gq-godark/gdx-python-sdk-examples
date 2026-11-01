"""Instrument metadata: symbol ids and decimals from the edge.

Trading uses the live ``GET /api/v1/instruments`` catalog. The bundled map is
for offline tests and mocks only; it is never used when the edge fetch fails.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_FALLBACK: dict[str, int] = {
    "BTC-USDC-PERP": 1,
    "ETH-USDC-PERP": 2,
    "SOL-USDC-PERP": 3,
}

# Offline decimals for tests and mocks.
_FALLBACK_DECIMALS: dict[str, tuple[int, int]] = {
    "BTC-USDC-PERP": (1, 4),
    "ETH-USDC-PERP": (2, 3),
    "SOL-USDC-PERP": (2, 2),
}


@dataclass(frozen=True)
class InstrumentDecimals:
    """Per-instrument fractional digit limits for wire decimal strings."""

    price_decimals: int
    quantity_decimals: int


def parse_symbol_map_from_instruments(data: dict[str, Any]) -> dict[str, int]:
    """Build symbol → symbol_id from edge ``GET /api/v1/instruments`` data."""
    rows = data.get("instruments")
    if not isinstance(rows, list):
        raise ValueError("instruments response missing instruments array")
    out: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        sym = row.get("symbol")
        sid = row.get("symbol_id")
        if isinstance(sym, str) and isinstance(sid, int):
            out[sym] = sid
    if not out:
        raise ValueError("instruments response contained no usable symbol rows")
    return out


def parse_decimals_map_from_instruments(data: dict[str, Any]) -> dict[str, InstrumentDecimals]:
    """Build symbol → price/quantity decimals from instruments payload."""
    rows = data.get("instruments")
    if not isinstance(rows, list):
        raise ValueError("instruments response missing instruments array")
    out: dict[str, InstrumentDecimals] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        sym = row.get("symbol")
        if not isinstance(sym, str):
            continue
        pd = row.get("price_decimals")
        qd = row.get("quantity_decimals")
        if isinstance(pd, int) and isinstance(qd, int) and pd >= 0 and qd >= 0:
            out[sym] = InstrumentDecimals(price_decimals=pd, quantity_decimals=qd)
    return out


def load_offline_symbol_map() -> dict[str, int]:
    """Bundled symbol ids for offline tests and mocks. Not used for live trading."""
    return dict(_FALLBACK)


def load_offline_decimals_map() -> dict[str, InstrumentDecimals]:
    """Bundled decimals for offline tests and mocks. Not used for live trading."""
    return {
        sym: InstrumentDecimals(price_decimals=pd, quantity_decimals=qd)
        for sym, (pd, qd) in _FALLBACK_DECIMALS.items()
    }


async def load_instruments_from_edge(
    rest_base_url: str,
) -> tuple[dict[str, int], dict[str, InstrumentDecimals]]:
    """Fetch symbol ids and decimals from ``GET /api/v1/instruments``.

    Raises :class:`~godark.errors.ConnectionError` when the catalog cannot be
    loaded. Trading on guessed ids could send an order to the wrong market.
    """
    from ._rest_transport import RestTransport
    from .errors import ConnectionError

    transport = RestTransport(rest_base_url)
    try:
        data = await transport.instruments_public()
        return (
            parse_symbol_map_from_instruments(data),
            parse_decimals_map_from_instruments(data),
        )
    except Exception as exc:
        raise ConnectionError(f"could not load instruments from the edge: {exc}") from exc
    finally:
        await transport.aclose()
