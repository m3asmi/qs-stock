#!/usr/bin/env bash
# Test gate for one qs-stock module on Odoo 20.0 (branch 20.0), on a fresh database.
#
# Generated from the business-repository kit (../scripts/kit_depot_metier), adapted from
# l10n_ma/scripts/run_module_tests.sh without its demo-template cache. Kept from it, each a
# failure seen in this workspace:
#
#   fresh DB per run     A reused database hides "works only on an already-migrated
#                        schema" and makes failures order-dependent.
#   unique free port     --no-http still binds a port; two concurrent runs collide and
#                        the second dies before testing anything.
#   never pipe to head   Piping an Odoo run into head sends SIGPIPE mid-install; the
#                        truncated log then looks like a clean pass.
#   tally, not grep      Pass/fail comes from Odoo's own "N failed, N error(s) of N tests"
#                        line. No tally at all is a failure: the suite never ran.
#
# Specific to the business repositories of the workspace:
#
#   --without-demo=all   The suites build their own data. Demo data breaks them: in
#                        qs-socle, account's unreconciled demo bank statement lines made
#                        Odoo refuse a lock date set by a test (seen 2026-10-05). OCA suites
#                        built on BaseCommon need demo data (../addons_path.md), but this
#                        gate runs only this repository's own suites.
#   layers on the path   Only the layers before qs-stock (core, oca-qs, appstore, qs-base, qs-accounting, qs-sales, qs-purchase): a
#                        dependency on another business repository or on a client fails
#                        here, as the layer rule requires. Each layer comes from the folder
#                        whose checkout is on 20.0: the main folder, or the
#                        <layer>-20.0 worktree beside it (../scripts/qs_series.py). A
#                        layer with no such folder stays off the path: a 19.0 checkout
#                        must never reach a 20.0 server.
#
# Usage: run_module_tests.sh <module> [i|u]     (i = install on a fresh database, default)
set -uo pipefail

MOD=${1:?usage: run_module_tests.sh <module> [i|u]}
MODE=${2:-i}

PY=${QS_ODOO_PYTHON:-/home/rachid/01_Workspace/odoo/venv/o20-3.14/bin/python}
BIN=${QS_ODOO_BIN:-/home/rachid/01_Workspace/odoo/servers/20.0/odoo-bin}
QS=${QS_WORKSPACE:-/home/rachid/01_Workspace/odoo/qs}
CORE=${QS_ODOO_CORE_ADDONS:-/home/rachid/01_Workspace/odoo/servers/20.0/addons}

layer_dir() {
  local dir
  for dir in "$QS/$1" "$QS/$1-20.0"; do
    if [ -d "$dir" ] && [ "$(git -C "$dir" rev-parse --abbrev-ref HEAD 2>/dev/null)" = "20.0" ]; then
      echo "$dir"
      return 0
    fi
  done
  return 1
}

# The repository under test goes first, so a dev-ai worktree wins over the main checkout.
REPO="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
ADDONS="$CORE,$REPO"
for layer in oca-qs appstore qs-base qs-accounting qs-sales qs-purchase; do
  if dir="$(layer_dir "$layer")"; then
    ADDONS="$ADDONS,$dir"
  else
    echo "note: no $layer checkout on 20.0, left off the addons path" >&2
  fi
done

free_port() {
  local p=$((16600 + ($$ % 300)))
  while ss -ltn "( sport = :$p )" 2>/dev/null | grep -q LISTEN; do p=$((p + 1)); done
  echo "$p"
}

filestore_root() {
  # The filestore Odoo uses without -c, as the run below: data_dir of ~/.odoorc or the default.
  "$PY" - "$BIN" 2>/dev/null <<'EOF' | tail -1
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[1])))
from odoo.tools import config
config.parse_config([])
print(os.path.join(config["data_dir"], "filestore"))
EOF
}

DB="stk_${MOD}_$$"
PORT="$(free_port)"
LOG="$(mktemp /tmp/qs-stock-test-XXXXXX.log)"
FILESTORE="$(filestore_root)"

cleanup() {
  dropdb --if-exists "$DB" >/dev/null 2>&1 || true
  # Only the run's own directory, and only under an absolute filestore path.
  if [ "${FILESTORE#/}" != "$FILESTORE" ] && [ -d "$FILESTORE/$DB" ]; then rm -rf "${FILESTORE:?}/$DB"; fi
}
trap cleanup EXIT

dropdb --if-exists "$DB" >/dev/null 2>&1
createdb "$DB" || { echo "TEST_VERDICT=fail (cannot create database $DB)"; exit 2; }

timeout 1800 "$PY" "$BIN" -d "$DB" "-$MODE" "$MOD" \
  --test-enable --test-tags "/$MOD" \
  --stop-after-init --without-demo=all \
  --addons-path="$ADDONS" --http-port="$PORT" --log-level=info >"$LOG" 2>&1
rc=$?

state=$(psql -tAqd "$DB" -c \
  "select state from ir_module_module where name='$MOD'" 2>/dev/null | tr -d '[:space:]')
tally=$(grep -oE "[0-9]+ failed, [0-9]+ error\(s\) of [0-9]+ tests" "$LOG" | tail -1)

if [ "$state" != "installed" ]; then
  echo "TEST_VERDICT=fail (module state='${state:-absent}', odoo rc=$rc)"
  grep -nE "CRITICAL|Failed to load registry|could not be processed|ParseError" "$LOG" | tail -20
  echo "--- full log: $LOG ---"
  exit 1
fi

if [ -z "$tally" ]; then
  echo "TEST_VERDICT=fail (installed but NO test tally found -- suite did not run)"
  echo "--- full log: $LOG ---"
  exit 1
fi

if ! echo "$tally" | grep -qE "^0 failed, 0 error\(s\)"; then
  echo "TEST_VERDICT=fail ($tally)"
  grep -nE "FAIL: |ERROR: " "$LOG" | tail -30
  echo "--- full log: $LOG ---"
  exit 1
fi

echo "TEST_VERDICT=pass ($tally, state=$state, odoo rc=$rc)"
# The log is kept on a pass too: it is the only record of which classes actually ran.
echo "--- classes executed ---"
grep -oE "Starting [A-Za-z0-9_.]+\.\w+ \.\.\." "$LOG" 2>/dev/null | sed 's/^Starting /  /; s/ \.\.\.$//' | sort -u
echo "--- full log retained: $LOG ---"
exit 0
