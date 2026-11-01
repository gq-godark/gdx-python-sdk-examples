"""Public market-data client for the edge ``/ws/v1`` channels.

GoDark is a darkpool: there is no public order book or trade tape. The public
channels are ``volume``, ``open_interest`` and ``funding_rate`` snapshots.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
import uuid
from collections.abc import Callable
from typing import Any

import websockets
from websockets.asyncio.client import ClientConnection

from ._transport import EdgeTransport, TransportConfig
from .client import _ws_url
from .errors import GodarkError

logger = logging.getLogger("godark.market_data")

#: Public channels served on ``/ws/v1``.
PUBLIC_CHANNELS = frozenset({"volume", "open_interest", "funding_rate"})

_SNAPSHOT_CHANNEL = {
    "volume_snapshot": "volume",
    "open_interest_snapshot": "open_interest",
    "funding_rate_snapshot": "funding_rate",
}


def resolve_market_data_ws_url(base_url: str) -> str:
    """The ``/ws/v1`` URL for ``base_url`` (``http(s)`` is rewritten to ``ws(s)``)."""
    return _ws_url(base_url.strip())


def subscription_callback_key(msg: dict[str, Any]) -> str | None:
    """The public channel a server message belongs to, or ``None`` for control frames.

    The edge embeds the first snapshot in the subscribe ack as ``data.type``.
    """
    data = msg.get("data")
    typ = msg.get("type") or (data.get("type") if isinstance(data, dict) else None)
    return _SNAPSHOT_CHANNEL.get(typ) if isinstance(typ, str) else None


class MarketDataClient:
    """
    Async client for the public ``/ws/v1`` snapshot channels (no auth).

    Usage:
        client = MarketDataClient("wss://api.godark-dex.com")
        await client.connect()
        await client.subscribe_public_channel("volume", callback)
        # ... later
        await client.disconnect()
    """

    HEARTBEAT_INTERVAL = EdgeTransport.HEARTBEAT_INTERVAL

    def __init__(self, base_url: str, transport: TransportConfig | None = None):
        self._url = resolve_market_data_ws_url(base_url)
        self._transport_config = transport or TransportConfig()
        cfg = self._transport_config
        self._heartbeat_interval: float = (
            cfg.heartbeat_interval
            if cfg.heartbeat_interval is not None
            else EdgeTransport.HEARTBEAT_INTERVAL
        )
        self._stale_timeout: float = (
            cfg.stale_timeout if cfg.stale_timeout is not None else EdgeTransport.STALE_TIMEOUT
        )
        self._missed_heartbeat_limit: int = (
            cfg.missed_heartbeat_limit
            if cfg.missed_heartbeat_limit is not None
            else EdgeTransport.MISSED_HEARTBEAT_LIMIT
        )
        self._ws: ClientConnection | None = None
        self._connected = False
        self._last_inbound: float = 0.0
        self._inbound_since_ping = True
        self._missed_heartbeat_count = 0
        self._recv_task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._reconnect_task: asyncio.Task | None = None
        self._callbacks: dict[str, Callable] = {}
        self._auto_reconnect = True
        # Set when write-half death has already woken reconnect.
        self._disconnect_signaled = False
        self._rng = random.Random()

    def _connect_kwargs(self) -> dict:
        cfg = self._transport_config
        kw: dict = {"max_size": cfg.max_size if cfg.max_size is not None else 1_048_576}
        if cfg.ssl is not None:
            kw["ssl"] = cfg.ssl
        if cfg.additional_headers:
            kw["additional_headers"] = dict(cfg.additional_headers)
        if cfg.proxy is not True:
            kw["proxy"] = cfg.proxy
        if cfg.open_timeout is not None:
            kw["open_timeout"] = cfg.open_timeout
        return kw

    @property
    def is_connected(self) -> bool:
        return self._connected and self._ws is not None

    def _note_inbound(self) -> None:
        self._last_inbound = time.monotonic()
        self._inbound_since_ping = True
        self._missed_heartbeat_count = 0

    async def _signal_disconnected(self) -> None:
        """Close the socket and start reconnect when the write half dies."""
        if self._disconnect_signaled:
            return
        self._disconnect_signaled = True
        self._connected = False
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        recv = self._recv_task
        if recv is not None and not recv.done():
            recv.cancel()
        if self._auto_reconnect and (self._reconnect_task is None or self._reconnect_task.done()):
            self._reconnect_task = asyncio.create_task(self._reconnect())

    async def _ws_send(self, data: str) -> None:
        if not self._ws:
            raise RuntimeError("Not connected")
        try:
            await self._ws.send(data)
        except Exception:
            logger.warning("Market data WebSocket write failed")
            await self._signal_disconnected()
            raise

    async def connect(self) -> None:
        """Open the WebSocket and resubscribe to the registered channels."""
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
        if self._recv_task:
            self._recv_task.cancel()
        self._ws = await websockets.connect(self._url, **self._connect_kwargs())
        self._connected = True
        self._disconnect_signaled = False
        self._note_inbound()
        self._recv_task = asyncio.create_task(self._recv_loop())
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        for channel in list(self._callbacks):
            await self._send_op("subscribe", channel)
        logger.info("Market data connected to %s", self._url)

    async def disconnect(self) -> None:
        self._connected = False
        self._auto_reconnect = False
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
        if self._recv_task:
            self._recv_task.cancel()
        if self._ws:
            with contextlib.suppress(Exception):
                await self._ws.close()
            self._ws = None

    async def subscribe_public_channel(self, channel: str, callback: Callable) -> None:
        """Subscribe to ``volume``, ``open_interest`` or ``funding_rate``."""
        if channel not in PUBLIC_CHANNELS:
            raise GodarkError(
                f"unknown public channel {channel!r}; use one of {sorted(PUBLIC_CHANNELS)}"
            )
        self._callbacks[channel] = callback
        if self._ws:
            await self._send_op("subscribe", channel)

    async def unsubscribe_public_channel(self, channel: str) -> None:
        self._callbacks.pop(channel, None)
        if self._ws:
            await self._send_op("unsubscribe", channel)

    async def _send_op(self, op: str, channel: str) -> None:
        await self._ws_send(
            json.dumps({"id": str(uuid.uuid4()), "op": op, "args": [{"channel": channel}]})
        )

    async def _recv_loop(self) -> None:
        try:
            assert self._ws is not None
            async for raw in self._ws:
                self._note_inbound()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                key = subscription_callback_key(msg)
                if key is None:
                    if msg.get("type") == "error" or msg.get("code") not in (None, 0):
                        logger.warning("Market data server error: %s", msg)
                    continue
                cb = self._callbacks.get(key)
                if cb is None:
                    continue
                try:
                    result = cb(msg)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    logger.exception("Market data callback failed")
        except websockets.ConnectionClosed:
            pass
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("Market data recv error")
        finally:
            self._connected = False
            if (
                not self._disconnect_signaled
                and self._auto_reconnect
                and (self._reconnect_task is None or self._reconnect_task.done())
            ):
                self._reconnect_task = asyncio.create_task(self._reconnect())

    async def _heartbeat_loop(self) -> None:
        try:
            while self._connected:
                await asyncio.sleep(self._heartbeat_interval)
                if not self._connected:
                    break
                elapsed = time.monotonic() - self._last_inbound
                if elapsed > self._stale_timeout:
                    logger.warning(
                        "Market data stale connection (%.1fs no inbound), closing", elapsed
                    )
                    await self._signal_disconnected()
                    break
                self._missed_heartbeat_count = (
                    0 if self._inbound_since_ping else self._missed_heartbeat_count + 1
                )
                if self._missed_heartbeat_count >= self._missed_heartbeat_limit:
                    logger.warning(
                        "Market data missed %d heartbeat responses, closing",
                        self._missed_heartbeat_count,
                    )
                    await self._signal_disconnected()
                    break
                if self._ws and self._connected:
                    try:
                        await self._ws_send(
                            json.dumps({"id": str(uuid.uuid4()), "op": "ping", "args": {}})
                        )
                        self._inbound_since_ping = False
                    except Exception:
                        await self._signal_disconnected()
                        break
        except asyncio.CancelledError:
            return

    async def _reconnect(self) -> None:
        attempt = 0
        while self._auto_reconnect:
            cap = min(15.0, 1.0 * (2**attempt))
            await asyncio.sleep(self._rng.uniform(0.0, cap))
            attempt += 1
            try:
                await self.connect()
                logger.info("Market data reconnected")
                return
            except Exception as e:
                logger.warning("Market data reconnect failed: %s", e)
