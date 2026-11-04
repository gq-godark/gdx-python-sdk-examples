# GoDark Python SDK

Python SDK for encrypted trading on the GoDark DEX over WebSocket.

Pre-generated protobuf modules live under `godark/_generated/`; you do **not**
need `protoc`.

Install:

```bash
pip install .
```

`connect()` loads symbol ids and decimals from the edge's `GET /api/v1/instruments`.

WebSocket base URL: set `GODARK_EDGE_URL` (or pass `base_url=` to
`GodarkClient`); the client appends `/ws/v1`.
