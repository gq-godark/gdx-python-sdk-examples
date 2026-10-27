"""Async HTTP transport for docs-shaped REST endpoints under ``/api/v1``."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._signature import load_private_key, sign_request
from .errors import RateLimitError, SessionError


def _retry_after_ms(response: httpx.Response) -> int | None:
    """Parse a delta-seconds ``Retry-After`` header into milliseconds."""
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        return None
    if seconds < 0:
        return None
    return int(seconds * 1000)


class RestEnvelopeError(Exception):
    """``code != 0`` in a docs REST envelope."""

    def __init__(self, code: int, message: str | None, request_id: str | None) -> None:
        self.code = code
        self.message = message
        self.request_id = request_id
        super().__init__(f"code={code} message={message!r}")


def _unwrap(env: dict[str, Any]) -> dict[str, Any]:
    if env.get("code", 1) != 0:
        raise RestEnvelopeError(
            int(env.get("code", 1)),
            env.get("message"),
            env.get("request_id"),
        )
    data = env.get("data")
    if not isinstance(data, dict):
        raise RestEnvelopeError(1500, "missing data object", env.get("request_id"))
    return data


def _json_body(body: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(body), separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class RestTransport:
    """Thin ``httpx`` wrapper — asserts docs envelope shape.

    Public GETs (``/api/v1/time``, ``/api/v1/instruments``, ``/api/v1/rate-limits``,
    and the public market-data snapshots) are unsigned. Every other request is
    Ed25519-signed with the API key the transport was constructed with. The signed
    path is the path this client actually requests, query string included.
    """

    def __init__(
        self,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        *,
        timeout: float = 30.0,
        api_key_id: str | None = None,
        private_key: Ed25519PrivateKey | str | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._api_key_id = api_key_id
        if isinstance(private_key, str):
            self._private_key: Ed25519PrivateKey | None = load_private_key(private_key)
        else:
            self._private_key = private_key
        self._client = httpx.AsyncClient(
            base_url=self._base,
            transport=transport,
            timeout=timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _require_signer(self) -> tuple[str, Ed25519PrivateKey]:
        if not (self._api_key_id and self._private_key is not None):
            raise SessionError("REST request requires api_key_id and private_key")
        return self._api_key_id, self._private_key

    async def _signed(
        self,
        method: str,
        path: str,
        *,
        content: bytes = b"",
        params: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        key_id, private_key = self._require_signer()
        method_up = method.upper()
        headers: dict[str, str] = {}
        if content:
            headers["Content-Type"] = "application/json"
        request = self._client.build_request(
            method_up,
            path,
            params=dict(params) if params else None,
            content=content if content else None,
            headers=headers,
        )
        signed_path = request.url.raw_path.decode("ascii")
        timestamp_ms = int(time.time() * 1000)
        request.headers["API-Key"] = key_id
        request.headers["API-Timestamp"] = str(timestamp_ms)
        request.headers["API-Signature"] = sign_request(
            private_key, timestamp_ms, method_up, signed_path, content
        )
        response = await self._client.send(request)
        if response.status_code == 429:
            raise RateLimitError(
                "rate limited",
                retry_after_ms=_retry_after_ms(response),
            )
        response.raise_for_status()
        return response

    async def time_public(self) -> dict[str, Any]:
        r = await self._client.get("/api/v1/time")
        r.raise_for_status()
        return _unwrap(r.json())

    async def instruments_public(self) -> dict[str, Any]:
        r = await self._client.get("/api/v1/instruments")
        r.raise_for_status()
        return _unwrap(r.json())

    async def rate_limits_public(self) -> dict[str, Any]:
        r = await self._client.get("/api/v1/rate-limits")
        r.raise_for_status()
        return _unwrap(r.json())

    async def post_encrypted(self, *, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        r = await self._signed("POST", path, content=_json_body(body))
        return _unwrap(r.json())

    async def post_encrypted_order(self, *, body: Mapping[str, Any]) -> dict[str, Any]:
        return await self.post_encrypted(path="/api/v1/orders", body=body)

    async def delete_encrypted_order(
        self,
        *,
        order_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        r = await self._signed("DELETE", f"/api/v1/orders/{order_id}", content=_json_body(body))
        return _unwrap(r.json())

    async def patch_encrypted_order(
        self,
        *,
        order_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        r = await self._signed("PATCH", f"/api/v1/orders/{order_id}", content=_json_body(body))
        return _unwrap(r.json())

    async def post_encrypted_leverage(self, *, body: Mapping[str, Any]) -> dict[str, Any]:
        r = await self._signed("POST", "/api/v1/leverage", content=_json_body(body))
        return _unwrap(r.json())

    async def get_funding_rates(self) -> list[Any]:
        """``GET /api/v1/market-data/funding-rates`` — public, raw JSON array (no envelope)."""
        r = await self._client.get("/api/v1/market-data/funding-rates")
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            raise RestEnvelopeError(1500, "expected funding-rates array", None)
        return data

    async def get_open_interest(self) -> list[Any]:
        """``GET /api/v1/market-data/open-interest`` — public, raw JSON array (no envelope)."""
        r = await self._client.get("/api/v1/market-data/open-interest")
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            raise RestEnvelopeError(1500, "expected open-interest array", None)
        return data

    async def get_volume(self) -> dict[str, Any]:
        """``GET /api/v1/market-data/volume`` — public, raw JSON object (no envelope)."""
        r = await self._client.get("/api/v1/market-data/volume")
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            raise RestEnvelopeError(1500, "expected volume object", None)
        return data
