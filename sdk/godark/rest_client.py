"""REST trading client — one-shot HPKE per encrypted request."""

from __future__ import annotations

import asyncio
import base64
import os
import time
import uuid
from typing import Any, Literal

import httpx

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
from .client import Environment, _resolve_hpke_static_public_key_hex, _resolve_private_key_material
from .enums import (
    OrderType,
    Side,
    TimeInForce,
    is_terminal_order_status,
)
from .errors import EncryptionError, OrderError, SessionError, TimeoutError, UnknownOutcome
from .order_error_code import make_order_error_from_json, raise_whole_request_reject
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
    return "https://api.devnet.godark-dex.com"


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


def _infer_environment_from_rest_url(rest_base: str) -> Environment:
    """Infer Environment from REST origin host (testnet/devnet pins; localnet none)."""
    host = rest_base.strip().lower()
    # Strip scheme
    for prefix in ("https://", "http://", "wss://", "ws://"):
        if host.startswith(prefix):
            host = host[len(prefix) :]
            break
    host = host.split("/")[0].split(":")[0]
    if host in ("127.0.0.1", "localhost") or host.endswith(".localhost"):
        return Environment.LOCALNET
    if "devnet" in host:
        return Environment.DEVNET
    if "godark-dex.com" in host:
        return Environment.TESTNET
    return Environment.TESTNET


def _new_correlation_id() -> bytes:
    return uuid.uuid4().bytes


def _timestamp_ns() -> int:
    return int(time.time() * 1_000_000_000)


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

_ORDER_NOT_FOUND_CODE = 2003


def _raise_if_plain_batch_reject(raw: dict[str, Any]) -> None:
    """A cleartext batch reject is an order error. An encrypted body is decrypted."""
    if raw.get("encrypted") or raw.get("encrypted_body") or raw.get("ciphertext"):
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
    """HTTP timeout, transport failure, or 5xx before a definitive place ack."""
    if isinstance(exc, httpx.TimeoutException | httpx.TransportError):
        return True
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    code = exc.response.status_code
    return code == 408 or code in {500, 502, 503, 504}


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
        api_key: str | None = None,
        *,
        api_key_id: str | None = None,
        private_key: str | None = None,
        rest_base_url: str | None = None,
        account: str | None = None,
        hpke_static_public_key_hex: str | None = None,
        environment: Environment | None = None,
        symbol_map: dict[str, int] | None = None,
        user_uuid: str | None = None,
    ):
        if api_key_id is not None or private_key is not None:
            if api_key is not None:
                raise ValueError("use either api_key or (api_key_id, private_key), not both")
            material = _resolve_private_key_material(private_key)
            if api_key_id is None or material is None:
                raise ValueError("api_key_id and private_key must be provided together")
            from ._signature import load_private_key

            self._api_key_id = api_key_id
            self._private_key_material: str | None = material
            self._private_key = load_private_key(material)
        elif api_key is not None:
            self._api_key_id = None
            self._private_key_material = None
            self._private_key = None
        else:
            raise ValueError("provide api_key or both api_key_id and private_key")

        self._rest_base = _resolve_rest_base_url(rest_base_url)
        self._user_symbol_map = symbol_map is not None
        self._symbol_map = dict(symbol_map) if symbol_map is not None else load_offline_symbol_map()
        self._decimals_map: dict[str, InstrumentDecimals] = (
            load_offline_decimals_map() if symbol_map is None else {}
        )
        self._http = RestTransport(
            self._rest_base,
            api_key_id=self._api_key_id,
            private_key=self._private_key,
        )
        if account is not None and user_uuid is not None:
            raise ValueError("use account, not both account and deprecated user_uuid")
        self._configured_account = account or user_uuid or _env_account()
        self._account = self._configured_account
        self._authenticated = False
        self._recovery_get_sent = False
        env = (
            environment
            if environment is not None
            else _infer_environment_from_rest_url(self._rest_base)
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

    @property
    def user_uuid(self) -> str | None:
        """Deprecated compatibility alias for :attr:`account`."""
        return self._account

    def _resolve_symbol(self, symbol: str) -> int:
        sid = self._symbol_map.get(symbol)
        if sid is None:
            raise ValueError(f"unknown symbol: {symbol}")
        return sid

    def _resolve_scale(self, symbol: str) -> InstrumentDecimals:
        scale = self._decimals_map.get(symbol)
        if scale is not None:
            return scale
        return InstrumentDecimals(price_decimals=8, quantity_decimals=8)

    def _account_bytes(self) -> bytes:
        if self._account is None:
            raise SessionError("Not authenticated")
        return account_to_bytes(self._account)

    async def connect(self) -> None:
        if not self._user_symbol_map:
            self._symbol_map, self._decimals_map = await load_instruments_from_edge(self._rest_base)
        if not (self._api_key_id and self._private_key is not None):
            raise SessionError("REST requires api_key_id and private_key to sign requests")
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
        symbol_id: int,
        plaintext: bytes,
        correlation_id: bytes,
        *,
        route: Literal["post_orders", "post_leverage", "delete", "patch", "post_path"],
        order_id: str | None = None,
        header_leverage: int | None = None,
        post_path: str | None = None,
    ) -> tuple[SealedSession, dict[str, Any]]:
        if not self._authenticated:
            raise SessionError("not authenticated – call connect() first")
        recipient = pinned_sequencer_static_pub(self._hpke_pin_hex)
        account = self._account_bytes()
        request_id = self._next_request_id
        self._next_request_id += 1
        encapped, sealed = CryptoSession.setup_rest(recipient, account, request_id)

        nonce = 0
        body_length = len(plaintext) + _GCM_TAG_LEN
        aad = _proto.build_order_header_aad(
            account=self._account_bytes(),
            symbol_id=symbol_id,
            request_type_str=request_type,
            nonce=nonce,
            body_length=body_length,
            correlation_id=correlation_id,
            conn_id=0,
        )
        ciphertext = sealed.seal_c2s(nonce_from_u64(nonce), aad, plaintext)

        body: dict[str, Any] = {
            "header": {
                "symbol_id": symbol_id,
                "request_type": request_type,
                "nonce": nonce,
                "body_length": body_length,
                "correlation_id": _correlation_id_header_hex(correlation_id),
            },
            "encrypted_body": base64.b64encode(ciphertext).decode("ascii"),
            "encapped_key": base64.b64encode(encapped).decode("ascii"),
            "request_id": request_id,
        }
        if header_leverage is not None:
            body["header"]["leverage"] = header_leverage

        if route == "post_orders":
            raw = await self._http.post_encrypted_order(body=body)
        elif route == "post_leverage":
            raw = await self._http.post_encrypted_leverage(body=body)
        elif route == "post_path":
            if not post_path:
                raise ValueError("post_path route requires post_path")
            raw = await self._http.post_encrypted(path=post_path, body=body)
        elif route == "delete":
            if not order_id:
                raise ValueError("delete route requires order_id")
            raw = await self._http.delete_encrypted_order(order_id=order_id, body=body)
        else:
            if not order_id:
                raise ValueError("patch route requires order_id")
            raw = await self._http.patch_encrypted_order(order_id=order_id, body=body)
        return sealed, raw

    async def _send_encrypted(
        self,
        request_type: str,
        symbol_id: int,
        plaintext: bytes,
        correlation_id: bytes,
        *,
        route: Literal["post_orders", "post_leverage", "delete", "patch", "post_path"],
        order_id: str | None = None,
        header_leverage: int | None = None,
        post_path: str | None = None,
    ) -> OrderAck:
        sealed, raw = await self._send_encrypted_envelope(
            request_type,
            symbol_id,
            plaintext,
            correlation_id,
            route=route,
            order_id=order_id,
            header_leverage=header_leverage,
            post_path=post_path,
        )
        return self._parse_ack(raw, sealed)

    async def _send_encrypted_order(
        self,
        request_type: str,
        symbol_id: int,
        plaintext: bytes,
        correlation_id: bytes = b"",
    ) -> OrderAck:
        return await self._send_encrypted(
            request_type,
            symbol_id,
            plaintext,
            correlation_id,
            route="post_orders",
        )

    def _parse_ack(self, raw: dict[str, Any], sealed: SealedSession | None = None) -> OrderAck:
        if raw.get("encrypted") or raw.get("encrypted_body"):
            if sealed is None:
                raise EncryptionError("encrypted REST ack requires one-shot HPKE session")
            return self._decrypt_rest_ack(raw, sealed)
        if not raw.get("success", True):
            raise OrderError(
                raw.get("error", "order rejected"),
                error_code=raw.get("error_code"),
            )
        return OrderAck(
            order_id=str(raw.get("order_id", "")),
            success=True,
            sequence=str(raw.get("sequence", "")),
        )

    def _decrypt_rest_plaintext(self, msg: dict[str, Any], sealed: SealedSession) -> bytes:
        ct_b64 = msg.get("encrypted_body", "") or msg.get("ciphertext", "")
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
            plaintext = sealed.open_s2c(nonce_from_u64(nonce), aad, ct)
        except Exception as e:
            raise EncryptionError(f"Failed to decrypt REST reply: {e}") from e
        return _proto.parse_node_response_snapshot(plaintext, message_type=message_type)

    async def _snapshot_rpc(
        self,
        request_type: str,
        build_proto,
        path: str,
    ) -> tuple[str, Any]:
        corr_id = _new_correlation_id()
        plaintext = build_proto(self._account_bytes(), corr_id)
        header_symbol_id = self._symbol_map.get("BTC-USDC-PERP")
        if header_symbol_id is None:
            header_symbol_id = next(iter(self._symbol_map.values()), 1)
        if not self._authenticated:
            raise SessionError("not authenticated – call connect() first")
        recipient = pinned_sequencer_static_pub(self._hpke_pin_hex)
        account = self._account_bytes()
        request_id = self._next_request_id
        self._next_request_id += 1
        encapped, sealed = CryptoSession.setup_rest(recipient, account, request_id)
        nonce = 0
        body_length = len(plaintext) + _GCM_TAG_LEN
        aad = _proto.build_order_header_aad(
            account=self._account_bytes(),
            symbol_id=header_symbol_id,
            request_type_str=request_type,
            nonce=nonce,
            body_length=body_length,
            correlation_id=corr_id,
            conn_id=0,
        )
        ciphertext = sealed.seal_c2s(nonce_from_u64(nonce), aad, plaintext)
        body: dict[str, Any] = {
            "header": {
                "symbol_id": header_symbol_id,
                "request_type": request_type,
                "nonce": nonce,
                "body_length": body_length,
                "correlation_id": _correlation_id_header_hex(corr_id),
            },
            "encrypted_body": base64.b64encode(ciphertext).decode("ascii"),
            "encapped_key": base64.b64encode(encapped).decode("ascii"),
            "request_id": request_id,
        }
        raw = await self._http.post_encrypted(path=path, body=body)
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
        if variant not in ("account_summary_update", "account_margin_update", "account_update"):
            raise OrderError(f"expected account_summary_update, got {variant}")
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
        type: str | OrderType | None = None,
        order_type: str | OrderType | None = None,
        price: str | None = None,
        time_in_force: str | TimeInForce = "GTC",
        aon: bool = False,
        min_fill_size: str | None = None,
        expiry_time: int | None = None,
        options: PlaceOrderOptions | None = None,
        client_order_id: str | None = None,
    ) -> OrderAck:
        """Place order. Accept docs alias ``type=`` or ``order_type=``.

        ``client_order_id`` is sealed inside ``PlaceOrderInput``. A timeout or
        disconnect before a definitive ack queries encrypted Get Order exactly
        once by that client id. A confirmed miss is :class:`RetryablePlace`.
        Disconnect does not cancel resting orders.
        """
        ot = type if type is not None else order_type
        if ot is None:
            raise ValueError("provide type= or order_type=")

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
            timestamp=_timestamp_ns(),
            scale=self._resolve_scale(symbol),
            client_order_id=coid or None,
        )

        self._recovery_get_sent = False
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
                lambda: self._recovery_get_once(coid),
                exc,
                timeout=_RECOVERY_QUERY_TIMEOUT_SEC,
            )

    async def _recovery_get_once(self, coid: str) -> OrderRow:
        """Send the one recovery Get. A second call does not send again."""
        if self._recovery_get_sent:
            raise UnknownOutcome("place outcome is unknown because Get Order was already sent")
        self._recovery_get_sent = True
        return await self.get_order_by_client_id(coid)

    async def cancel_order(self, order_id: str, symbol: str = "BTC-USDC-PERP") -> OrderAck:
        return await self._cancel_order_on(order_id, self._resolve_symbol(symbol))

    async def _cancel_order_on(self, order_id: str, symbol_id: int) -> OrderAck:
        corr_id = _new_correlation_id()
        plaintext = _proto.build_cancel_order_proto(
            order_id=int(order_id),
            account=self._account_bytes(),
            symbol_id=symbol_id,
            correlation_id_bytes=corr_id,
        )
        return await self._send_encrypted(
            "cancel",
            symbol_id,
            plaintext,
            corr_id,
            route="delete",
            order_id=str(order_id),
        )

    async def cancel_order_by_client_id(
        self, client_order_id: str, symbol: str | None = None
    ) -> OrderAck:
        """Get Order by client id, then cancel the returned venue order id.

        The cancel uses the symbol on the returned row. ``symbol`` is kept for
        compatibility and is ignored. A terminal row raises :class:`OrderError`
        and sends no cancel.
        """
        del symbol
        coid = _proto.require_client_order_id(client_order_id)
        row = await self.get_order_by_client_id(coid)
        _order_recovery.check_cancellable_row(row)
        return await self._cancel_order_on(row.order_id, int(row.symbol_id))

    async def modify_order(
        self,
        order_id: str,
        symbol: str = "BTC-USDC-PERP",
        *,
        new_price: str | None = None,
        new_quantity: str | None = None,
        new_trigger_price: str | None = None,
    ) -> OrderAck:
        symbol_id = self._resolve_symbol(symbol)
        corr_id = _new_correlation_id()
        plaintext = _proto.build_modify_order_proto(
            order_id=int(order_id),
            account=self._account_bytes(),
            symbol_id=symbol_id,
            new_price=new_price,
            new_quantity=new_quantity,
            new_trigger_price=new_trigger_price,
            correlation_id_bytes=corr_id,
            scale=self._resolve_scale(symbol),
        )
        return await self._send_encrypted(
            "modify",
            symbol_id,
            plaintext,
            corr_id,
            route="patch",
            order_id=str(order_id),
        )

    def _query_symbol_id(self) -> int:
        symbol_id = self._symbol_map.get("BTC-USDC-PERP")
        if symbol_id is None:
            symbol_id = next(iter(self._symbol_map.values()), 1)
        return symbol_id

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
            sealed, raw = await self._send_encrypted_envelope(
                "get_order",
                self._query_symbol_id(),
                plaintext,
                corr_id,
                route="post_orders",
            )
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
        venue_id = int(order_id)
        if venue_id <= 0:
            raise ValueError("order_id must be a non-zero venue id")
        return await self._fetch_order_row(order_id=venue_id)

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
        deadline = asyncio.get_event_loop().time() + timeout_sec
        while asyncio.get_event_loop().time() < deadline:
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

    async def update_leverage(self, symbol: str, leverage: int) -> OrderAck:
        """Send encrypted leverage update via ``POST /api/v1/leverage``."""
        symbol_id = self._resolve_symbol(symbol)
        lev = max(1, int(leverage))
        corr_id = _new_correlation_id()
        plaintext = _proto.build_update_leverage_proto(
            account=self._account_bytes(),
            symbol_id=symbol_id,
            leverage=lev,
            correlation_id_bytes=corr_id,
        )
        return await self._send_encrypted(
            "update_leverage",
            symbol_id,
            plaintext,
            corr_id,
            route="post_leverage",
            header_leverage=lev,
        )

    async def mass_quote(
        self,
        symbol: str,
        legs: list[dict[str, Any]],
        *,
        leverage: int = 1,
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
            leverage=leverage,
            post_only=post_only,
            scale=self._resolve_scale(symbol),
        )
        sealed, raw = await self._send_encrypted_envelope(
            "mass_quote",
            symbol_id,
            plaintext,
            corr_id,
            route="post_path",
            post_path="/api/v1/orders/massQuote",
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
            "batch_cancel",
            symbol_id,
            plaintext,
            corr_id,
            route="post_orders",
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
            "batch_modify",
            symbol_id,
            plaintext,
            corr_id,
            route="post_orders",
        )
        return self._parse_batch_modify_rest(raw, sealed)

    def _parse_mass_quote_rest(self, raw: dict[str, Any], sealed: SealedSession) -> MassQuoteAck:
        _raise_if_plain_batch_reject(raw)
        plaintext = self._decrypt_rest_plaintext(raw, sealed)
        parsed = _proto.parse_mass_quote_ack(plaintext)
        if parsed.get("type") != "mass_quote_ack":
            reject = _proto.parse_node_response(plaintext)
            if reject.get("type") == "ack" and not reject.get("success", True):
                raise make_order_error_from_json(
                    reject.get("reject_text") or reject.get("message"),
                    str(reject["error_code"]) if reject.get("error_code") is not None else None,
                )
            raise OrderError(f"expected mass_quote_ack, got {parsed.get('type')}")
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
        parsed = _proto.parse_batch_cancel_ack(plaintext)
        if parsed.get("type") != "batch_cancel_ack":
            reject = _proto.parse_node_response(plaintext)
            if reject.get("type") == "ack" and not reject.get("success", True):
                raise make_order_error_from_json(
                    reject.get("reject_text") or reject.get("message"),
                    str(reject["error_code"]) if reject.get("error_code") is not None else None,
                )
            raise OrderError(f"expected batch_cancel_ack, got {parsed.get('type')}")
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
        parsed = _proto.parse_batch_modify_ack(plaintext)
        if parsed.get("type") != "batch_modify_ack":
            reject = _proto.parse_node_response(plaintext)
            if reject.get("type") == "ack" and not reject.get("success", True):
                raise make_order_error_from_json(
                    reject.get("reject_text") or reject.get("message"),
                    str(reject["error_code"]) if reject.get("error_code") is not None else None,
                )
            raise OrderError(f"expected batch_modify_ack, got {parsed.get('type')}")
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
