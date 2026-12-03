#!/usr/bin/env bash
# Linux check (Ubuntu 24.04 with the packages in README > Linux): proves install.sh, the desktop window, the headless
# page (what Denwright carries over its link) and verify. Run from a clone as a plain user:  scripts/linux-check.sh
# No desktop session: it runs itself under Xvfb (xvfb-run). Throwaway data folder, null keyring; the .venv it makes stays.
set -e
if [ -z "$DISPLAY" ]; then
  command -v xvfb-run >/dev/null || { echo "FAIL no display and no xvfb-run (apt install xvfb xauth)"; exit 1; }
  exec xvfb-run -a "$0" "$@"
fi
cd "$(dirname "$0")/.."
PORT=${PORT:-8765}
export LODESTAR_HOME="$(mktemp -d)" LODESTAR_NO_STARTUP_CHECK=1 PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring
for c in python3 node curl xdotool; do command -v "$c" >/dev/null || { echo "FAIL missing: $c (README > Linux)"; exit 1; }; done

serves() {  # $1 name, then the lodestar arguments: the page answers on PORT within 60 s (desktop: and its window opens)
  local name=$1 ok=0 pid; shift
  .venv/bin/python -m lodestar "$@" --port "$PORT" > "$LODESTAR_HOME/$name.log" 2>&1 &
  pid=$!
  for _ in $(seq 60); do
    kill -0 $pid 2>/dev/null || break
    [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/")" = 200 ] && { ok=1; break; }
    sleep 1
  done
  [ $ok = 1 ] && [ "$name" = desktop ] && { timeout 30 xdotool search --sync --onlyvisible --name '^Lodestar$' >/dev/null || ok=0; }
  kill $pid 2>/dev/null; wait $pid 2>/dev/null || true
  [ $ok = 1 ] || { cat "$LODESTAR_HOME/$name.log"; echo "FAIL $name: $*"; exit 1; }
  echo "PASS $name: http://127.0.0.1:$PORT/ answers 200$([ "$name" = desktop ] && echo ', Lodestar window open')"
}

echo "== install.sh"; ./install.sh
echo "== setup (Denwright's)"; .venv/bin/python -m pip install -q --disable-pip-version-check --prefer-binary -e ".[all]" pyflakes
echo "== desktop window"; serves desktop desktop --no-loop
echo "== headless page"; serves ui ui --no-open
echo "== verify"; .venv/bin/python scripts/verify.py
