# GoDark Python SDK Reference (MM Distribution)

This reference describes the API and workflow used by the market-maker-facing
distribution in this repository.

The primary integration is encrypted WebSocket trading via
`godark.GodarkClient`, which also provides private push streams. The
distribution additionally includes `godark.GodarkRestClient` for one-shot HPKE
REST trading, encrypted snapshots, order lookup, and public market-data reads.

Order placement support in this MM distribution is limited to `MARKET` and
`LIMIT`.

## Quick Start

```python
import asyncio
import os

from godark import GodarkClient, OrderType, Side, TimeInForce

async def main():
    async with GodarkClient(
        api_key_id=os.environ["GODARK_API_KEY_ID"],
        private_key=os.environ["GODARK_PRIVATE_KEY"],
                base_url=os.environ.get("GODARK_EDGE_URL", "wss://api.godark-dex.com"),
    ) as client:
        ack = await client.place_order(
            "BTC-USDC-PERP",
            Side.SELL,
            OrderType.LIMIT,
            "0.01",
            price="84000.0",  # near the current mark, a multiple of the 0.5 BTC tick
            time_in_force=TimeInForce.GTC,
        )
        await client.cancel_order(ack.order_id, "BTC-USDC-PERP")

asyncio.run(main())
```

`base_url=` may omit the `/ws/v1` suffix — the SDK appends it.

WebSocket login signs `{timestamp}GET/ws/v1` with the Ed25519 private key and
sends `{"op":"login","args":{"api_key","timestamp","signature"}}`. There is no
passphrase, API secret, or REST access token.

Prices must be a multiple of the instrument `tick_size` and quantities a
multiple of `lot_size` (`GET /api/v1/instruments`; localnet ticks are BTC 0.5,
ETH 0.05, SOL 0.01). Orders below the account's minimum notional (25–100 USDC
by fee tier) are rejected.

`/ws/v1` subscribe channels are `orders`, `positions`, `volume`,
`open_interest`, and `funding_rate`. Trades and L2 are not on this socket.

## Configuration

The MM examples expect:

- `GODARK_API_KEY_ID` (required)
- `GODARK_PRIVATE_KEY` (required): Ed25519 PKCS#8 PEM. A one-line value with
  literal `\n` escapes works. Or set `GODARK_PRIVATE_KEY_PATH` to the PEM file.
- `GODARK_EDGE_URL` (optional, defaults to `wss://api.godark-dex.com`)
- `GODARK_ACCOUNT` (required for REST: the account the API key belongs to; the edge does not return it. Optional WebSocket override when login omits `account`)

Use `.env.example` as the template for your local `.env`. The `examples/dotenv.py`
helper loads it from the repo root; OS environment variables win over `.env` values.

## GodarkClient API

**Module:** `godark` (re-exports `GodarkClient` from `godark.client`)

### Core lifecycle

| Method | Signature | Purpose |
|--------|-----------|---------|
| `connect` | `async def connect() -> None` | Authenticate and establish HPKE WebSocket session |
| `disconnect` | `async def disconnect() -> None` | Graceful disconnect; cancels pending reconnect tasks |
| `logout` | `async def logout() -> None` | Send docs `op: logout` when supported, then disconnect |
| `__aenter__` / `__aexit__` | `async with GodarkClient(...) as c:` | Async-context wrapper around `connect()` / `disconnect()` |
| `account` | `@property -> str \| None` | Authenticated base58 account (set after `connect`) |
| `account_id` | `@property -> str \| None` | Docs `op: login` account identifier when supplied by the edge |
| `login_session_id` | `@property -> str \| None` | Docs `op: login` session identifier when supplied by the edge |
| `token_expires_at` | `@property -> str \| None` | Docs `op: login` token expiry timestamp when supplied by the edge |

`GodarkClient.__init__` keyword arguments:

- `api_key_id`, `private_key` — required pair. `private_key` is an Ed25519
  PKCS#8 PEM string or a path to the PEM file. Also read from
  `GODARK_PRIVATE_KEY` / `GODARK_PRIVATE_KEY_PATH` (and `GDX_*`).
- `base_url` — host-only WebSocket origin; SDK appends `/ws/v1`. Falls back to `GODARK_EDGE_URL` / `GDX_EDGE_URL` then production.
- `account` — WebSocket fallback when login omits the account; also `GODARK_ACCOUNT` / `GDX_ACCOUNT`. REST requires this value because the edge does not echo the account.
- `hpke_static_public_key_hex` — pinned sequencer HPKE static key (64 hex); defaults to `GDX_HPKE_STATIC_PUBLIC_KEY` and aliases.
- `auto_reconnect=True` — automatically reconnect after transport drops.
- `symbol_map=None` — override the default symbol-name → numeric-id table.
- `transport=None` — `TransportConfig` for TLS, headers, timeouts, heartbeats.
- `stream_buffer_size=256` — bound for every push queue (see *Async iterators* below).

### Trading commands

Prices and sizes (`quantity`, `price`, `min_fill_size`, `quote_notional`,
`trigger_price`, TP/SL, `new_price` / `new_quantity` / `new_trigger_price`,
mass-quote legs) are **decimal strings only** (e.g. `"67500.0"`, `"0.01"`).
Passing `int`, `float`, or `bool` raises `TypeError` — there is no numeric
coercion before seal.

| Method | Signature | Purpose |
|--------|-----------|---------|
| `place_order` | `async def place_order(symbol, side, order_type, quantity=None, price=None, time_in_force="GTC", aon=False, min_fill_size=None, expiry_time=None, confirmation="book", options=None, client_order_id=None) -> OrderAck` | Place encrypted order; raises `OrderError` on rejection |
| `update_leverage` | `async def update_leverage(symbol: str, leverage: int) -> OrderAck` | Set per-symbol account leverage (place/mass_quote inherit this) |
| `cancel_order` | `async def cancel_order(order_id: str, symbol: str = "BTC-USDC-PERP") -> OrderAck` | Cancel by numeric id (passed as string) |
| `modify_order` | `async def modify_order(order_id: str, symbol="BTC-USDC-PERP", new_price=None, new_quantity=None, new_trigger_price=None) -> OrderAck` | Amend price, quantity, and/or stop trigger |
| `mass_quote` | `async def mass_quote(symbol, legs, post_only=None) -> MassQuoteAck` | Bulk cancel-replace ladder (up to 20 legs) |

`side`, `order_type`, and `time_in_force` accept either the typed enum
(`Side.SELL`) or its string name (`"SELL"`). `order_id` is a string but parses
as an integer internally — pass `str(ack.order_id)` rather than the dataclass
field bare if you re-stringify it.

A bot-generated `client_order_id` is sealed inside the encrypted place. It is
1–64 characters of `[A-Za-z0-9_-]`; a blank or invalid id raises `ValueError`
before anything is sent. The sequencer owns the mapping: a duplicate place of a
live or finished id (24 h) returns the original order.

| Method | Purpose |
|--------|---------|
| `get_order(order_id)` | Encrypted Get Order by venue id → `OrderRow` |
| `get_order_by_client_id(client_order_id)` | Encrypted Get Order by client id → `OrderRow` |
| `cancel_order_by_client_id(client_order_id)` | Get Order, then cancel on the row's own symbol. A FILLED, CANCELLED, REJECTED, or TRIGGERED row raises `OrderError` and sends no cancel |

Unknown ids and orders of another account are both `ORDER_NOT_FOUND`.

If a place times out, the socket drops, or REST returns HTTP 408 or
500/502/503/504 before a definitive ack, and a client id was set, the SDK runs
Get Order by that id:

- A live or terminal row is the placed order. A `TRIGGERED` stop parent counts
  as placed; `triggered_order_id` is the child.
- A `REJECTED` row (order id `"0"`) raises `OrderError` with the catalog name,
  for example `PRICE_DEVIATION_TOO_LARGE`. The client id may be reused.
- `ORDER_NOT_FOUND` raises `OrderError(error_code="ORDER_NOT_FOUND")`: safe to
  retry with the same client id.
- A failed query raises `UnknownOutcome`: do not place again blindly.

Without a client id, an unknown outcome raises `UnknownOutcome`. Disconnect does
not cancel resting orders.

`slippage_bps` is accepted only on `MARKET` and `STOP_MARKET`. `PEG` is not
post-only; do not set `post_only` on a pegged order.

### Streams (subscribe / unsubscribe)

| Method | Signature | Purpose |
|--------|-----------|---------|
| `subscribe` | `async def subscribe(channels=("orders", "positions")) -> None` | Subscribe to `/ws/v1` channels |
| `unsubscribe` | `async def unsubscribe(channels=("orders", "positions")) -> None` | Unsubscribe a subset |

Channel names on `/ws/v1`: `orders`, `positions`, `volume`, `open_interest`,
`funding_rate`. This socket does not carry trades or L2.

### Callbacks

Register callbacks **before** `connect()` finishes if you must capture the
opening burst of pushes:

```python
client.on_order_update(lambda u: print("ORDER", u.order_id, u.status))
client.on_position_update(lambda u: print("POS", u.side, u.size))
client.on_reconnect(lambda: print("reconnected"))
client.on_error(lambda e: print("non-fatal:", e))
```

Unlike the C++ SDK (where each `on_*` is an assignable function-object slot),
the Python SDK uses **registrar methods** — each `on_*` call appends to an
internal list, so multiple subscribers are allowed.

In addition to `on_order_update` / `on_position_update`, the SDK surfaces every
other push the sequencer can emit on the trading WebSocket:

```python
client.on_positions_snapshot(on_snapshot)
client.on_system_health(on_health)
client.on_balance_update(on_balance)
client.on_margin_alert(on_margin)
client.on_funding_rate_update(on_funding)
client.on_settlement_update(on_settle)
```

| Registrar | Payload |
|-----------|---------|
| `on_order_update(cb)` | `OrderUpdate` |
| `on_position_update(cb)` | `PositionUpdate` |
| `on_positions_snapshot(cb)` | `PositionsSnapshot` |
| `on_system_health(cb)` | `SystemHealthUpdate` |
| `on_balance_update(cb)` | `BalanceUpdate` |
| `on_margin_alert(cb)` | `MarginAlert` |
| `on_funding_rate_update(cb)` | `FundingRateUpdate` |
| `on_settlement_update(cb)` | `SettlementUpdate` |
| `on_account_summary(cb)` | `AccountSummaryUpdate` |
| `on_reconnect(cb)` | `()` (no payload) |
| `on_error(cb)` | `BaseException` (non-fatal decrypt / parse / push-routing errors) |

### Async iterators

For each push above (except `on_reconnect` / `on_error`), there's a matching
`async def` iterator. These are the Python equivalent of C++'s
`std::optional<T> try_recv_*()` queues — same bounded buffer, but yielded via
`async for` instead of polled:

```python
async for u in client.order_updates():
    print(u.order_id, u.status)
```

| Iterator | Yields |
|----------|--------|
| `order_updates()` | `OrderUpdate` |
| `position_updates()` | `PositionUpdate` |
| `positions_snapshots()` | `PositionsSnapshot` |
| `system_health_updates()` | `SystemHealthUpdate` |
| `balance_updates()` | `BalanceUpdate` |
| `margin_alerts()` | `MarginAlert` |
| `account_summary_updates()` | `AccountSummaryUpdate` |
| `funding_rate_updates()` | `FundingRateUpdate` |
| `settlement_updates()` | `SettlementUpdate` |

Each push has a single bounded `asyncio.Queue` of size `stream_buffer_size`
(default 256). On overflow the **oldest** item is dropped and a warning is
logged — this matches the C++ SDK's behaviour. Both the iterator and the
matching `on_*` callback fire for the same item.

### Push-payload reference

| Push | Field highlights | Typical use |
|------|------------------|-------------|
| `PositionsSnapshot` | `rows: tuple[PositionRow, …]` (`symbol_id, side, size, entry_price, leverage, mark_price, unrealized_pnl, notional, mark_publish_time_sec`), `source` (`INITIAL` / `PERIODIC` / `EVENT`), `server_timestamp`, `as_of_tx` | Hydrate the open-positions table on connect; refresh every ~5s |
| `AccountSummaryUpdate` | `account`, `server_timestamp`, `summary: AccountSummary \| None`, `as_of_tx` | Show account totals. `summary is None` means the totals are not known yet (not zeros) |
| `SystemHealthUpdate` | `total_nodes`, `accepting_orders`, `ready`, `degraded`, `exhausted`, `warming`, `draining`, `waiting` | Display node-cluster status; pause submissions if `accepting_orders is False` |
| `BalanceUpdate` | `balance_raw` (raw lamports-style integer), `timestamp` | Refresh wallet/equity widget after each fill or settlement |
| `MarginAlert` | `owner`, `symbol_id`, `tier`, `margin_ratio_bps`, `mark_price`, `liquidation_price`, `recovered`, `state_version`, `ts` | Show / clear the margin-tier banner per `(owner, symbol_id)` |
| `FundingRateUpdate` | `symbol_id`, `funding_rate`, `last_funding_rate`, `timestamp` | Update funding ticker / book metadata |
| `SettlementUpdate` | `batch_id`, `status` (`SettlementBatchStatus`: `SUBMITTED` / `CONFIRMED` / `FAILED`), `tx_signature`, `affected_user_uuids: tuple[str, …]` | Reconcile settled batches, surface Solana tx links |

### Concurrency rule

Only one command (`place_order`, `cancel_order`, `modify_order`) should be in
flight at a time — they share a single acknowledgement slot internally.
`await` each call before issuing the next.

## Core Types

**Module:** `godark.types` (re-exported from `godark`)

All types are frozen `@dataclass` instances. Numeric values are returned as
strings to preserve sequencer-side decimal precision.

### OrderAck

- `order_id: str`
- `success: bool`
- `sequence: str`
- `error_code: str | None`
- `error: str | None`

### OrderUpdate

Lifecycle event for one order. Fields:
`order_id`, `account`, `symbol_id` (int), `side` (`Side`), `status`
(`OrderStatus`), `update_type` (`OrderUpdateType`), `price`, `quantity`,
`filled_qty`, `remaining_qty`, `cum_fill`, `cancel_reason`
(`CancelReason | None`), `reject_reason` (`str | None`), `correlation_id`,
`timestamp`, `leverage`, `realized_pnl`, `avg_fill_price`, `trading_fee`.

`price` is the submitted limit price, kept as an exact decimal string.
`avg_fill_price` is the execution VWAP, also an exact decimal string. It is
optional and is `None` when the sequencer omits it. Leave it absent; the
submitted limit lives on `price`.

`trading_fee` is an optional exact decimal string (`None` when absent). A
positive value is a fee charged. A negative `trading_fee` is a maker rebate.

`realized_pnl` is an optional exact decimal string (`None` when absent).
`realized_pnl` and `leverage` are populated on closing/terminal fills when the
sequencer includes them.

### PositionUpdate

Position lifecycle event. Fields:
`account`, `symbol_id` (int), `side` (`Side`), `update_type`
(`PositionUpdateType`), `size`, `entry_price`, `previous_size`, `fill_price`,
`fill_qty`, `correlation_id`, `timestamp`.

`PositionUpdateType.FUNDING_APPLIED` is delivered for funding accruals — it
appears in this Python SDK in addition to the standard Open / Increase /
Decrease / Close / Snapshot transitions.

### PositionRow / PositionsSnapshot

`PositionRow`: `symbol_id`, `side`, `size`, `entry_price`, `leverage`,
`mark_price`, `unrealized_pnl`, `notional`, `mark_publish_time_sec`.

`PositionsSnapshot`: `account`, `rows: tuple[PositionRow, …]`,
`server_timestamp`, `source` (`PositionsSnapshotSource`), `correlation_id`,
`as_of_tx`.

### AccountSummary / AccountSummaryUpdate

`AccountSummary` (decimal strings): `cash_balance`, `unrealized_pnl`, `equity`,
`position_margin`, `order_margin`, `initial_margin`, `maintenance_margin`,
`available`, `withdrawable`, `pending_withdrawals`, `realized_pnl`.

`AccountSummaryUpdate`: `account`, `server_timestamp`, `summary`
(`AccountSummary | None`), `as_of_tx`. `get_account()` returns it, and
`on_account_summary` / `account_summary_updates()` stream it. Equal `as_of_tx`
on a summary and a `PositionsSnapshot` means the same state.

### OrderRow

Get Order result: `order_id`, `symbol_id`, `side`, `order_type`, `status`,
`price`, `quantity`, `filled_qty`, `remaining_qty`, `time_in_force`, `leverage`,
`timestamp`, `client_order_id`, `reject_reason_code`, `avg_fill_price`,
`trading_fee`, `realized_pnl`, `triggered_order_id`, and other optional fields.
`order_id` is `"0"` only on a `REJECTED` row.

### Other push payloads

`SystemHealthUpdate`, `BalanceUpdate`, `MarginAlert`, `FundingRateUpdate`,
`SettlementUpdate` — fields listed in the *Push-payload reference* table above.

### UnknownSequencerPush

Fallback delivered to `on_error` when an inner protobuf `oneof` arrives that
this SDK revision does not map. Carries `oneof_field` for diagnostic logging.

## Enums

**Module:** `godark.enums` (re-exported from `godark`)

All enums inherit from `str, Enum`, so values compare/serialize as their string
name (e.g. `Side.SELL == "SELL"`, `str(OrderType.LIMIT) == "OrderType.LIMIT"`,
`OrderType.LIMIT.value == "LIMIT"`).

- `Side`: `BUY`, `SELL`
- `OrderType`: `MARKET`, `LIMIT`, `PEG`, `STOP_MARKET`, `STOP_LIMIT`
- `TimeInForce`: `GTC`, `IOC`, `FOK`, `GTD`
- `OrderStatus`: `NEW`, `PARTIALLY_FILLED`, `FILLED`, `CANCELLED`, `REJECTED`, `TRIGGERED`
- `OrderUpdateType`: `OPEN`, `FILLED`, `PARTIALLY_FILLED`, `CANCELLED`, `REJECTED`, `MODIFIED`, `CANCEL_REJECTED`, `MODIFY_REJECTED`, `ACK`

An unknown wire status decodes to `None` on `OrderUpdate` (empty string on
`OrderRow`) and is neither live nor terminal.
- `PositionUpdateType`: `SNAPSHOT`, `OPEN`, `INCREASE`, `DECREASE`, `CLOSE`, `FUNDING_APPLIED`
- `CancelReason`: `USER_REQUESTED`, `IOC_REMAINDER`, `FOK_NOT_FILLED`, `EXPIRED`, `SYSTEM`, `ADL`, `LIQUIDATED_CANCELED`, `MARGIN_CANCELED`, `REDUCE_ONLY`, `STP_EXPIRE_TAKER`, `STP_CANCEL_RESTING`
- `PositionsSnapshotSource`: `UNSPECIFIED`, `INITIAL`, `PERIODIC`, `EVENT`
- `SettlementBatchStatus`: `UNSPECIFIED`, `SUBMITTED`, `CONFIRMED`, `FAILED`

`PlaceOrderOptions` (`options` on `place_order`) includes `reduce_only`, `post_only`, `stp_mode`, `peg_offset_bps`, `trigger_price`, `take_profit_price`, `stop_loss_price`, `slippage_bps`, and `quote_notional`. `trigger_price`, `take_profit_price`, `stop_loss_price`, and `quote_notional` are decimal strings; `int` / `float` / `bool` raise `TypeError`. `slippage_bps` applies only to `MARKET` and `STOP_MARKET` (integer basis points). Omit it to use the venue max walk cap. Use `quote_notional` instead of `quantity` for quote-sized orders; exactly one size intent is required. `PEG` pegs to the Pyth oracle mark and is not a post-only order.

## Errors

**Module:** `godark.errors` (re-exported from `godark`)

All SDK exceptions inherit from `godark.GodarkError` (which itself extends the
built-in `Exception`):

```text
GodarkError
├── AuthenticationError   # API key / handshake auth failed
├── SessionError          # HPKE setup handshake or rekey failed
├── OrderError            # sequencer rejected the order; carries .error_code
├── ConnectionError       # WebSocket transport / not-connected guard
├── EncryptionError       # AES-GCM encryption / decryption failed
├── TimeoutError          # command stalled waiting for ack
└── UnknownOutcome        # place result unknown; Get Order failed — do not retry blindly
```

`OrderError` carries an optional `.error_code: str | None` with the symbolic
reason (e.g. `"PRICE_DEVIATION_TOO_LARGE"`, `"MARGIN_INSUFFICIENT"`). See
`examples/full_trader_example.py` and `examples/dotenv.py`'s
`print_order_error()` for the catch-and-print pattern.

`godark.ConnectionError` and `godark.TimeoutError` intentionally shadow the
built-in names within this module — import them as `godark.ConnectionError` if
you also need the stdlib variants in the same scope.

### Error-code helpers

| Helper | Purpose |
|--------|---------|
| `make_order_error_from_code(code: int)` | Numeric ack code → richer `OrderError(message, error_code=symbolic)` |
| `make_order_error_from_json(reason=?, code=?)` | JSON acknowledgement variant |
| `find_order_error_code(int)` / `find_order_error_symbolic(str)` | Lookup against `ORDER_ERROR_CODES` table |

## Example files in this distribution

| File | Purpose |
|------|---------|
| `examples/quickstart.py` | Minimal connect, `LIMIT` placement + cancel |
| `examples/full_trader_example.py` | Reference bot flow: callbacks for every push, place / modify / cancel, mass-quote / batch-cancel, session summary |
| `examples/dotenv.py` | Stdlib-only `.env` loader and `print_order_error()` helper |

## Installing the SDK

Recipients run `bash scripts/setup_venv.sh` after copying `.env.example` →
`.env`. The script:

1. Creates a `.venv` with the first `python3 >= 3.10` it finds (override with `PYTHON=/path/to/python3.12`).
2. If the bundle includes `wheels/godark-*.whl`, installs that wheel; otherwise installs the vendored `sdk/` directory in editable-equivalent mode (`pip install ./sdk`).
3. Resolves third-party dependencies (`websockets`, `cryptography`, `protobuf`, `httpx`) from PyPI via the wheel/sdist metadata.

Force install from the vendored sources (debugging) with
`PREFER_SDK_SOURCE=1 bash scripts/setup_venv.sh`.

To use `godark` from your own project, install the wheel directly:

```bash
pip install /path/to/wheels/godark-0.2.0-py3-none-any.whl
```

```python
from godark import GodarkClient, OrderType, Side, TimeInForce
```

## SDK layout (`sdk/`)

```text
sdk/
├── pyproject.toml            # Hatch metadata (websockets, cryptography, protobuf, httpx)
├── README.md
├── shared/symbols.json
└── godark/
    ├── __init__.py           # public re-exports
    ├── client.py             # GodarkClient: pushes + HPKE encrypted trading
    ├── enums.py
    ├── types.py
    ├── errors.py
    ├── order_error_code.py   # symbolic error table + helpers
    └── _generated/…          # committed *_pb2.py protobuf stubs
```

Maintainers refresh `sdk/` from a sibling upstream checkout:

```bash
./scripts/refresh_sdk.sh /path/to/gdx-python-sdk
```

## GodarkRestClient API

Use `GodarkClient` as the primary client when you need private real-time
updates. `GodarkRestClient` supports API-key authentication and these actual
REST operations:

- Encrypted snapshots: `get_open_orders()`, `get_positions()`, `get_account()`
- Encrypted trading: `place_order()`, `cancel_order()`,
  `cancel_order_by_client_id()`, `modify_order()`, `update_leverage()`,
  `mass_quote()`, `batch_cancel()`, and `batch_modify()`
- Order reads: `get_order()`, `get_order_by_client_id()`, and
  `await_terminal_status()`
- Public reads (no `connect()` required): `get_funding_rates()`,
  `get_open_interest()`, and `get_volume()`

Construct with `rest_base_url=` (not `base_url=`) plus `api_key_id`,
`private_key`, and `account` (or `GODARK_ACCOUNT`). `connect()` makes no
network auth call. Every protected call sends `API-Key`, `API-Timestamp` (unix
ms), and `API-Signature`: base64 Ed25519 over
`{timestamp_ms}{METHOD}{path including query}{raw body}`. The edge allows 5 s
of clock skew. Public `GET /api/v1/time`, `/instruments`, and `/rate-limits`
are unsigned. A whole-request reject on `mass_quote`, `batch_cancel`, or
`batch_modify` raises `OrderError` on REST and WebSocket alike.
`place_order` is keyword-only after `side`:

```python
await client.place_order(
    "BTC-USDC-PERP",
    "BUY",
    type="LIMIT",
    quantity="0.01",
    price="73000.0",
)
```

`client_order_id` on this call is sealed inside the encrypted place. The sequencer owns the live mapping. Query by that id before retrying an unknown place.

After `connect()`, `account` and `account_str` expose the canonical base58
account. The constructor's `user_uuid=` argument and `user_uuid` property are
deprecated compatibility aliases only; new integrations should use `account=`.
`full_trader_rest.py` demonstrates encrypted snapshots and place/modify/cancel.
Read positions with `get_positions()` after `connect()`.
