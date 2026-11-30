#!/usr/bin/env bash
# Builds the throwaway world demo.tape records: a local "partner" press page
# that links to example.org, and a one-entry ledger pointing at that page.
# Prints the working directory. Nothing here touches the network.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
pidfile="${TMPDIR:-/tmp}/backlink-ledger-demo.pid"
# A server left by an earlier run would keep port 8765 and serve its old page.
# Only that server is stopped: the recorded PID must still be an http.server.
if [ -f "$pidfile" ]; then
  old=$(cat "$pidfile" 2>/dev/null || true)
  case "$old" in
    ''|*[!0-9]*) ;;
    *) if ps -p "$old" -o args= 2>/dev/null | grep -q "http.server 8765"; then kill "$old" 2>/dev/null || true; sleep 1; fi ;;
  esac
fi
work=$(mktemp -d)
mkdir -p "$work/partner" "$work/backlinks"
cp "$repo/backlink_ledger.py" "$work/"
printf '<html><body><h1>Press</h1>\n<p>We joined <a href="https://example.org/episodes/12-partner/">the Example Show</a>.</p>\n</body></html>\n' > "$work/partner/press.html"
cat > "$work/backlinks/ledger.json" <<'JSON'
{
  "schema": 1,
  "site": "example.org",
  "entries": [
    {
      "id": "partner-press-page",
      "label": "Partner Co press page",
      "kind": "guest-company",
      "page_url": "http://127.0.0.1:8765/press.html",
      "expected_target": "https://example.org/episodes/12-partner/",
      "promised_on": "2026-01-01"
    }
  ]
}
JSON
# Fully detached, so a caller using $(...) is not left waiting on the server.
python3 -m http.server 8765 --bind 127.0.0.1 --directory "$work/partner" </dev/null >/dev/null 2>&1 &
rm -f "$pidfile"  # never write through a link someone left at this path
(umask 077; echo $! > "$pidfile")
echo "$work"
