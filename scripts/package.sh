#!/usr/bin/env bash
# MM bundle packager — wheels-only zip distribution.
#
# Mirrors the layout of the reference bundle (gdx-python-sdk-fixed.zip):
#
#   <DIST_NAME>/
#   ├── .env.example
#   ├── README.md             (from bundle/README.md — recipient-facing)
#   ├── SDK_REFERENCE.md      (from bundle/SDK_REFERENCE.md — recipient-facing)
#   ├── examples/
#   │   ├── dotenv.py
#   │   ├── full_trader_example.py
#   │   ├── full_trader_rest.py
#   │   └── quickstart.py
#   └── wheels/
#       └── godark-*.whl       (built from sdk/ via `pip wheel --no-deps`)
#
# Internal-only paths (sdk/ source tree, scripts/, repo-root README.md /
# SDK_REFERENCE.md, .git/, local .env, virtualenvs, build artifacts) are
# intentionally NOT shipped.
#
# Usage:
#   bash scripts/package.sh                              # default: godark-python-sdk.zip
#   bash scripts/package.sh my-release                   # custom dist-name stem -> my-release.zip
#   bash scripts/package.sh --check                      # run the SDK freshness guard only
#
# The vendored sdk/ must match the current SDK commit. Set GDX_PYTHON_SDK_DIR
# to the gdx-python-sdk checkout (default: ../../gdx-python-sdk from repo root).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CHECK_ONLY=0
if [[ "${1:-}" == "--check" ]]; then
  CHECK_ONLY=1
  shift
fi
DIST_NAME="${1:-godark-python-sdk}"

cd "$REPO_ROOT"

# ---- SDK freshness guard -------------------------------------------------
# Refuse to package a stale vendored SDK: sdk/UPSTREAM_REF must equal the SDK
# HEAD, the SDK sources must be committed, and sdk/godark must be identical.
SDK_DIR="${GDX_PYTHON_SDK_DIR:-$REPO_ROOT/../../gdx-python-sdk}"
if [[ ! -d "$SDK_DIR/src/godark" ]]; then
  echo "error: SDK checkout not found at $SDK_DIR (set GDX_PYTHON_SDK_DIR)" >&2
  exit 1
fi
VENDORED_REF="$(tr -d '[:space:]' < "$REPO_ROOT/sdk/UPSTREAM_REF" 2>/dev/null || true)"
SDK_HEAD="$(git -C "$SDK_DIR" rev-parse HEAD)"
if [[ "$VENDORED_REF" != "$SDK_HEAD" ]]; then
  echo "error: sdk/UPSTREAM_REF ($VENDORED_REF) is not the SDK HEAD ($SDK_HEAD)" >&2
  echo "       run: bash scripts/refresh_sdk.sh $SDK_DIR" >&2
  exit 1
fi
if [[ -n "$(git -C "$SDK_DIR" status --porcelain -- src/godark shared/symbols.json)" ]]; then
  echo "error: SDK at $SDK_DIR has uncommitted changes under src/godark or shared/" >&2
  exit 1
fi
if ! diff -r -q -x __pycache__ -x '*.pyc' -x symbols.json \
  "$REPO_ROOT/sdk/godark" "$SDK_DIR/src/godark" >/dev/null; then
  echo "error: sdk/godark differs from $SDK_DIR/src/godark at $SDK_HEAD" >&2
  echo "       run: bash scripts/refresh_sdk.sh $SDK_DIR" >&2
  exit 1
fi
echo "SDK freshness guard: PASSED (vendored $SDK_HEAD)"
if [[ "$CHECK_ONLY" -eq 1 ]]; then
  exit 0
fi

# ---- pre-flight ------------------------------------------------------------
if [[ ! -f "${REPO_ROOT}/sdk/pyproject.toml" ]]; then
  echo "error: sdk/pyproject.toml missing — cannot build wheel" >&2
  exit 1
fi
for required in bundle/README.md bundle/SDK_REFERENCE.md .env.example examples/quickstart.py examples/full_trader_example.py examples/full_trader_rest.py examples/rest_client_example.py examples/dotenv.py examples/trade_safety.py; do
  if [[ ! -f "${REPO_ROOT}/${required}" ]]; then
    echo "error: required source file missing: ${required}" >&2
    exit 1
  fi
done
# ---- build wheel ----------------------------------------------------------
echo "Building wheel from sdk/ ..."
rm -rf "${REPO_ROOT}/sdk/dist-wheels"
mkdir -p "${REPO_ROOT}/sdk/dist-wheels"
(
  cd "${REPO_ROOT}/sdk"
  python3 -m pip wheel . --no-deps -w dist-wheels/
)

# ---- stage ----------------------------------------------------------------
STAGING_DIR="$(mktemp -d)"
DEST="$STAGING_DIR/$DIST_NAME"
mkdir -p "$DEST/examples" "$DEST/wheels"

echo "Staging wheels-only distribution at $DEST ..."
cp "${REPO_ROOT}/sdk/dist-wheels"/godark-*.whl "$DEST/wheels/"
cp "${REPO_ROOT}/examples/quickstart.py" \
   "${REPO_ROOT}/examples/full_trader_example.py" \
   "${REPO_ROOT}/examples/full_trader_rest.py" \
   "${REPO_ROOT}/examples/rest_client_example.py" \
   "${REPO_ROOT}/examples/dotenv.py" \
   "${REPO_ROOT}/examples/trade_safety.py" \
   "$DEST/examples/"
cp "${REPO_ROOT}/.env.example" "$DEST/"
cp "${REPO_ROOT}/bundle/README.md" "$DEST/README.md"
cp "${REPO_ROOT}/bundle/SDK_REFERENCE.md" "$DEST/SDK_REFERENCE.md"

# ---- zip ------------------------------------------------------------------
ARCHIVE="$REPO_ROOT/${DIST_NAME}.zip"
rm -f "$ARCHIVE"
python3 - "$STAGING_DIR" "$DIST_NAME" "$ARCHIVE" <<'PY'
import pathlib
import sys
import zipfile

staging = pathlib.Path(sys.argv[1])
dist_name = sys.argv[2]
archive = pathlib.Path(sys.argv[3])
with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as out:
    for path in sorted((staging / dist_name).rglob("*")):
        if path.is_file():
            out.write(path, path.relative_to(staging))
PY
rm -rf "$STAGING_DIR"

# ---- post-flight assertions ----------------------------------------------
echo
echo "Package created: $ARCHIVE"
LISTING="$(unzip -l "$ARCHIVE")"
echo "$LISTING"

if echo "$LISTING" | grep -E "${DIST_NAME}/(sdk|scripts)/" >/dev/null; then
  echo "error: bundle contains sdk/ or scripts/ — wheels-only contract violated" >&2
  exit 1
fi
if echo "$LISTING" | grep -E "${DIST_NAME}/\\.env$" >/dev/null; then
  echo "error: bundle contains .env — ship .env.example only" >&2
  exit 1
fi
for required in \
  "${DIST_NAME}/wheels/godark-.*\\.whl" \
  "${DIST_NAME}/examples/quickstart\\.py" \
  "${DIST_NAME}/examples/full_trader_example\\.py" \
  "${DIST_NAME}/examples/full_trader_rest\\.py" \
  "${DIST_NAME}/examples/rest_client_example\\.py" \
  "${DIST_NAME}/examples/dotenv\\.py" \
  "${DIST_NAME}/examples/trade_safety\\.py" \
  "${DIST_NAME}/README\\.md" \
  "${DIST_NAME}/SDK_REFERENCE\\.md" \
  "${DIST_NAME}/\\.env\\.example"; do
  if ! echo "$LISTING" | grep -E "${required}" >/dev/null; then
    echo "error: bundle missing required entry: ${required}" >&2
    exit 1
  fi
done

echo
echo "wheels-only assertion: PASSED"

# Must NOT leak internal repo names or maintainer markers into the archive.
if unzip -p "$ARCHIVE" 2>/dev/null | strings | grep -qiE \
  'gdx-python-sdk|UPSTREAM_REF|refresh_sdk|package\.sh|vendored'; then
  echo "error: bundle contains internal repo references or maintainer markers" >&2
  unzip -p "$ARCHIVE" 2>/dev/null | strings | grep -iE \
    'gdx-python-sdk|UPSTREAM_REF|refresh_sdk|package\.sh|vendored' | head -20 >&2 || true
  exit 1
fi

echo "leak guard: PASSED"
