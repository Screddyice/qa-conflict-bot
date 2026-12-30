#!/usr/bin/env bash
# Run from a dev virtualenv. Never install over a system browse (often xdg-open).
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d "${TMPDIR:-/tmp}/qa-browser.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
if ! command -v bun >/dev/null; then
  npm install --prefix "$work" bun@1.3.5
  export PATH="$work/node_modules/.bin:$PATH"
fi
export PLAYWRIGHT_BROWSERS_PATH="$work/browsers"
ref=7c9df1c568a9ea745508f679a329332b2c338063
git init -q "$work/gstack"
git -C "$work/gstack" fetch -q --depth=1 https://github.com/garrytan/gstack.git "$ref"
git -C "$work/gstack" checkout -q --detach "$ref"
test "$(git -C "$work/gstack" rev-parse HEAD)" = "$ref"
(cd "$work/gstack" && bun install)
if [[ -z "${GSTACK_CHROMIUM_PATH:-}" ]]; then
  GSTACK_CHROMIUM_PATH=$(command -v chromium || command -v google-chrome || true)
fi
if [[ -n "$GSTACK_CHROMIUM_PATH" ]]; then
  test -x "$GSTACK_CHROMIUM_PATH"
  "$GSTACK_CHROMIUM_PATH" --version
  # Pinned gstack consults GSTACK_CHROMIUM_PATH only in headed mode.
  # Point its private headless slot at the selected browser for this run.
  shell=$(cd "$work/gstack" && node -p \
    'require("./node_modules/playwright-core/lib/server/registry/index.js").registry.findExecutable("chromium-headless-shell").executablePath()')
  [[ "$shell" == "$PLAYWRIGHT_BROWSERS_PATH/"* ]]
  mkdir -p "$(dirname "$shell")"
  export QA_TEST_CHROMIUM="$GSTACK_CHROMIUM_PATH"
  printf '%s\n' '#!/bin/sh' 'exec "$QA_TEST_CHROMIUM" "$@"' > "$shell"
  chmod 700 "$shell"
  unset GSTACK_CHROMIUM_PATH
else
  (cd "$work/gstack" && bun playwright install chromium)
fi
export BROWSE_SERVER_SCRIPT="$work/gstack/browse/src/server.ts"
export BROWSE_STATE_FILE="$work/state.json"
export QA_BROWSE_BIN="$work/browse"
cat > "$QA_BROWSE_BIN" <<'EOF'
#!/usr/bin/env bash
exec bun "$(dirname "$0")/gstack/browse/src/cli.ts" "$@"
EOF
chmod 700 "$QA_BROWSE_BIN"
trap '"$QA_BROWSE_BIN" stop >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
python -m pytest -q "$@"
