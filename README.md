# GoDark Python SDK Examples

> **Latest Releases (`v0.2.0-devnet` & `v0.2.0-testnet` — 2026-12-15):** `main` tracks upcoming `0.3.0` staging. To integrate against live GoDark environments today, clone `-b v0.2.0-devnet` (DevNet) or `-b v0.2.0-testnet` (TestNet), or download the pre-packaged `.zip` bundles from [**GitHub Releases**](https://github.com/gq-godark/gdx-python-sdk-examples/releases). See [`CHANGELOG.md`](./CHANGELOG.md) for release notes and DevNet reset policy.

Official GoDark Python SDK (`godark`) and runnable dark-pool trading examples. The SDK is bundled directly under `./sdk/` (`pyproject.toml` + `godark/`) with a built-in `.env` loader (`examples/dotenv.py`) — either download the self-contained [`godark-python-sdk-v0.2.0-testnet.zip`](https://github.com/gq-godark/gdx-python-sdk-examples/releases/tag/v0.2.0-testnet) release bundle or clone `-b v0.2.0-testnet` directly.

- **Requirements:** Python 3.10+ with `venv` and `pip` (Linux, macOS, Windows)
- **Public PyPI runtime deps resolved automatically:** `cryptography>=42.0`, `websockets>=13.0`, `protobuf>=7.35.1`, `httpx>=0.27`, `pyhpke>=0.6.5`

## Onboarding (TestNet)

1. Open the GoDark TestNet app: `https://app.godark-dex.com`
2. Sign up, fund your wallet via Circle's faucet at `https://faucet.circle.com` (select **Solana Devnet** for USDC, plus Solana Devnet SOL for network fees), and deposit USDC into your **Trading Balance** (collateral vault).
3. Go to **Settings → API Key Management → Create API Key** and save:
   - **API Key ID** (`gdk_...`)
   - **Ed25519 Private Key** (`PKCS#8 PEM`, displayed once)
4. Copy `.env.example` to `.env` and set `GODARK_API_KEY_ID` and `GODARK_PRIVATE_KEY_PATH` (or single-line `GODARK_PRIVATE_KEY`). `GODARK_EDGE_URL`, `GODARK_REST_URL`, and `GDX_HPKE_STATIC_PUBLIC_KEY` are already pre-configured for TestNet on `v0.2.0-testnet` (for DevNet `https://app.devnet.godark-dex.com`, clone `-b v0.2.0-devnet` instead).

## Install, build, and run

> **Pre-packaged Release `.zip` option:** Prefer a standalone archive without `git`? Download [`godark-python-sdk-v0.2.0-testnet.zip`](https://github.com/gq-godark/gdx-python-sdk-examples/releases/tag/v0.2.0-testnet), run `unzip godark-python-sdk-v0.2.0-testnet.zip && cd godark-python-sdk-v0.2.0-testnet`, copy `.env.example` to `.env`, and run `pip install wheels/godark-*.whl`.

### 1. One-time OS and Python 3.10+ setup

- **Linux (Ubuntu / Debian):**
  ```bash
  sudo apt-get update && sudo apt-get install -y git python3 python3-pip python3-venv
  python3 --version
  ```
- **macOS:**
  ```bash
  brew install git python@3.12
  python3 --version
  ```
- **Windows (PowerShell):**
  ```powershell
  winget install --id Git.Git -e
  winget install --id Python.Python.3.12 -e
  # Open a new PowerShell window, then verify:
  py -3 --version
  ```

### 2. Clone, create virtualenv, install `./sdk`, and run

**Linux and macOS:**

```bash
git clone -b v0.2.0-testnet https://github.com/gq-godark/gdx-python-sdk-examples.git
cd gdx-python-sdk-examples
cp .env.example .env
# Save your Ed25519 private key to ./godark-key.pem (chmod 600 godark-key.pem), then set in .env:
#   GODARK_API_KEY_ID=gdk_...
#   GODARK_PRIVATE_KEY_PATH=./godark-key.pem

# Create .venv, upgrade pip, and install ./sdk (or run: bash scripts/setup_venv.sh):
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install ./sdk
python -c "import godark; print('installed:', godark.__file__)"

# Run from the repository root so relative GODARK_PRIVATE_KEY_PATH paths resolve cleanly:
python examples/quickstart.py
python examples/full_trader_example.py
python examples/rest_client_example.py
```

**Windows (PowerShell):**

```powershell
git clone -b v0.2.0-testnet https://github.com/gq-godark/gdx-python-sdk-examples.git
cd gdx-python-sdk-examples
Copy-Item .env.example .env
# Save your Ed25519 private key to .\godark-key.pem, then set in .env:
#   GODARK_API_KEY_ID=gdk_...
#   GODARK_PRIVATE_KEY_PATH=./godark-key.pem

py -3 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install .\sdk
python -c "import godark; print('installed:', godark.__file__)"

python examples\quickstart.py
python examples\full_trader_example.py
python examples\rest_client_example.py
```

## Examples

| Script | Purpose |
| --- | --- |
| `examples/quickstart.py` | Ed25519-signed WebSocket login → `subscribe(["orders"])` → post-only `LIMIT` sell priced off the live mark → cancel |
| `examples/full_trader_example.py` | Private streams (`orders`, `positions`), post-only place / modify / cancel, mass quote, session summary |
| `examples/rest_client_example.py` | Ed25519-signed REST, encrypted account / position / open-order snapshots, public market reads |
| `examples/full_trader_rest.py` | One-shot HPKE REST snapshots and post-only place / modify / cancel |

## Bulk / Mass Quoting & Batch Orders

Both the WebSocket client and REST client natively support market-maker bulk operations (demonstrated in `full_trader_example` and `full_trader_rest`):

- **Mass Quote (`mass_quote` / `massQuote` / `MassQuote`):** Submit **1–20** two-sided `LIMIT` (`GTC` / `GTD`) legs on one symbol in a single encrypted batch; pass `cancel_order_id` (`cancelOrderId` / `CancelOrderID`) per leg on refresh ticks for atomic cancel-replace.
- **Batch Modify (`batch_modify` / `batchModify` / `BatchModify`):** Post-only bulk amend of **1–20** resting orders (quantity-only decreases preserve FIFO queue priority).
- **Batch Cancel (`batch_cancel` / `batchCancel` / `BatchCancel`) & Cancel All (`cancel_all_orders` / `cancelAllOrders` / `CancelAllOrders`):** Cancel **1–20** resting order IDs in one batch, or pull all resting orders for a symbol / account over WebSocket.

All prices and sizes on the trading API are **decimal strings** (`"0.001"`, `"67500.5"`). In the bundled examples, `GODARK_ACCOUNT` is resolved automatically via WebSocket login if omitted in `.env`. See [`SDK_REFERENCE.md`](./SDK_REFERENCE.md) for the full client reference.
