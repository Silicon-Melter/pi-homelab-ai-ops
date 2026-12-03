#!/usr/bin/env bash
# test_ops_shell.sh - tests edge/ops-shell with fake docker/ffprobe/date (no real docker, camera, network, ssh or sudo).
# Run: bash edge/tests/test_ops_shell.sh   -> one PASS/FAIL line per case, then "all passed" (exit 0) or "N FAILED" (exit 1)
# Everything ops-shell touches (state dir, .prom, policy, log, lock, /sys and /proc files) is redirected into a temp dir
# with the OPS_TEST_* overrides, which ops-shell only honours together with OPS_TEST_MODE=1. The real flock is used.

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPS="$HERE/ops-shell"
REAL_POLICY="$HERE/ops-policy.json"
T=$(mktemp -d)
BGPID=""
stop_holder() {
  [ -n "$BGPID" ] || return 0
  pkill -P "$BGPID" 2> /dev/null # flock runs its command as a child; that child holds the lock
  kill "$BGPID" 2> /dev/null
  wait "$BGPID" 2> /dev/null
  BGPID=""
}
trap 'stop_holder; rm -rf "$T"' EXIT

fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1 $2"; fails=$((fails + 1)); }

# ---- fakes ---------------------------------------------------------------------------------------------------------
# fake docker: logs its arguments; FAKE_DOCKER_DOWN=1 makes inspect/logs fail; FAKE_COMPOSE_RC is compose's exit code;
# "logs" prints the whole $FAKE_LOG_FILE (ignores --tail on purpose, so ops-shell's own 20-line cap is tested)
cat > "$T/docker" <<'EOF'
#!/bin/bash
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  inspect)
    [ "${FAKE_DOCKER_DOWN:-0}" = 1 ] && { echo "Error: daemon down" >&2; exit 1; }
    case "$3" in
      '{{.State.Status}}') echo "${FAKE_STATE:-running}" ;;
      '{{.State.StartedAt}}') echo "2026-11-27T01:02:03.456789012Z" ;;
    esac ;;
  logs)
    [ "${FAKE_DOCKER_DOWN:-0}" = 1 ] && { echo "Error: daemon down" >&2; exit 1; }
    cat "$FAKE_LOG_FILE" ;;
  compose) exit "${FAKE_COMPOSE_RC:-0}" ;;
  *) exit 99 ;;
esac
EOF
# fake ffprobe: logs its arguments, prints $FAKE_PROBE_OUT, exits $FAKE_PROBE_RC
cat > "$T/ffprobe" <<'EOF'
#!/bin/bash
echo "$*" >> "$FAKE_FFPROBE_LOG"
[ -n "${FAKE_PROBE_OUT:-}" ] && printf '%s\n' "$FAKE_PROBE_OUT"
exit "${FAKE_PROBE_RC:-0}"
EOF
# fake date: with FAKE_NOW (epoch) set, every call acts as that moment; else the real date
cat > "$T/date" <<'EOF'
#!/bin/bash
if [ -n "${FAKE_NOW:-}" ]; then exec /usr/bin/date -d "@$FAKE_NOW" "$@"; fi
exec /usr/bin/date "$@"
EOF
chmod +x "$T/docker" "$T/ffprobe" "$T/date"

export FAKE_DOCKER_LOG="$T/docker.calls" FAKE_FFPROBE_LOG="$T/ffprobe.calls" FAKE_LOG_FILE="$T/relay.log"
export OPS_TEST_MODE=1 OPS_TEST_DOCKER="$T/docker" OPS_TEST_FFPROBE="$T/ffprobe" OPS_TEST_DATE="$T/date"
export OPS_TEST_PROM="$T/m/retina_cam1.prom" OPS_TEST_POLICY="$T/policy.json" OPS_TEST_STATE_DIR="$T/state"
export OPS_TEST_LOG="$T/logs/ops-shell.log" OPS_TEST_LOCK="$T/lock" OPS_TEST_LOCK_WAIT=1
export OPS_TEST_TX_FILE="$T/tx" OPS_TEST_TEMP_FILE="$T/temp" OPS_TEST_MEMINFO="$T/meminfo" OPS_TEST_TX_SAMPLE_S=0.4
unset FAKE_NOW FAKE_PROBE_OUT FAKE_PROBE_RC FAKE_DOCKER_DOWN FAKE_COMPOSE_RC FAKE_STATE

# ---- helpers -------------------------------------------------------------------------------------------------------
NRUNS=0
RC=""
OUT=""

# run CMD: ops-shell with SSH_ORIGINAL_COMMAND=CMD; sets RC, OUT (stdout), ERR (stderr)
run() {
  NRUNS=$((NRUNS + 1))
  SSH_ORIGINAL_COMMAND="$1" "$OPS" > "$T/out" 2> "$T/err" < /dev/null
  RC=$?
  OUT=$(cat "$T/out")
  ERR=$(cat "$T/err")
}

# expect NAME WANT_RC WANT_OUT
expect() {
  if [ "$RC" = "$2" ] && [ "$OUT" = "$3" ] && [ -z "$ERR" ]; then
    pass "$1"
  else
    fail "$1" "(rc=$RC out=$OUT err=$ERR; wanted rc=$2 out=$3)"
  fi
}

# check NAME COND...: PASS if the command succeeds
check() {
  local name="$1"
  shift
  if "$@"; then pass "$name"; else fail "$name" "(rc=$RC out=$OUT)"; fi
}

# jcheck NAME EXPR: PASS if the python expression EXPR is true, with the last stdout parsed as JSON in d.
# (eval is fine here: EXPR is a literal written in this file, never data from ops-shell.)
jcheck() {
  if python3 -I -c 'import json, sys
d = json.loads(sys.stdin.read())
sys.exit(0 if eval(sys.argv[1]) else 1)' "$2" < "$T/out" 2> "$T/jerr"; then
    pass "$1"
  else
    fail "$1" "(expr: $2; out: $OUT; $(cat "$T/jerr"))"
  fi
}

calls() { cat "$FAKE_DOCKER_LOG" 2> /dev/null; }
no_compose() { ! grep -q '^compose ' "$FAKE_DOCKER_LOG" 2> /dev/null; }
no_ffprobe() { [ ! -s "$FAKE_FFPROBE_LOG" ]; }
no_docker() { [ ! -s "$FAKE_DOCKER_LOG" ]; }
epoch() { /usr/bin/date +%s; }

# write_prom UP LAST_SUCCESS_EPOCH: a probe file like cam_probe.sh writes
write_prom() {
  mkdir -p "$T/m"
  {
    echo '# TYPE retina_cam1_up gauge'
    echo "retina_cam1_up $1"
    echo 'retina_cam1_probe_duration_seconds 0.5'
    echo "retina_cam1_last_success_timestamp_seconds $2"
  } > "$OPS_TEST_PROM"
}

# reset: a clean "relay is broken and may be restarted" world; each case then changes what it tests
reset() {
  rm -rf "$T/state" "$T/m" "$T/policy.json"
  : > "$FAKE_DOCKER_LOG"
  : > "$FAKE_FFPROBE_LOG"
  unset FAKE_NOW FAKE_PROBE_OUT FAKE_PROBE_RC FAKE_DOCKER_DOWN FAKE_COMPOSE_RC FAKE_STATE
  write_prom 0 "$(($(epoch) - 1000))"
}

# ---- 1. command matching -------------------------------------------------------------------------------------------
reset
for c in "" "bogus" "status; id" "relay-restart now" "status " " status" "STATUS" "status&&id" 'status$(id)' \
  "relay-restart;relay-restart" $'status\nid' "status relay-restart" "status; touch $T/pwned" "\$(touch $T/pwned)" "--help"; do
  run "$c"
  expect "unknown command -> refused, exit 2: $(printf '%q' "$c")" 2 '{"refused":"unknown command"}'
done
# SSH_ORIGINAL_COMMAND not set at all (interactive login attempt)
NRUNS=$((NRUNS + 1))
env -u SSH_ORIGINAL_COMMAND "$OPS" > "$T/out" 2> "$T/err" < /dev/null
RC=$?
OUT=$(cat "$T/out")
ERR=$(cat "$T/err")
expect "unset SSH_ORIGINAL_COMMAND -> refused, exit 2" 2 '{"refused":"unknown command"}'
check "no command ran: no docker/ffprobe call, no marker file" test ! -e "$T/pwned" -a ! -s "$FAKE_DOCKER_LOG" -a ! -s "$FAKE_FFPROBE_LOG"

# ---- 2. status -----------------------------------------------------------------------------------------------------
reset
NOW=1796000000
export FAKE_NOW=$NOW
write_prom 1 $((NOW - 42))
echo 1000000 > "$T/tx"
echo 51234 > "$T/temp"
printf 'MemTotal: 8000000 kB\nMemFree: 100 kB\nMemAvailable:    2097152 kB\n' > "$T/meminfo"
{
  for i in $(seq 1 24); do echo "2026/11/27 01:00:$i INF [RTSP] line $i"; done
  echo '2026/11/27 01:01:00 ERR [RTSP] [session 4] source: rtsp://camuser:Sup3rS3cret@1.2.3.4:554/stream1 timed out'
  printf '2026/11/27 01:01:01 INF tab\there \033[31mred\033[0m bell\007 cr\r\n'
  printf 'RTSPS://Other:Pa55w0rd@host/x and rtsp://u2:p2@h2/y\n'
  printf 'X%.0s' $(seq 1 500); echo
  echo 'rtsp://u:p@1.2.3.4'
  echo 'plain rtsp://127.0.0.1:8554/cam1 stays'
} > "$FAKE_LOG_FILE"
# the tx counter grows while ops-shell samples it
(
  sleep 0.15
  echo 3000000 > "$T/tx"
) &
run status
wait
check "status: exit 0, one line of JSON" test "$RC" = 0 -a "$(wc -l < "$T/out")" = 1 -a -z "$ERR"
jcheck "status: relay/started/ok" "d['ok'] is True and d['relay'] == 'running' and d['relay_started_at'] == '2026-11-27T01:02:03.456789012Z'"
jcheck "status: cam_up 1, last-ok age 42 s (from .prom)" "d['cam_up'] == 1 and d['cam_last_ok_age_s'] == 42"
jcheck "status: uplink_tx_mbps measured over the sample" "isinstance(d['uplink_tx_mbps'], float) and d['uplink_tx_mbps'] > 1"
jcheck "status: mem_avail_mib, disk_free_pct, temp_c" "d['mem_avail_mib'] == 2048 and 0 < d['disk_free_pct'] <= 100 and d['temp_c'] == 51.2"
jcheck "status: log tail is the last 20 lines, each <= 200 chars" "len(d['relay_log_tail']) == 20 and all(len(x) <= 200 for x in d['relay_log_tail']) and d['relay_log_tail'][-1].endswith('stays')"
jcheck "status: planted rtsp://user:pass@ line redacted" "any(x.endswith('source: rtsp://***@1.2.3.4:554/stream1 timed out') for x in d['relay_log_tail']) and 'rtsp://***@1.2.3.4' in d['relay_log_tail'][-2]"
check "status: no credential left anywhere in the output" bash -c '! grep -Eq "Sup3rS3cret|camuser|Pa55w0rd|Other:|u2:p2|:p@" "$1"' _ "$T/out"
jcheck "status: RTSPS redacted, two URLs in one line, plain rtsp URL kept" "any(x.startswith('RTSPS://***@host/x and rtsp://***@h2/y') for x in d['relay_log_tail']) and d['relay_log_tail'][-1] == 'plain rtsp://127.0.0.1:8554/cam1 stays'"
jcheck "status: control chars stripped, tab -> space" "any(x.startswith('2026/11/27 01:01:01 INF tab here [31mred[0m bell cr') for x in d['relay_log_tail']) and all(c.isprintable() for x in d['relay_log_tail'] for c in x)"
check "status: asked docker exactly inspect/inspect/logs --tail 20" test "$(calls)" = "inspect -f {{.State.Status}} retina-edge-mediamtx-1
inspect -f {{.State.StartedAt}} retina-edge-mediamtx-1
logs --tail 20 retina-edge-mediamtx-1"

# status when everything is broken/missing: still one valid JSON object, nulls, exit 0
reset
rm -f "$T/tx" "$T/temp" "$T/meminfo" "$FAKE_LOG_FILE"
export FAKE_DOCKER_DOWN=1
run status
check "status (docker down, no .prom, no /sys files): exit 0, one line" test "$RC" = 0 -a "$(wc -l < "$T/out")" = 1
rm -f "$T/m/retina_cam1.prom"
run status
jcheck "status (degraded): relay unknown, nulls, empty tail, ok true" "d['relay'] == 'unknown' and d['relay_started_at'] is None and d['cam_up'] is None and d['cam_last_ok_age_s'] is None and d['uplink_tx_mbps'] is None and d['mem_avail_mib'] is None and d['temp_c'] is None and d['relay_log_tail'] == [] and d['ok'] is True"
reset
write_prom 0 0
run status
jcheck "status: last_success 0 (never) -> cam_last_ok_age_s null, cam_up 0" "d['cam_up'] == 0 and d['cam_last_ok_age_s'] is None"

# ---- 3. relay-restart refusals -------------------------------------------------------------------------------------
# frozen: a policy window around now (in +07:00)
reset
from=$(/usr/bin/date -d '1 hour ago' '+%Y-%m-%dT%H:%M:%S%:z')
to=$(/usr/bin/date -d '1 hour' '+%Y-%m-%dT%H:%M:%S%:z')
printf '{"freeze":[{"from":"%s","to":"%s"}]}\n' "$from" "$to" > "$T/policy.json"
run relay-restart
expect "relay-restart refused: frozen (policy window covers now)" 2 '{"refused":"frozen"}'
check "frozen: nothing probed, nothing recreated" test -z "$(calls)" -a ! -s "$FAKE_FFPROBE_LOG"

# the committed policy: inside / just after / well before the 2026-12-07..14 window
reset
cp "$REAL_POLICY" "$T/policy.json"
export FAKE_PROBE_OUT=h264
export FAKE_NOW=$(/usr/bin/date -d '2026-12-10T12:00:00+07:00' +%s)
run relay-restart
expect "committed ops-policy.json: 2026-12-10 -> frozen" 2 '{"refused":"frozen"}'
export FAKE_NOW=$(/usr/bin/date -d '2026-12-15T00:00:00+07:00' +%s)
run relay-restart
expect "committed ops-policy.json: 2026-12-15 00:00 +07 -> past the window (healthy refusal comes next)" 2 '{"refused":"healthy"}'
export FAKE_NOW=$(/usr/bin/date -d '2026-11-27T12:00:00+07:00' +%s)
run relay-restart
expect "committed ops-policy.json: 2026-11-27 -> not frozen (healthy refusal comes next)" 2 '{"refused":"healthy"}'

# a policy that cannot be read fails closed
reset
echo '{not json' > "$T/policy.json"
run relay-restart
expect "relay-restart refused: policy-error (corrupt policy fails closed)" 2 '{"refused":"policy-error"}'
printf '{"freeze":[{"from":"2026-12-06T00:00:00","to":"2026-12-14T00:00:00"}]}\n' > "$T/policy.json"
run relay-restart
expect "relay-restart refused: policy-error (window without UTC offset)" 2 '{"refused":"policy-error"}'

# healthy: the local ffprobe shows h264
reset
FAKE_PROBE_OUT=$'h264\npcm_alaw'
export FAKE_PROBE_OUT
run relay-restart
expect "relay-restart refused: healthy (ffprobe prints h264)" 2 '{"refused":"healthy"}'
check "healthy: ffprobe ran with the exact local rtsp arguments, no docker call" test "$(cat "$FAKE_FFPROBE_LOG")" = "-v error -rtsp_transport tcp -show_entries stream=codec_name -of csv=p=0 rtsp://127.0.0.1:8554/cam1" -a -z "$(calls)"

# recently-ok: ffprobe fails but the probe saw h264 60 s ago
reset
write_prom 0 "$(($(epoch) - 60))"
run relay-restart
expect "relay-restart refused: recently-ok (last good probe 60 s ago)" 2 '{"refused":"recently-ok"}'
check "recently-ok: no recreate" no_compose

# cooldown: recreated 100 s ago
reset
mkdir -p "$T/state"
echo "$(($(epoch) - 100))" > "$T/state/last_recreate"
run relay-restart
expect "relay-restart refused: cooldown (recreate 100 s ago)" 2 '{"refused":"cooldown"}'
check "cooldown: no recreate" no_compose

# busy: another process holds the watchdog lock; ops-shell waits OPS_TEST_LOCK_WAIT (1 s) and gives up
reset
/usr/bin/flock "$T/lock" sleep 10 &
BGPID=$!
for _ in $(seq 1 50); do /usr/bin/flock -n "$T/lock" true 2> /dev/null || break; sleep 0.1; done
run relay-restart
expect "relay-restart refused: busy (lock held by someone else)" 2 '{"refused":"busy"}'
check "busy: nothing probed, nothing recreated" test -z "$(calls)" -a ! -s "$FAKE_FFPROBE_LOG"
stop_holder
check "busy: lock is free again after the holder is gone" /usr/bin/flock -n "$T/lock" true

# ---- 4. relay-restart allowed --------------------------------------------------------------------------------------
reset
unset FAKE_NOW
before=$(epoch)
run relay-restart
expect "relay-restart allowed: {done, exit 0}" 0 '{"done":"relay-restart","exit":0}'
check "allowed: docker called with exactly the compose recreate" test "$(calls)" = "compose -f /home/earth/retina-edge/docker-compose.yml -p retina-edge up -d --force-recreate mediamtx"
stamp=$(cat "$T/state/last_recreate" 2> /dev/null)
check "allowed: state file written with the current time" test "${stamp:-0}" -ge "$before" -a "${stamp:-0}" -le "$(($(epoch) + 1))"
check "allowed: state dir is mode 700" test "$(stat -c %a "$T/state")" = 700
run relay-restart
expect "relay-restart right after a recreate -> cooldown" 2 '{"refused":"cooldown"}'
check "cooldown: still exactly one compose call in total" test "$(grep -c '^compose ' "$FAKE_DOCKER_LOG")" = 1

# edge cases of the allowed path
reset
mkdir -p "$T/state"
echo "$(($(epoch) - 700))" > "$T/state/last_recreate"
run relay-restart
expect "relay-restart allowed: last recreate 700 s ago (cooldown over)" 0 '{"done":"relay-restart","exit":0}'
check "allowed: state file refreshed" test "$(cat "$T/state/last_recreate")" -ge "$(($(epoch) - 5))"

reset
rm -rf "$T/m"
run relay-restart
expect "relay-restart refused: no .prom file at all (precondition c can't be checked: fail closed)" 2 '{"refused":"no-probe-data"}'
check "no-probe-data: no recreate" no_compose

reset
printf 'retina_cam1_up 0\nretina_cam1_last_success_timestamp_seconds garbage\n' > "$OPS_TEST_PROM"
run relay-restart
expect "relay-restart refused: malformed last-success value" 2 '{"refused":"no-probe-data"}'

reset
write_prom 0 0
run relay-restart
expect "relay-restart allowed: probe never succeeded (last success 0)" 0 '{"done":"relay-restart","exit":0}'

reset
export FAKE_PROBE_RC=1 FAKE_PROBE_OUT=$'pcm_alaw'
run relay-restart
expect "relay-restart allowed: ffprobe fails / only audio (no h264)" 0 '{"done":"relay-restart","exit":0}'

reset
export FAKE_COMPOSE_RC=3
run relay-restart
expect "relay-restart: compose fails -> {done, exit 3}, exit 1" 1 '{"done":"relay-restart","exit":3}'
check "compose failure still starts the cooldown" test -s "$T/state/last_recreate"

# ---- 5. log --------------------------------------------------------------------------------------------------------
lines=$(wc -l < "$T/logs/ops-shell.log")
check "log: exactly one line per call ($NRUNS calls)" test "$lines" = "$NRUNS"
check "log: every line is 'ts cmd=\"..\" result=\"..\" rc=N'" bash -c '! grep -Evq "^[0-9T:+-]+ cmd=\"[^\"]*\" result=\"[^\"]*\" rc=[0-9]+\$" "$1"' _ "$T/logs/ops-shell.log"
check "log: has refused/ok/done results, no secrets, no control chars" bash -c 'grep -q "result=\"refused:frozen\"" "$1" && grep -q "cmd=\"status\" result=\"ok\"" "$1" && grep -q "result=\"done:exit=0\"" "$1" && ! grep -Eq "Sup3rS3cret|camuser" "$1" && ! grep -q "[[:cntrl:]]" "$1"' _ "$T/logs/ops-shell.log"

if [ "$fails" -eq 0 ]; then
  echo "all passed"
  exit 0
fi
echo "$fails FAILED"
exit 1
