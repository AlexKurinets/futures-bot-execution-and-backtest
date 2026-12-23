#!/usr/bin/env bash
# End-to-end check of the Compose stack. It runs every command sequence the README
# documents: a session of trading, TradingView alerts, a lost acknowledgement and a gateway
# restart, a trade placed by hand, the kill switch, and the research commands.
#
#   bash scripts/smoke.sh               # fresh stack, torn down afterwards
#   KEEP_STACK=1 bash scripts/smoke.sh  # leave it running
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PYTHON:-python3}
SIM=http://localhost:${SIMBROKER_PORT:-8370}
EXE=http://localhost:${EXEC_PORT:-8371}
HOOK=http://localhost:${WEBHOOK_PORT:-8372}
SECRET=${TV_WEBHOOK_SECRET:-local-dev-secret-change-me}
export SIM_AUTO_SECONDS=0          # step simulated minutes by hand, so the run is repeatable

jget() { "$PY" -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {"d": d}))' "$1"; }
fail() {
  echo "SMOKE FAIL: $*" >&2
  docker compose logs --tail 60 execution >&2 || true
  exit 1
}
check() { [ "$1" = "$2" ] || fail "$3: expected $2, got $1"; }

step() { "$PY" scripts/step.py "$1" || fail "execution service fell behind the gateway"; }

alert() {  # alert ID TARGET BAR_CLOSE [SECRET] -> prints "HTTP_CODE BODY"
  local now bt resp
  now=$(curl -fsS "$SIM/clock" | jget 'd["now"]')
  bt=$(( (now - 60) * 1000 ))
  resp=$(curl -sS -X POST "$HOOK/tradingview/alert" -H 'content-type: application/json' -w '\n%{http_code}' \
    -d "{\"secret\":\"${4:-$SECRET}\",\"alert_id\":\"$1\",\"strategy\":\"pine_trend\",\"symbol\":\"MNQ\",\"target\":$2,\"bar_time\":$bt,\"bar_close\":$3}")
  echo "${resp##*$'\n'} ${resp%$'\n'*}"
}

placed_dupes() { curl -fsS "$SIM/admin/placed" | jget 'len(d) - len({p["ref"] for p in d})'; }
sql() { docker compose exec -T db psql -U tradebot -d tradebot -tAc "$1"; }

echo "== fresh stack"
docker compose down -v --remove-orphans >/dev/null 2>&1 || true
docker compose up -d --build --wait
for u in "$SIM" "$EXE" "$HOOK"; do curl -fsS "$u/health" >/dev/null || fail "$u is not healthy"; done

echo "== two hours of the session"
step 120
n=$(curl -fsS "$SIM/admin/placed" | jget 'len(d)')
[ "$n" -gt 0 ] || fail "no orders after 120 minutes"
check "$(curl -fsS "$EXE/status" | jget 'd["connected"]')" True "connected"
docker compose exec -T execution tradebot status > /dev/null
echo "   $n orders at the gateway"

echo "== TradingView alerts"
read -r code body < <(alert smoke-1 1 true)
check "$code" 200 "bar-close alert"; [[ $body == *accepted* ]] || fail "alert not accepted: $body"
read -r code body < <(alert smoke-1 1 true)
check "$code" 200 "repeated alert"; [[ $body == *duplicate* ]] || fail "repeat not flagged: $body"
read -r code body < <(alert smoke-2 1 false)
check "$code" 422 "intrabar alert"
read -r code body < <(alert smoke-3 1 true wrong-secret)
check "$code" 401 "bad secret"
step 2
pine=$(curl -fsS "$SIM/admin/placed" | jget 'sum(p["ref"].startswith("pine_trend|") and p["ref"].endswith("|entry") for p in d)')
[ "$pine" -ge 1 ] || fail "the webhook target never reached the gateway"

echo "== lost acknowledgement, then a gateway restart"
curl -fsS -X POST "$SIM/admin/drop-next-ack" >/dev/null
read -r code body < <(alert smoke-4 -1 true)
check "$code" 200 "reversal alert"
step 1
curl -fsS -X POST "$SIM/admin/restart?down_steps=2" >/dev/null
step 4
check "$(placed_dupes)" 0 "orders sent twice"
check "$(curl -fsS "$EXE/status" | jget 'd["connected"]')" True "reconnected"
check "$(sql "select count(*) from connection where event = 'disconnected'")" 1 "disconnects logged"

echo "== a trade placed by hand"
curl -fsS -X POST "$SIM/admin/manual-trade" -H 'content-type: application/json' -d '{"symbol":"MGC","qty":1}' >/dev/null
step 2
check "$(curl -fsS "$EXE/status" | jget 'd["bots"]["gold_breakout"]["halt"]')" manual "gold bot halted"
if docker compose exec -T execution tradebot resume gold_breakout; then fail "resume allowed while MGC disagrees"; fi
curl -fsS -X POST "$SIM/admin/manual-trade" -H 'content-type: application/json' -d '{"symbol":"MGC","qty":-1}' >/dev/null
step 2
docker compose exec -T execution tradebot resume gold_breakout || fail "resume refused after flattening by hand"
[ "$(sql "select count(*) from notifications where message like 'position mismatch on MGC%'")" -ge 1 ] || fail "no mismatch alert"

echo "== halt and resume one bot"
docker compose exec -T execution tradebot halt index_trend
check "$(curl -fsS "$EXE/status" | jget 'd["bots"]["index_trend"]["halt"]')" manual "index_trend halted by hand"
step 1
docker compose exec -T execution tradebot resume index_trend || fail "resume refused"
check "$(curl -fsS "$EXE/status" | jget 'd["bots"]["index_trend"]["halt"]')" None "index_trend resumed"

echo "== kill switch"
docker compose exec -T execution tradebot kill
step 2
check "$(curl -fsS "$SIM/admin/positions" | jget 'd')" "{}" "flat after the kill switch"
check "$(curl -fsS "$EXE/status" | jget 'd["killed"]')" True "killed"
check "$(placed_dupes)" 0 "orders sent twice"

echo "== event log"
for t in orders executions reconciliations halts; do
  [ "$(sql "select count(*) from $t")" -gt 0 ] || fail "nothing in $t"
done

echo "== research commands"
docker compose exec -T execution tradebot backtest index_trend --frozen --start 2025-01-01 --end 2025-12-31 > /dev/null
out=$(docker compose exec -T execution tradebot holdout) || fail "holdout failed"
echo "$out"
grep -q "reproduced the recorded run exactly" <<<"$out" || fail "the final-period run did not reproduce"

if [ -z "${KEEP_STACK:-}" ]; then docker compose down -v >/dev/null; fi
echo "SMOKE OK"
