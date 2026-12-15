"""REST trading client — one-shot HPKE per encrypted request."""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from typing import Any

import httpx

from godark._generated.gdx.common.v1 import error_catalog_pb2 as _ec

from . import _order_recovery, _proto
from ._hpke import SealedSession, nonce_from_u64, pinned_sequencer_static_pub
from ._identity import account_to_bytes
from ._rest_transport import RestEnvelopeError, RestTransport
from ._session import CryptoSession
from ._symbols import (
    InstrumentDecimals,
    load_instruments_from_edge,
    load_offline_decimals_map,
    load_offline_symbol_map,
)
from .client import (
    Environment,
    _infer_environment_from_edge_url,
    _resolve_api_key_id,
    _resolve_hpke_static_public_key_hex,
    _resolve_private_key_material,
    venue_order_id,
)
from .enums import (
    OrderType,
    Side,
    TimeInForce,
    header_symbol_for,
    is_terminal_order_status,
)
from .errors import EncryptionError, OrderError, SessionError, TimeoutError, UnknownOutcome
from .order_error_code import (
    make_order_error_from_json,
    raise_if_ack_reject,
    raise_whole_request_reject,
)
from .types import (
    AccountSummaryUpdate,
    BatchCancelAck,
    BatchCancelLegResult,
    BatchModifyAck,
    BatchModifyLegResult,
    MassQuoteAck,
    MassQuoteLegResult,
    OpenOrdersSnapshot,
    OrderAck,
    OrderRow,
    PlaceOrderOptions,
    PositionsSnapshot,
)

_GCM_TAG_LEN = 16


def _resolve_rest_base_url(explicit: str | None) -> str:
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip().rstrip("/")
    for key in ("GODARK_REST_URL", "GDX_REST_URL"):
        v = os.environ.get(key, "").strip()
        if v:
            return v.rstrip("/")
    ws = os.environ.get("GODARK_EDGE_URL", os.environ.get("GDX_EDGE_URL", "")).strip()
    if ws:
        return _ws_origin_to_http_rest(ws)
    return "https://api.godark-dex.com"


def _ws_origin_to_http_rest(ws_url: str) -> str:
    u = ws_url.strip().rstrip("/")
    if u.endswith("/ws/v1"):
        u = u[: -len("/ws/v1")]
    elif u.endswith("/ws"):
        u = u[: -len("/ws")]
    if u.startswith("ws://"):
        return "http://" + u.removeprefix("ws://")
    if u.startswith("wss://"):
        return "https://" + u.removeprefix("wss://")
    return u


def _new_correlation_id() -> bytes:
    return uuid.uuid4().bytes


def _env_account() -> str | None:
    for key in ("GODARK_ACCOUNT", "GDX_ACCOUNT"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return None


def _correlation_id_header_hex(correlation_id: bytes) -> str:
    if len(correlation_id) != 16:
        return correlation_id.hex() if correlation_id else ""
    value = int.from_bytes(correlation_id, "big")
    return f"{value:032x}" if value else ""


#: Get Order budget after an unknown place. Separate from the place budget.
_RECOVERY_QUERY_TIMEOUT_SEC = 30.0

_ORDER_NOT_FOUND_CODE = _ec.ORDER_ERROR_CODE_ORDER_NOT_FOUND


def _raise_if_plain_batch_reject(raw: dict[str, Any]) -> None:
    """A cleartext batch reject is an order error. An encrypted body is decrypted."""
    if raw.get("encrypted") or raw.get("encrypted_body"):
        return
    code = raw.get("error_code")
    has_code = code is not None and str(code).strip() not in ("", "0")
    if raw.get("success") is not False and not has_code:
        return
    reason = raw.get("error") if isinstance(raw.get("error"), str) else raw.get("reject_text")
    raise make_order_error_from_json(
        reason or "batch request rejected",
        str(code) if code is not None else None,
    )


def _unknown_rest_place_error(exc: BaseException) -> bool:
    """HTTP timeout, transport failure, 408 or 5xx before a definitive place ack."""
    if isinstance(exc, httpx.TimeoutException | httpx.TransportError):
        return True
    if isinstance(exc, RestEnvelopeError):
        status = exc.status
    elif isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    else:
        return False
    return status == 408 or status in {500, 502, 503, 504}


class GodarkRestClient:
    """
    REST client for Ed25519-signed API-key requests, encrypted trading, and reads.

    Protected requests are signed per call. The edge resolves the account from
    the API key and does not return it, so ``connect()`` keeps the account
    passed to the constructor or ``GODARK_ACCOUNT`` / ``GDX_ACCOUNT``. That
    account must be the one the key belongs to. Public GETs
    (``/api/v1/time``, ``/api/v1/instruments``, ``/api/v1/rate-limits``) stay
    unsigned.
    """

    def __init__(
        self,
        *,
        api_key_id: str | None = None,
        private_key: str | None = None,
        rest_base_url: str | None = None,
        account: str | None = None,
        hpke_static_public_key_hex: str | None = None,
        environment: Environment | None = None,
        symbol_map: dict[str, int] | None = None,
        decimals_map: dict[str, InstrumentDecimals] | None = None,
    ):
        from ._signature import load_private_key

        api_key_id = api_key_id or _resolve_api_key_id()
        material = _resolve_private_key_material(private_key)
        if api_key_id is None or material is None:
            raise ValueError(
                "api_key_id and private_key are required (or GODARK_API_KEY_ID and "
                "GODARK_PRIVATE_KEY / GODARK_PRIVATE_KEY_PATH)"
            )
        self._api_key_id = api_key_id
        self._private_key_material: str = material
        self._private_key = load_private_key(material)

        self._rest_base = _resolve_rest_base_url(rest_base_url)
        self._user_symbol_map = symbol_map is not None
        self._symbol_map = dict(symbol_map) if symbol_map is not None else load_offline_symbol_map()
        self._decimals_map: dict[str, InstrumentDecimals] = (
            dict(decimals_map)
            if decimals_map is not None
            else (load_offline_decimals_map() if symbol_map is None else {})
        )
        self._http = RestTransport(
            self._rest_base,
            api_key_id=self._api_key_id,
            private_key=self._private_key,
        )
        self._configured_account = account or _env_account()
        self._account = self._configured_account
        self._authenticated = False
        env = (
            environment
            if environment is not None
            else _infer_environment_from_edge_url(self._rest_base)
        )
        if not isinstance(env, Environment):
            raise TypeError("environment must be an Environment")
        self._environment = env
        # explicit → env vars → Environment preset (testnet/devnet baked; localnet none)
        self._hpke_pin_hex = _resolve_hpke_static_public_key_hex(hpke_static_public_key_hex, env)
        self._next_request_id = 1

    @property
    def authenticated(self) -> bool:
        """True after ``connect()`` has a signing key and an account."""
        return self._authenticated

    @property
    def account_str(self) -> str | None:
        return self._account

    @property
    def account(self) -> str | None:
        """Alias for ``account_str`` (WS client parity)."""
        return self._account

    def _resolve_symbol(self, symbol: str) -> int:
        sid = self._symbol_map.get(symbol)
        if sid is None:
            raise ValueError(f"unknown symbol: {symbol}")
        return sid

    def _resolve_scale(self, symbol: str) -> InstrumentDecimals:
        scale = self._decimals_map.get(symbol)
        if scale is None:
            raise ValueError(
                f"price/quantity decimals for {symbol!r} are unknown; call connect() to load "
                "instruments, or pass decimals_map with symbol_map"
            )
        return scale

    def _account_bytes(self) -> bytes:
        if self._account is None:
            raise SessionError("Not authenticated")
        return account_to_bytes(self._account)

    async def connect(self) -> None:
        if not self._user_symbol_map:
            self._symbol_map, self._decimals_map = await load_instruments_from_edge(self._rest_base)
        # The edge does not echo the account. Keep an explicit constructor or
        # env value; do not invent one from a removed token response.
        account = self._configured_account or _env_account()
        if not account and self._api_key_id and self._private_key_material:
            ws_url = self._rest_base
            if ws_url.startswith("https://"):
                ws_url = "wss://" + ws_url[len("https://") :]
            elif ws_url.startswith("http://"):
                ws_url = "ws://" + ws_url[len("http://") :]
            ws_kwargs: dict[str, Any] = {
                "api_key_id": self._api_key_id,
                "private_key": self._private_key_material,
                "base_url": ws_url,
                "environment": self._environment,
            }
            if self._hpke_pin_hex:
                ws_kwargs["hpke_static_public_key_hex"] = self._hpke_pin_hex
            from .client import GodarkClient

            async with GodarkClient(**ws_kwargs) as ws_client:
                account = ws_client.account
            if account:
                self._configured_account = account
        if not account:
            raise SessionError(
                "REST requires the account the API key belongs to "
                "(pass account= or set GODARK_ACCOUNT / GDX_ACCOUNT). "
                "The edge resolves the account from the key and does not return it."
            )
        try:
            account_to_bytes(account)
        except ValueError as exc:
            raise SessionError(f"invalid account: {exc}") from exc
        self._account = account
        self._authenticated = True

    async def disconnect(self) -> None:
        self._authenticated = False
        self._account = None
        await self._http.aclose()

    async def __aenter__(self) -> GodarkRestClient:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.disconnect()

    async def _send_encrypted_envelope(
        self,
        request_type: str,
        symbol_id: int | None,
        plaintext: bytes,
        correlation_id: bytes,
        *,
        path: str = "/api/v1/orders",
    ) -> tuple[SealedSession, dict[str, Any]]:
        """Seal ``plaintext`` for the sequencer and POST it to ``path``.

        The cleartext header carries only routing fields. ``symbol_id`` is the
        market for a book request and ``None`` for the account lane; the edge
        refuses any other combination.
        """
        if not self._authenticated:
            raise SessionError("not authenticated – call connect() first")
        header_symbol = header_symbol_for(request_type, symbol_id)
        recipient = pinned_sequencer_static_pub(self._hpke_pin_hex)
        account = self._account_bytes()
        request_id = self._next_request_id
        self._next_request_id += 1
        encapped, sealed = CryptoSession.setup_rest(recipient, account, request_id)

        nonce = 0
        body_length = len(plaintext) + _GCM_TAG_LEN
        aad = _proto.build_request_header_aad(
            account=account,
            symbol_id=header_symbol,
            request_type_str=request_type,
            nonce=nonce,
            body_length=body_length,
            correlation_id=correlation_id,
            conn_id=0,
        )
        ciphertext = sealed.seal_c2s(nonce_from_u64(nonce), aad, plaintext)

        header: dict[str, Any] = {
            "request_type": request_type,
            "nonce": nonce,
            "body_length": body_length,
            "correlation_id": _correlation_id_header_hex(correlation_id),
        }
        if header_symbol is not None:
            header["symbol_id"] = header_symbol
        body: dict[str, Any] = {
            "header": header,
            "encrypted_body": base64.b64encode(ciphertext).decode("ascii"),
            "encapped_key": base64.b64encode(encapped).decode("ascii"),
            "request_id": request_id,
        }
        raw = await self._http.post_encrypted(path=path, body=body)
        return sealed, raw

    async def _send_encrypted(
        self,
        request_type: str,
        symbol_id: int | None,
        plaintext: bytes,
        correlation_id: bytes,
        *,
        path: str = "/api/v1/orders",
    ) -> OrderAck:
        sealed, raw = await self._send_encrypted_envelope(
            request_type, symbol_id, plaintext, correlation_id, path=path
        )
        return self._parse_ack(raw, sealed)

    async def _send_encrypted_order(
        self,
        request_type: str,
        symbol_id: int,
        plaintext: bytes,
        correlation_id: bytes,
    ) -> OrderAck:
        return await self._send_encrypted(request_type, symbol_id, plaintext, correlation_id)

    def _parse_ack(self, raw: dict[str, Any], sealed: SealedSession | None = None) -> OrderAck:
        if raw.get("encrypted") or raw.get("encrypted_body"):
            if sealed is None:
                raise EncryptionError("encrypted REST ack requires one-shot HPKE session")
            return self._decrypt_rest_ack(raw, sealed)
        # Only a sealed ack confirms a command. A cleartext reply is a refusal.
        code = raw.get("error_code")
        if raw.get("success") is True and (code is None or str(code).strip() in ("", "0")):
            raise OrderError("cleartext success ack refused: only a sealed ack confirms a command")
        raise make_order_error_from_json(
            raw.get("error") or raw.get("reject_text") or "order rejected",
            str(code) if code is not None else None,
        )

    def _decrypt_rest_plaintext(self, msg: dict[str, Any], sealed: SealedSession) -> bytes:
        ct_b64 = msg.get("encrypted_body", "")
        ct = base64.b64decode(ct_b64)
        nonce = int(msg.get("nonce", 0))
        message_type = str(msg.get("message_type", "ack"))
        fencing_epoch = int(msg.get("fencing_epoch", 0))
        aad = _proto.build_response_header_aad(
            account=self._account_bytes(),
            message_type_str=message_type,
            body_length=len(ct),
            nonce=nonce,
            fencing_epoch=fencing_epoch,
            correlation_id=_proto.response_correlation_id_bytes(msg.get("correlation_id")),
            session_seq=int(msg.get("session_seq") or 0),
        )
        try:
            return sealed.open_s2c(nonce_from_u64(nonce), aad, ct)
        except Exception as e:
            raise EncryptionError(f"Failed to decrypt REST reply: {e}") from e

    def _decrypt_rest_ack(self, msg: dict[str, Any], sealed: SealedSession) -> OrderAck:
        plaintext = self._decrypt_rest_plaintext(msg, sealed)
        ack_dict = _proto.parse_node_response(plaintext)
        if ack_dict.get("type") != "ack":
            raise OrderError(f"Expected ack, got {ack_dict.get('type')}")
        if not ack_dict.get("success"):
            raw_code = ack_dict.get("error_code")
            raise make_order_error_from_json(
                ack_dict.get("reject_text"),
                str(raw_code) if raw_code is not None else None,
            )
        order_id = str(ack_dict.get("order_id", ""))
        return OrderAck(
            order_id=order_id,
            success=True,
            sequence=str(ack_dict.get("sequence", "")),
        )

    def _decrypt_rest_node_response(
        self, msg: dict[str, Any], sealed: SealedSession
    ) -> tuple[str, Any]:
        plaintext = self._decrypt_rest_plaintext(msg, sealed)
        return _proto.parse_node_response_snapshot(
            plaintext, message_type=str(msg.get("message_type", "ack"))
        )

    async def _snapshot_rpc(
        self,
        request_type: str,
        build_proto,
        path: str,
    ) -> tuple[str, Any]:
        if not self._authenticated:
            raise SessionError("not authenticated – call connect() first")
        corr_id = _new_correlation_id()
        plaintext = build_proto(self._account_bytes(), corr_id)
        sealed, raw = await self._send_encrypted_envelope(
            request_type, None, plaintext, corr_id, path=path
        )
        if raw.get("encrypted") or raw.get("encrypted_body"):
            return self._decrypt_rest_node_response(raw, sealed)
        raise OrderError(f"expected encrypted snapshot reply for {request_type}")

    async def get_open_orders(self) -> OpenOrdersSnapshot:
        """Live open orders via encrypted ``POST /api/v1/openOrders``."""
        variant, parsed = await self._snapshot_rpc(
            "get_open_orders",
            _proto.build_get_open_orders_proto,
            "/api/v1/openOrders",
        )
        if variant != "open_orders_snapshot":
            raise OrderError(f"expected open_orders_snapshot, got {variant}")
        return parsed

    async def get_positions(self) -> PositionsSnapshot:
        """Live positions via encrypted ``POST /api/v1/positions``."""
        variant, parsed = await self._snapshot_rpc(
            "get_positions",
            _proto.build_get_positions_proto,
            "/api/v1/positions",
        )
        if variant != "positions_snapshot":
            raise OrderError(f"expected positions_snapshot, got {variant}")
        return parsed

    async def get_account(self) -> AccountSummaryUpdate:
        """Live account summary via encrypted ``POST /api/v1/account``."""
        variant, parsed = await self._snapshot_rpc(
            "get_account",
            _proto.build_get_account_proto,
            "/api/v1/account",
        )
        if variant != "account_update":
            raise OrderError(f"expected account_update, got {variant}")
        return parsed

    async def get_time(self) -> dict[str, Any]:
        """``GET /api/v1/time`` — public server clock (no connect required)."""
        return await self._http.time_public()

    async def get_instruments(self) -> dict[str, Any]:
        """``GET /api/v1/instruments`` — public instrument metadata."""
        return await self._http.instruments_public()

    async def get_rate_limits(self) -> dict[str, Any]:
        """``GET /api/v1/rate-limits`` — public rate-limit policy."""
        return await self._http.rate_limits_public()

    async def place_order(
        self,
        symbol: str,
        side: str | Side,
        *,
        quantity: str | None,
        order_type: str | OrderType,
        price: str | None = None,
        time_in_force: str | TimeInForce = "GTC",
        aon: bool = False,
        min_fill_size: str | None = None,
        expiry_time: int | None = None,
        options: PlaceOrderOptions | None = None,
        client_order_id: str | None = None,
    ) -> OrderAck:
        """Place order.

        ``client_order_id`` is sealed inside ``PlaceOrderInput``. A timeout or
        disconnect before a definitive ack queries encrypted Get Order exactly
        once by that client id. A confirmed miss is :class:`RetryablePlace`.
        Disconnect does not cancel resting orders.
        """
        ot = order_type
        symbol_id = self._resolve_symbol(symbol)
        side_str = side.value if isinstance(side, Side) else side
        otype_str = ot.value if isinstance(ot, OrderType) else ot
        tif_str = time_in_force.value if isinstance(time_in_force, TimeInForce) else time_in_force
        corr_id = _new_correlation_id()
        coid = _proto.normalize_client_order_id(client_order_id) or ""

        plaintext = _proto.build_place_order_proto(
            symbol_id=symbol_id,
            side=side_str,
            order_type=otype_str,
            quantity=quantity,
            account=self._account_bytes(),
            price=price,
            time_in_force=tif_str,
            aon=aon,
            min_fill_size=min_fill_size,
            expiry_time=expiry_time,
            correlation_id_bytes=corr_id,
            options=options,
            scale=self._resolve_scale(symbol),
            client_order_id=coid or None,
        )

        try:
            return await self._send_encrypted_order(
                "place",
                symbol_id,
                plaintext,
                corr_id,
            )
        except BaseException as exc:
            if not _unknown_rest_place_error(exc):
                raise
            if not coid:
                raise UnknownOutcome(
                    "place outcome unknown; no client_order_id to query; do not retry the place"
                ) from exc
            return await _order_recovery.resolve_unknown_place(
                lambda: self.get_order_by_client_id(coid),
                exc,
                timeout=_RECOVERY_QUERY_TIMEOUT_SEC,
            )

    async def cancel_order(self, order_id: str, symbol: str) -> OrderAck:
        """Cancel a resting order on ``symbol``'s book by venue order id."""
        return await self._cancel_order_on(order_id, self._resolve_symbol(symbol))

    async def _cancel_order_on(self, order_id: str, symbol_id: int) -> OrderAck:
        corr_id = _new_correlation_id()
        plaintext = _proto.build_cancel_order_proto(
            order_id=venue_order_id(order_id),
            account=self._account_bytes(),
            symbol_id=symbol_id,
            correlation_id_bytes=corr_id,
        )
        return await self._send_encrypted("cancel", symbol_id, plaintext, corr_id)

    async def cancel_order_by_client_id(self, client_order_id: str) -> OrderAck:
        """Get Order by client id, then cancel the returned venue order id.

        The cancel uses the symbol on the returned row. A terminal row raises
        :class:`OrderError` and sends no cancel.
        """
        coid = _proto.require_client_order_id(client_order_id)
        row = await self.get_order_by_client_id(coid)
        _order_recovery.check_cancellable_row(row)
        return await self._cancel_order_on(row.order_id, int(row.symbol_id))

    async def modify_order(
        self,
        order_id: str,
        symbol: str,
        *,
        new_price: str | None = None,
        new_quantity: str | None = None,
    ) -> OrderAck:
        """Modify a resting order's price or quantity (decimal strings)."""
        oid = venue_order_id(order_id, call="modify_order(order_id, symbol, new_price=...)")
        if new_price is None and new_quantity is None:
            raise ValueError("modify_order needs new_price or new_quantity")
        symbol_id = self._resolve_symbol(symbol)
        corr_id = _new_correlation_id()
        plaintext = _proto.build_modify_order_proto(
            order_id=oid,
            account=self._account_bytes(),
            symbol_id=symbol_id,
            new_price=new_price,
            new_quantity=new_quantity,
            correlation_id_bytes=corr_id,
            scale=self._resolve_scale(symbol),
        )
        return await self._send_encrypted("modify", symbol_id, plaintext, corr_id)

    async def _fetch_order_row(
        self, *, order_id: int = 0, client_order_id: str | None = None
    ) -> OrderRow:
        if not self._authenticated:
            raise SessionError("not authenticated – call connect() first")
        corr_id = _new_correlation_id()
        plaintext = _proto.build_get_order_proto(
            self._account_bytes(),
            corr_id,
            order_id=order_id,
            client_order_id=client_order_id,
        )
        try:
            sealed, raw = await self._send_encrypted_envelope("get_order", None, plaintext, corr_id)
        except RestEnvelopeError as exc:
            if exc.code == _ORDER_NOT_FOUND_CODE:
                raise _order_recovery.order_not_found_error() from exc
            raise
        if not (raw.get("encrypted") or raw.get("encrypted_body")):
            raise OrderError("expected encrypted Get Order reply")
        variant, parsed = self._decrypt_rest_node_response(raw, sealed)
        return _order_recovery.order_row_from_query(variant, parsed)

    async def get_order(self, order_id: str) -> OrderRow:
        """Decrypt ``GetOrderReply`` for a venue order id.

        Unknown orders and orders owned by another account are the same
        ``ORDER_NOT_FOUND`` error.
        """
        return await self._fetch_order_row(
            order_id=venue_order_id(order_id, call="get_order(order_id)")
        )

    async def get_order_by_client_id(self, client_order_id: str) -> OrderRow:
        """Decrypt Get Order with ``client_order_id`` set and ``order_id`` unset."""
        coid = _proto.require_client_order_id(client_order_id)
        return await self._fetch_order_row(client_order_id=coid)

    async def await_terminal_status(
        self,
        order_id: str,
        *,
        timeout_sec: float = 120.0,
        poll_interval_sec: float = 0.25,
    ) -> OrderRow:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_sec
        while loop.time() < deadline:
            row = await self.get_order(order_id)
            if is_terminal_order_status(row.status):
                return row
            await asyncio.sleep(poll_interval_sec)
        raise TimeoutError(f"order {order_id} did not reach terminal status within {timeout_sec}s")

    async def get_funding_rates(self) -> list[Any]:
        """``GET /api/v1/market-data/funding-rates`` — public snapshot (no connect required)."""
        return await self._http.get_funding_rates()

    async def get_open_interest(self) -> list[Any]:
        """``GET /api/v1/market-data/open-interest`` — public snapshot (no connect required)."""
        return await self._http.get_open_interest()

    async def get_volume(self) -> dict[str, Any]:
        """``GET /api/v1/market-data/volume`` — public 24h volume snapshot (no connect required)."""
        return await self._http.get_volume()

    async def get_history_records(
        self,
        kind: str = "order",
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ):
        """``GET /api/v1/history/records``. Returns sealed envelopes, not plaintext.

        Open each envelope with ``godark.open_order_history(envelope, key.private_key)``,
        where ``key = godark.parse_viewing_key(text)`` and ``text`` is the
        ``gdxview1...`` key exported from the web app (Settings, Encryption).
        """
        from ._history import page_from_json

        params: dict[str, Any] = {"kind": kind}
        if limit is not None:
            params["limit"] = limit
        if cursor:
            params["cursor"] = cursor
        response = await self._http._signed("GET", "/api/v1/history/records", params=params)
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("history response is not an object")
        return page_from_json(body)

    async def update_leverage(self, symbol: str, leverage: int) -> OrderAck:
        """Send encrypted leverage update via ``POST /api/v1/leverage``."""
        symbol_id = self._resolve_symbol(symbol)
        corr_id = _new_correlation_id()
        plaintext = _proto.build_update_leverage_proto(
            account=self._account_bytes(),
            symbol_id=symbol_id,
            leverage=leverage,
            correlation_id_bytes=corr_id,
        )
        return await self._send_encrypted(
            "update_leverage", symbol_id, plaintext, corr_id, path="/api/v1/leverage"
        )

    async def mass_quote(
        self,
        symbol: str,
        legs: list[dict[str, Any]],
        *,
        post_only: bool | None = None,
    ) -> MassQuoteAck:
        """Bulk cancel-replace via encrypted ``POST /api/v1/orders/massQuote``."""
        symbol_id = self._resolve_symbol(symbol)
        corr_id = _new_correlation_id()
        plaintext = _proto.build_mass_quote_proto(
            symbol_id=symbol_id,
            account=self._account_bytes(),
            legs=legs,
            correlation_id_bytes=corr_id,
            post_only=post_only,
            scale=self._resolve_scale(symbol),
        )
        sealed, raw = await self._send_encrypted_envelope(
            "mass_quote", symbol_id, plaintext, corr_id, path="/api/v1/orders/massQuote"
        )
        return self._parse_mass_quote_rest(raw, sealed)

    async def batch_cancel(self, symbol: str, order_ids: list[int]) -> BatchCancelAck:
        """Cancel up to 20 resting orders via encrypted ``POST /api/v1/orders``."""
        symbol_id = self._resolve_symbol(symbol)
        corr_id = _new_correlation_id()
        plaintext = _proto.build_batch_cancel_proto(
            symbol_id=symbol_id,
            account=self._account_bytes(),
            order_ids=order_ids,
            correlation_id_bytes=corr_id,
        )
        sealed, raw = await self._send_encrypted_envelope(
            "batch_cancel", symbol_id, plaintext, corr_id
        )
        return self._parse_batch_cancel_rest(raw, sealed)

    async def batch_modify(self, symbol: str, legs: list[dict[str, Any]]) -> BatchModifyAck:
        """Amend up to 20 resting orders via encrypted ``POST /api/v1/orders``."""
        symbol_id = self._resolve_symbol(symbol)
        corr_id = _new_correlation_id()
        plaintext = _proto.build_batch_modify_proto(
            symbol_id=symbol_id,
            account=self._account_bytes(),
            legs=legs,
            correlation_id_bytes=corr_id,
            scale=self._resolve_scale(symbol),
        )
        sealed, raw = await self._send_encrypted_envelope(
            "batch_modify", symbol_id, plaintext, corr_id
        )
        return self._parse_batch_modify_rest(raw, sealed)

    def _parse_mass_quote_rest(self, raw: dict[str, Any], sealed: SealedSession) -> MassQuoteAck:
        _raise_if_plain_batch_reject(raw)
        plaintext = self._decrypt_rest_plaintext(raw, sealed)
        raise_if_ack_reject(raw.get("message_type"), plaintext)
        parsed = _proto.parse_mass_quote_ack(plaintext)
        raise_whole_request_reject(parsed)
        results = [
            MassQuoteLegResult(
                leg_index=r["leg_index"],
                status=r["status"],
                cancelled_order_id=(
                    str(r["cancelled_order_id"]) if r.get("cancelled_order_id") else None
                ),
                new_order_id=str(r["new_order_id"]) if r.get("new_order_id") else None,
                error_code=r.get("error_code"),
                fill_count=r.get("fill_count", 0),
            )
            for r in parsed.get("results", [])
        ]
        success = bool(results) and all(r.status != "failed" for r in results)
        return MassQuoteAck(
            success=success,
            sequence=str(parsed.get("sequence", "")),
            results=results,
        )

    def _parse_batch_cancel_rest(
        self, raw: dict[str, Any], sealed: SealedSession
    ) -> BatchCancelAck:
        _raise_if_plain_batch_reject(raw)
        plaintext = self._decrypt_rest_plaintext(raw, sealed)
        raise_if_ack_reject(raw.get("message_type"), plaintext)
        parsed = _proto.parse_batch_cancel_ack(plaintext)
        raise_whole_request_reject(parsed)
        results = [
            BatchCancelLegResult(
                order_id=str(r["order_id"]),
                cancelled=r["cancelled"],
                error_code=r.get("error_code"),
            )
            for r in parsed.get("results", [])
        ]
        success = bool(results) and all(r.cancelled for r in results)
        return BatchCancelAck(
            success=success,
            sequence=str(parsed.get("sequence", "")),
            results=results,
        )

    def _parse_batch_modify_rest(
        self, raw: dict[str, Any], sealed: SealedSession
    ) -> BatchModifyAck:
        _raise_if_plain_batch_reject(raw)
        plaintext = self._decrypt_rest_plaintext(raw, sealed)
        raise_if_ack_reject(raw.get("message_type"), plaintext)
        parsed = _proto.parse_batch_modify_ack(plaintext)
        raise_whole_request_reject(parsed)
        results = [
            BatchModifyLegResult(
                order_id=str(r["order_id"]),
                modified=r["modified"],
                error_code=r.get("error_code"),
            )
            for r in parsed.get("results", [])
        ]
        success = bool(results) and all(r.modified for r in results)
        return BatchModifyAck(
            success=success,
            sequence=str(parsed.get("sequence", "")),
            results=results,
        )
