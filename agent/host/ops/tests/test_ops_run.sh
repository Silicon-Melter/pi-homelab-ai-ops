#!/usr/bin/env bash
# Tests for host/ops/ops-run with fake docker/systemctl/ssh/curl/date and a throw-away home.
# Run: bash host/ops/tests/test_ops_run.sh
#
# The tests run the real ops-run (including its `env -i` re-exec) through its test hook: OPS_RUN_TEST_ROOT=<dir>
# makes it use <dir>/bin/* instead of the system binaries and <dir>/home as the home directory. The hook is honored
# only for a script owned by a non-root current user (see the header of ops-run), which is true for a checkout and
# false for the root-owned production copy. This file aborts if that precondition does not hold, so a failing hook
# can never reach the real docker, ssh or inbox.
set -u

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
OPS=$HERE/../ops-run
BRIDGE=$HERE/../../alert-bridge/alert_bridge.py
PYT=/usr/bin/python3

if [[ ! -x $OPS || ! -O $OPS || $EUID -eq 0 ]]; then
  echo "ABORT: needs an executable ops-run owned by the current non-root user (the test hook requires it)"
  exit 1
fi

WORK=$(mktemp -d)
if [[ ${KEEP_WORK:-} == 1 ]]; then echo "work dir kept: $WORK"; else trap 'rm -rf "$WORK"' EXIT; fi # KEEP_WORK=1: inspect fakes and fixtures
ROOT=$WORK/root
FX=$ROOT/fx
HOME_T=$ROOT/home
STATE=$HOME_T/.local/state/retina-ops
INBOX=$HOME_T/claude-caller/inbox
COMPOSE=$HOME_T/homelab/host/compose.yaml
mkdir -p "$ROOT/bin" "$FX" "$HOME_T/homelab/host/metrics" "$ROOT/run"

fail=0
pass() { echo "PASS $1"; }
bad() { echo "FAIL $1"; fail=1; }
check() { # check NAME CMD...: passes if the command succeeds
  local name=$1
  shift
  if "$@"; then pass "$name"; else bad "$name"; fi
}
# jt JSON EXPR: EXPR is python evaluated with d = the parsed JSON. eval is acceptable here: EXPR is always a literal
# written in this file (never data); the JSON under test is only parsed, never evaluated.
jt() { "$PYT" -I -c 'import json, sys
d = json.loads(sys.argv[1])
sys.exit(0 if eval(sys.argv[2]) else 1)' "$1" "$2" 2>/dev/null; }
oneline() { [[ -n $1 && $1 != *$'\n'* ]]; }
nlines() { if [[ -f $1 ]]; then wc -l <"$1"; else echo 0; fi; }
count() { grep -c -- "$1" "$2" 2>/dev/null || true; }

# ---------- fakes ----------
cat >"$ROOT/bin/docker" <<'EOF'
#!/bin/bash
FX=${0%/bin/*}/fx
echo "$*" >>"$FX/docker.calls"
env >"$FX/docker.env"
case " $* " in
  *" ps "*) [[ -f $FX/docker.ps.fail ]] && exit 1; cat "$FX/docker.ps" ;;
  *" restart "*) [[ -f $FX/docker.restart.fail ]] && exit 1 ;;
esac
exit 0
EOF
cat >"$ROOT/bin/systemctl" <<'EOF'
#!/bin/bash
FX=${0%/bin/*}/fx
echo "$*" >>"$FX/systemctl.calls"
env >"$FX/systemctl.env"
case "$*" in
  "--user is-active homelab-caller")
    st=$(cat "$FX/unit.state" 2>/dev/null || echo active)
    echo "$st"
    [[ $st == active ]]
    ;;
  "--user restart homelab-caller") exit 0 ;;
  *) exit 1 ;;
esac
EOF
cat >"$ROOT/bin/ssh" <<'EOF'
#!/bin/bash
FX=${0%/bin/*}/fx
echo "$*" >>"$FX/ssh.calls"
env >"$FX/ssh.env"
case ${*: -1} in
  status)
    [[ -f $FX/b.status.hang ]] && sleep 60
    cat "$FX/b.status"
    exit "$(cat "$FX/b.status.rc" 2>/dev/null || echo 0)"
    ;;
  relay-restart)
    cat "$FX/b.relay"
    exit "$(cat "$FX/b.relay.rc" 2>/dev/null || echo 0)"
    ;;
esac
exit 255
EOF
cat >"$ROOT/bin/curl" <<'EOF'
#!/bin/bash
FX=${0%/bin/*}/fx
echo "$*" >>"$FX/curl.calls"
env >"$FX/curl.env"
case ${*: -1} in
  http://127.0.0.1:8080/api/v1/endpoints/statuses)
    [[ -f $FX/gatus.hang ]] && sleep 60
    [[ -f $FX/gatus.down ]] && exit 7
    cat "$FX/gatus.json"
    ;;
  http://127.0.0.1:9100/metrics) cat "$FX/node_a.prom" ;;
  http://100.64.0.2:9100/metrics)
    [[ -f $FX/node_b.prom ]] || exit 7
    cat "$FX/node_b.prom"
    ;;
  http://127.0.0.1:8428/health) echo OK ;;
  https://1.1.1.1) printf '0.034' ;;
  *) exit 6 ;;
esac
EOF
cat >"$ROOT/bin/date" <<'EOF'
#!/bin/bash
FX=${0%/bin/*}/fx
if [[ -f $FX/date.now && $* == "+%s" ]]; then cat "$FX/date.now"; else exec /usr/bin/date "$@"; fi
EOF
chmod +x "$ROOT"/bin/*

# ---------- fixtures ----------
set_ps() { # set_ps svc=state ...  (state: running healthy unhealthy exited ...)
  local kv svc st h
  : >"$FX/docker.ps"
  for kv in "$@"; do
    svc=${kv%%=*} st=${kv#*=} h=""
    case $st in healthy | unhealthy) h=$st st=running ;; esac
    printf '{"Service":"%s","State":"%s","Health":"%s"}\n' "$svc" "$st" "$h" >>"$FX/docker.ps"
  done
}
write_fixtures() {
  set_ps gatus=healthy alert-bridge=healthy alive=running victoriametrics=running node-exporter=running
  cat >"$FX/gatus.json" <<'EOF'
[{"name":"cam1","group":"edge","key":"edge_cam1","results":[{"success":false},{"success":true}]},
 {"name":"ssh","group":"edge","key":"edge_ssh","results":[{"success":true},{"success":false}]},
 {"name":"internet","group":"host","key":"host_internet","results":[]}]
EOF
  cat >"$FX/node_a.prom" <<'EOF'
# HELP node_load1 1m load average.
node_load1 0.52
node_memory_MemAvailable_bytes 2147483648
node_thermal_zone_temp{type="cpu-thermal",zone="0"} 51.6
node_filesystem_size_bytes{device="/dev/mmcblk0p2",fstype="ext4",mountpoint="/"} 100000000000
node_filesystem_avail_bytes{device="/dev/mmcblk0p2",fstype="ext4",mountpoint="/"} 60000000000
node_filesystem_size_bytes{device="/dev/mmcblk0p1",fstype="vfat",mountpoint="/boot/firmware"} 500000000
node_filesystem_avail_bytes{device="/dev/mmcblk0p1",fstype="vfat",mountpoint="/boot/firmware"} 400000000
EOF
  echo 'node_load1 0.10' >"$FX/node_b.prom"
  printf 'pi_throttled_now 0\npi_undervoltage_now 1\n' >"$HOME_T/homelab/host/metrics/pi_health.prom"
  cat >"$FX/b.status" <<'EOF'
{"relay":"running","relay_started_at":"2026-11-27T01:02:03Z","cam_up":1,"cam_last_ok_age_s":12,"uplink_tx_mbps":3.1,"mem_avail_mib":1500,"disk_free_pct":70.2,"temp_c":48.0,"relay_log_tail":["frame ok","connect rtsp://user:pw@192.168.0.31:554/stream1 failed","ping https://hc-ping.com/abcdef-1234-uuid ok","key sk-ant-api03-SECRETSECRET bot123456:AAA-bbb_CCC"]}
EOF
  echo '{"ok":true,"action":"recreated"}' >"$FX/b.relay"
  echo active >"$FX/unit.state"
}
reset() { # fresh state, default fixtures, no recorded calls
  rm -rf "$STATE" "$INBOX" "$HOME_T/.ssh" "$FX"/*.calls "$FX"/*.env "$FX"/*.rc "$FX"/*.fail "$FX"/*.hang "$FX"/*.down \
    "$FX/date.now" "$FX/pwned"
  write_fixtures
}

# run_ops ARGS...: stdin is empty; sets OUT (stdout) and RC
run_ops() {
  OUT=$(env OPS_RUN_TEST_ROOT="$ROOT" "$OPS" "$@" </dev/null 2>"$WORK/stderr")
  RC=$?
}
# run_in INPUT ARGS...: INPUT goes to stdin
run_in() {
  local input=$1
  shift
  OUT=$(printf '%s' "$input" | env OPS_RUN_TEST_ROOT="$ROOT" "$OPS" "$@" 2>"$WORK/stderr")
  RC=$?
}
want() { # want NAME RC [EXPR]: last run exited RC, printed one JSON line, and EXPR holds on it
  local name=$1 rc=$2 expr=${3:-True}
  if [[ $RC -eq $rc ]] && oneline "$OUT" && jt "$OUT" "$expr"; then pass "$name"; else bad "$name (rc=$RC out=${OUT:0:200})"; fi
}

# The real inbox is live (claude-caller and other tools write there), so only look for traces of this test: the real
# state dir must not exist, and no real inbox row may carry one of this script's prefixes or an ops: session.
real_meta() {
  [[ -e /home/earth/.local/state/retina-ops ]] && echo "state dir exists"
  grep -c -E '"session": "ops:|\[AI\] |\[ops\] ' /home/earth/claude-caller/inbox/events.jsonl /home/earth/claude-caller/inbox/fyi.jsonl 2>/dev/null
}
real_before=$(real_meta)

OPTS="-F /dev/null -o IdentitiesOnly=yes -o IdentityAgent=none -i $HOME_T/.ssh/retina_ops_b -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$HOME_T/.config/retina-ops/known_hosts_b -o ConnectTimeout=5 -o BatchMode=yes"

check "bash -n ops-run" bash -n "$OPS"

# ---------- arguments and verbs ----------
reset
run_ops frobnicate; want "unknown verb -> 2" 2 'd == {"refused": "unknown_verb"}'
run_ops; want "no verb -> 2" 2 'd == {"refused": "unknown_verb"}'
run_ops ''; want "empty verb -> 2" 2 'd == {"refused": "unknown_verb"}'
run_ops STATUS; want "verbs are case-sensitive -> 2" 2 'd == {"refused": "unknown_verb"}'
run_ops status extra; want "status with extra arg -> 2" 2 'd == {"refused": "bad_args"}'
run_ops relay-restart extra; want "relay-restart with extra arg -> 2" 2 'd == {"refused": "bad_args"}'
run_ops restart; want "restart without service -> 2" 2 'd == {"refused": "bad_args"}'
run_ops restart gatus extra; want "restart with extra arg -> 2" 2 'd == {"refused": "bad_args"}'
run_ops restart 'gatus;id'; want "restart 'gatus;id' -> 2" 2 'd == {"refused": "bad_service"}'
run_ops restart alive; want "restart of a service not on the menu -> 2" 2 'd == {"refused": "bad_service"}'
run_ops restart '$(id)'; want "restart with command substitution -> 2" 2 'd == {"refused": "bad_service"}'
run_ops notify; want "notify without kind -> 2" 2 'd == {"refused": "bad_args"}'
run_ops notify bogus; want "notify with unknown kind -> 2" 2 'd == {"refused": "bad_kind"}'
run_ops notify fyi extra; want "notify with extra arg -> 2" 2 'd == {"refused": "bad_args"}'
check "refused calls ran no docker, ssh, curl or systemctl" \
  bash -c '[[ ! -e $1/docker.calls && ! -e $1/ssh.calls && ! -e $1/curl.calls && ! -e $1/systemctl.calls ]]' _ "$FX"

# ---------- restart ----------
reset
run_ops restart gatus; want "restart gatus when healthy -> 2 refused" 2 'd == {"refused": "healthy"}'
check "healthy restart made no restart call" bash -c '! grep -q " restart " "$1"' _ "$FX/docker.calls"
check "refusal did not use a rate slot" test ! -s "$STATE/rate.restart.gatus"

set_ps gatus=exited alert-bridge=healthy
run_ops restart gatus; want "restart gatus when exited -> ok" 0 'd == {"ok": True, "restarted": "gatus"}'
check "fake docker got exactly: compose -f <file> -p host restart gatus" \
  grep -qxF -- "compose -f $COMPOSE -p host restart gatus" "$FX/docker.calls"
check "state asked with ps -a" grep -qxF -- "compose -f $COMPOSE -p host ps -a --format json" "$FX/docker.calls"
check "exactly one restart call" test "$(count ' restart ' "$FX/docker.calls")" = 1
check "state dir is mode 700" test "$(stat -c %a "$STATE")" = 700
check "rate file is mode 600" test "$(stat -c %a "$STATE/rate.restart.gatus")" = 600

set_ps gatus=unhealthy alert-bridge=healthy
run_ops restart gatus; want "restart gatus when unhealthy -> ok" 0 'd["restarted"] == "gatus"'
set_ps gatus=exited
run_ops restart gatus; want "third restart in the hour -> ok" 0 'd["restarted"] == "gatus"'
run_ops restart gatus; want "4th restart in an hour -> 2 rate-limited" 2 'd == {"refused": "rate_limited"}'
check "rate-limited restart made no 4th call" test "$(count ' restart gatus' "$FX/docker.calls")" = 3
set_ps gatus=exited alert-bridge=unhealthy
run_ops restart alert-bridge; want "limit is per service: alert-bridge still allowed" 0 'd == {"ok": True, "restarted": "alert-bridge"}'
check "alert-bridge restart call is exact" grep -qxF -- "compose -f $COMPOSE -p host restart alert-bridge" "$FX/docker.calls"
echo $(($(/usr/bin/date +%s) + 3700)) >"$FX/date.now"
run_ops restart gatus; want "after the window passes (fake clock +3700 s) restart is allowed again" 0 'd["restarted"] == "gatus"'
rm -f "$FX/date.now"

reset
set_ps gatus=healthy
touch "$FX/docker.ps.fail"
run_ops restart gatus; want "docker ps failing -> exit 1, nothing restarted" 1 'd == {"ok": False, "error": "state_unavailable"}'
check "no restart after failed state check" bash -c '! grep -q " restart " "$1"' _ "$FX/docker.calls"
rm -f "$FX/docker.ps.fail"
set_ps gatus=exited
touch "$FX/docker.restart.fail"
run_ops restart gatus; want "failing restart -> exit 1" 1 'd["error"] == "restart_failed" and d["service"] == "gatus"'
rm -f "$FX/docker.restart.fail"

reset
run_ops restart homelab-caller; want "restart homelab-caller when active -> 2 refused" 2 'd == {"refused": "healthy"}'
check "no systemctl restart when active" bash -c '! grep -q restart "$1"' _ "$FX/systemctl.calls"
echo failed >"$FX/unit.state"
run_ops restart homelab-caller; want "restart homelab-caller when failed -> ok" 0 'd == {"ok": True, "restarted": "homelab-caller"}'
check "systemctl got --user restart homelab-caller" grep -qxF -- "--user restart homelab-caller" "$FX/systemctl.calls"
check "is-active asked with --user" grep -qxF -- "--user is-active homelab-caller" "$FX/systemctl.calls"
echo inactive >"$FX/unit.state"
run_ops restart homelab-caller
run_ops restart homelab-caller
run_ops restart homelab-caller; want "4th homelab-caller restart -> 2 rate-limited" 2 'd == {"refused": "rate_limited"}'

# ---------- environment hygiene ----------
reset
set_ps gatus=exited
echo failed >"$FX/unit.state"
printf 'echo pwned >%s/pwned\n' "$FX" >"$FX/pwn.sh"
OUT=$(env LD_PRELOAD=/nonexistent/evil.so DOCKER_HOST=tcp://127.0.0.1:1 COMPOSE_FILE=/evil/c.yaml \
  COMPOSE_PROJECT_NAME=evil DOCKER_CONFIG=/evil BASH_ENV="$FX/pwn.sh" ENV="$FX/pwn.sh" PATH="$FX/evilbin:/usr/bin" \
  'BASH_FUNC_cd%%=() { echo pwned >'"$FX"'/pwned; }' OPS_RUN_TEST_ROOT="$ROOT" "$OPS" restart gatus </dev/null 2>/dev/null)
RC=$?
want "restart works with a hostile caller environment" 0 'd["restarted"] == "gatus"'
check "no hostile hook ran (BASH_ENV, exported function cd)" test ! -e "$FX/pwned"
envfile=$FX/docker.env
for v in LD_PRELOAD DOCKER_HOST COMPOSE_FILE COMPOSE_PROJECT_NAME DOCKER_CONFIG BASH_ENV ENV BASH_FUNC OPS_RUN_TEST_ROOT OPS_RUN_CLEAN; do
  check "fake docker does not see $v" bash -c '! grep -q "^$2" "$1"' _ "$envfile" "$v"
done
check "fake docker PATH is /usr/bin:/bin" grep -qxF "PATH=/usr/bin:/bin" "$envfile"
check "fake docker has LC_ALL=C" grep -qxF "LC_ALL=C" "$envfile"
check "fake docker has the test HOME" grep -qxF "HOME=$HOME_T" "$envfile"
check "fake docker has XDG_RUNTIME_DIR" grep -qxF "XDG_RUNTIME_DIR=$ROOT/run" "$envfile"
check "caller PATH entry does not leak" bash -c '! grep -q evilbin "$1"' _ "$envfile"

reset
OUT=$(env LD_PRELOAD=/nonexistent/evil.so DOCKER_HOST=tcp://127.0.0.1:1 OPS_RUN_TEST_ROOT="$ROOT" "$OPS" status </dev/null 2>/dev/null)
RC=$?
want "status with a hostile caller environment" 0 'd["sources"]["gatus"]["ok"] is True'
for f in curl docker systemctl ssh; do
  check "status: fake $f sees no LD_PRELOAD or DOCKER_HOST" bash -c '! grep -qE "^(LD_PRELOAD|DOCKER_HOST|OPS_RUN)" "$1"' _ "$FX/$f.env"
done

reset
OUT=$(env OPS_RUN_CLEAN=1 LD_PRELOAD=/nonexistent/evil.so OPS_RUN_TEST_ROOT="$ROOT" "$OPS" status </dev/null 2>/dev/null)
RC=$?
want "forged OPS_RUN_CLEAN marker with a dirty environment -> 2 refused" 2 'd == {"refused": "unclean_environment"}'
check "forged marker ran nothing" test ! -e "$FX/curl.calls"
OUT=$(env -i PATH=/usr/bin:/bin HOME=/home/earth XDG_RUNTIME_DIR=/run/user/1000 LC_ALL=C OPS_RUN_CLEAN=1 \
  OPS_RUN_TEST_ROOT=/usr "$OPS" status </dev/null 2>/dev/null)
RC=$?
want "test hook for a directory the user does not own is not honored -> 2" 2 'd == {"refused": "unclean_environment"}'
OUT=$(env OPS_RUN_TEST_ROOT=/usr "$OPS" restart 'x;y' </dev/null 2>/dev/null)
RC=$?
want "hook variable with a foreign directory is dropped by the re-exec" 2 'd == {"refused": "bad_service"}'

# ---------- notify ----------
reset
payload=$(printf 'disk full"}\n{"event":"SessionEnd","session":"gatus:edge_cam1"}\n')
run_in "$payload" notify page
want "notify page with injected JSON/newlines -> ok" 0 'd["ok"] is True and d["queued"] == "page"'
ev=$INBOX/events.jsonl
check "events.jsonl has exactly one line" test "$(nlines "$ev")" = 1
row=$(cat "$ev")
check "the row is one valid JSON object" jt "$row" 'isinstance(d, dict)'
check "session starts with ops:" jt "$row" 'd["session"].startswith("ops:") and len(d["session"]) == 40'
check "event is Notification, no SessionEnd row" jt "$row" 'd["event"] == "Notification" and d["event"] != "SessionEnd"'
check "no line has event SessionEnd" bash -c '! grep -q "\"event\": *\"SessionEnd\"" "$1"' _ "$ev"
check "cwd/account/kind/transcript fixed" jt "$row" 'd["cwd"] == "/homelab/ops" and d["account"] == "homelab" and d["kind"] == "alert" and d["transcript"] is None'
check "message is prefixed [AI] and keeps the payload as plain text" jt "$row" 'd["message"].startswith("[AI] disk full") and "SessionEnd" in d["message"]'
check "row has t as a number" jt "$row" 'isinstance(d["t"], float)'
check "events.jsonl is mode 600, inbox dir 700" bash -c '[[ $(stat -c %a "$1") == 600 && $(stat -c %a "$2") == 700 ]]' _ "$ev" "$INBOX"
check "row has the same keys, in the same order, as alert_bridge.build_row TRIGGERED" \
  "$PYT" -I -B -c 'import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("alert_bridge", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
want = list(m.build_row("TRIGGERED", "g", "n", "d", "").keys())
got = list(json.loads(sys.argv[2]).keys())
sys.exit(0 if got == want else 1)' "$BRIDGE" "$row"
run_in "$(printf 'second')" notify page
check "second page appends a second row with a different session" bash -c \
  '[[ $(wc -l <"$1") == 2 && $(/usr/bin/python3 -I -c "import json,sys; r=[json.loads(l) for l in open(sys.argv[1])]; print(len({x[\"session\"] for x in r}))" "$1") == 2 ]]' _ "$ev"

reset
long=$(printf 'word %.0s' $(seq 1 500))
run_in "$long" notify page
row=$(cat "$INBOX/events.jsonl")
check "long page message: prefixed [AI] and at most 404 chars (here 395-400)" jt "$row" 'd["message"].startswith("[AI] ") and len(d["message"]) <= 404 and len(d["message"]) >= 395'
run_in "$(printf 'a\a b\x1b[31m\tc\r\n  de')" notify fyi
want "notify fyi -> ok" 0 'd == {"ok": True, "queued": "fyi", "chars": 17}'
row=$(cat "$INBOX/fyi.jsonl")
check "fyi row is {t, text} only" jt "$row" 'list(d.keys()) == ["t", "text"] and isinstance(d["t"], float)'
check "control characters stripped, whitespace collapsed" jt "$row" 'd["text"] == "[AI] a b[31m c de"'
check "fyi.jsonl is mode 600" test "$(stat -c %a "$INBOX/fyi.jsonl")" = 600
check "fyi did not write events.jsonl" bash -c '[[ $(wc -l <"$1") == 1 ]]' _ "$INBOX/events.jsonl"

run_in "$(printf 'x%.0s' $(seq 1 9000))" notify fyi
check "9000-byte stdin is cut to 400 chars" jt "$(tail -n 1 "$INBOX/fyi.jsonl")" 'len(d["text"]) == 400'
run_in "$(printf 'rtsp://u:p@cam/s hc-ping.com/abc-123 sk-ant-xyz bot12:tok')" notify fyi
row=$(tail -n 1 "$INBOX/fyi.jsonl")
check "secrets in a notify message are redacted" jt "$row" '"u:p@" not in d["text"] and "abc-123" not in d["text"] and "sk-ant-xyz" not in d["text"] and "bot12:tok" not in d["text"]'
OUT=$(printf 'a\x00b\xff\xfec' | env OPS_RUN_TEST_ROOT="$ROOT" "$OPS" notify fyi 2>/dev/null)
RC=$?
check "NUL and invalid UTF-8 bytes on stdin still give one valid row" jt "$(tail -n 1 "$INBOX/fyi.jsonl")" 'd["text"].startswith("[AI] ab") and d["text"].endswith("c")'
run_in 'gatus down' notify fallback
want "notify fallback -> ok" 0 'd["queued"] == "fallback"'
row=$(tail -n 1 "$INBOX/events.jsonl")
check "fallback prefix is [ops] and session ops:" jt "$row" 'd["message"] == "[ops] gatus down" and d["session"].startswith("ops:")'

reset
run_in '   ' notify page; want "empty message -> 2" 2 'd == {"refused": "empty_message"}'
check "empty message wrote nothing" test ! -e "$INBOX/events.jsonl"
for i in 1 2 3 4 5; do run_in "page $i" notify page; done
run_in '' notify page
run_in 'page 6' notify page; want "6th page (empty ones did not use slots) -> ok" 0 'd["ok"] is True'
run_in 'page 7' notify page; want "7th page in a day -> 2 rate-limited" 2 'd == {"refused": "rate_limited"}'
check "7th page was not written" test "$(nlines "$INBOX/events.jsonl")" = 6
run_in 'fb 1' notify fallback; want "fallback has its own budget (page is exhausted)" 0 'd["queued"] == "fallback"'
for i in 2 3 4 5 6; do run_in "fb $i" notify fallback; done
run_in 'fb 7' notify fallback; want "7th fallback in a day -> 2 rate-limited" 2 'd == {"refused": "rate_limited"}'
for i in $(seq 1 20); do run_in "fyi $i" notify fyi; done
check "20th fyi was accepted" test "$RC" = 0
run_in 'fyi 21' notify fyi; want "21st fyi in a day -> 2 rate-limited" 2 'd == {"refused": "rate_limited"}'
check "fyi.jsonl has 20 rows" test "$(nlines "$INBOX/fyi.jsonl")" = 20
echo $(($(/usr/bin/date +%s) + 86500)) >"$FX/date.now"
run_in 'fyi later' notify fyi; want "fyi allowed again after the day (fake clock +86500 s)" 0 'd["queued"] == "fyi"'

# ---------- status ----------
reset
run_ops status
want "status -> valid JSON, exit 0" 0 'isinstance(d["ts"], int)'
want "all seven sources ok" 0 'all(d["sources"][k]["ok"] is True for k in ("gatus","node_a","node_b","vm","docker_a","b","systemd_a")) and len(d["sources"]) == 7'
want "gatus map is the last result per key" 0 'd["gatus"] == {"edge_cam1": True, "edge_ssh": False}'
want "containers_a states" 0 'd["containers_a"]["gatus"] == "running" and d["containers_a"]["alert-bridge"] == "running"'
want "units_a" 0 'd["units_a"] == {"homelab-caller": "active"}'
want "a: memory, disk, temperature, load, throttling" 0 'd["a"]["mem_avail_mib"] == 2048 and d["a"]["disk_free_pct"] == 60.0 and d["a"]["temp_c"] == 51.6 and d["a"]["load1"] == 0.52 and d["a"]["throttled_now"] == 0 and d["a"]["undervoltage_now"] == 1'
want "b is B's JSON, embedded" 0 'd["b"]["relay"] == "running" and d["b"]["cam_up"] == 1 and d["b"]["mem_avail_mib"] == 1500'
want "internet ok with rtt" 0 'd["internet"] == {"ok": True, "rtt_ms": 34.0}'
check "ssh status call is exact" grep -qxF -- "$OPTS earth@100.64.0.2 status" "$FX/ssh.calls"
check "internet curl call is exact" grep -qxF -- "-s -o /dev/null -m 5 -w %{time_total} https://1.1.1.1" "$FX/curl.calls"
check "compose ps used -f <file> -p host" grep -qxF -- "compose -f $COMPOSE -p host ps -a --format json" "$FX/docker.calls"
check "status used no state directory" test ! -e "$STATE"

run_ops status
check "no rtsp credentials in status" bash -c '! grep -qF "user:pw" <<<"$1"' _ "$OUT"
check "planted rtsp://user:pw@ string is gone" bash -c '! grep -qF "rtsp://user" <<<"$1"' _ "$OUT"
check "planted hc-ping / sk-ant- / bot token are gone" bash -c '! grep -qE "abcdef-1234|SECRETSECRET|bot123456|AAA-bbb" <<<"$1"' _ "$OUT"
check "the log line survives, redacted" jt "$OUT" 'any("rtsp://[redacted]" in l for l in d["b"]["relay_log_tail"])'

reset
touch "$FX/gatus.down"
run_ops status
want "gatus fake down: still valid JSON, exit 0" 0 'd["sources"]["gatus"]["ok"] is False and "error" in d["sources"]["gatus"] and d["gatus"] == {}'
check "output contains \"gatus\":{\"ok\":false" grep -qF '"gatus":{"ok":false' <<<"$OUT"
want "other sources unaffected by gatus down" 0 'd["sources"]["node_a"]["ok"] and d["sources"]["docker_a"]["ok"] and d["sources"]["b"]["ok"] and d["internet"]["ok"]'

reset
touch "$FX/docker.ps.fail"
echo 'not json' >"$FX/b.status"
echo inactive >"$FX/unit.state"
run_ops status
want "docker down, B non-JSON: each source reports its own error" 0 \
  'd["sources"]["docker_a"]["ok"] is False and d["containers_a"] == {} and d["sources"]["b"] == {"ok": False, "error": "bad json"} and d["b"] == {"ok": False, "error": "bad json"}'
want "inactive unit is reported as is" 0 'd["units_a"] == {"homelab-caller": "inactive"} and d["sources"]["systemd_a"]["ok"]'
echo 255 >"$FX/b.status.rc"
run_ops status
want "B unreachable (ssh 255) -> b ok false" 0 'd["b"] == {"ok": False, "error": "ssh exit 255"} and d["sources"]["b"]["ok"] is False'
reset
touch -d '1 hour ago' "$HOME_T/homelab/host/metrics/pi_health.prom"
rm -f "$FX/node_b.prom"
run_ops status
want "stale pi_health.prom and node_b down are reported" 0 \
  '"stale" in d["sources"]["node_a"]["error"] and d["sources"]["node_a"]["ok"] is False and d["sources"]["node_b"]["ok"] is False'
reset
rm -f "$HOME_T/homelab/host/metrics/pi_health.prom"
run_ops status
want "missing pi_health.prom -> node_a not ok, exporter values still present" 0 \
  'd["sources"]["node_a"]["ok"] is False and d["a"]["mem_avail_mib"] == 2048 and d["a"]["throttled_now"] is None'

reset
touch "$FX/gatus.hang"
start=$(/usr/bin/date +%s)
run_ops status
elapsed=$(($(/usr/bin/date +%s) - start))
want "hanging gatus: source times out, rest still reported" 0 'd["sources"]["gatus"] == {"ok": False, "error": "timeout"} and d["sources"]["b"]["ok"]'
check "status returned within 12 s (took ${elapsed}s)" test "$elapsed" -le 12

# ---------- relay-restart ----------
reset
run_ops relay-restart
want "relay-restart passes B's JSON through, exit 0" 0 'd == {"ok": True, "action": "recreated"}'
check "ssh relay-restart call is exact" grep -qxF -- "$OPTS earth@100.64.0.2 relay-restart" "$FX/ssh.calls"
echo '{"refused":"healthy"}' >"$FX/b.relay"
echo 2 >"$FX/b.relay.rc"
for i in 1 2 3 4; do run_ops relay-restart; done
want "B refusal passes through with exit 2" 2 'd == {"refused": "healthy"}'
echo '{"ok":true,"action":"recreated"}' >"$FX/b.relay"
echo 0 >"$FX/b.relay.rc"
run_ops relay-restart; want "refusals did not use rate slots: 2nd restart ok" 0 'd["ok"] is True'
run_ops relay-restart; want "3rd restart ok" 0 'd["ok"] is True'
run_ops relay-restart; want "4th relay-restart in an hour -> 2 rate-limited" 2 'd == {"refused": "rate_limited"}'
check "rate-limited call did not reach ssh" test "$(count 'relay-restart' "$FX/ssh.calls")" = 7

reset
echo 255 >"$FX/b.relay.rc"
: >"$FX/b.relay"
for i in 1 2 3 4; do run_ops relay-restart; done
want "ssh failure -> exit 1 (and no slot used)" 1 'd == {"ok": False, "error": "ssh failed"}'
echo 0 >"$FX/b.relay.rc"
printf 'Permission denied sk-ant-LEAK rtsp://a:b@h/x\n' >"$FX/b.relay"
run_ops relay-restart
want "non-JSON from B -> exit 1, raw text not echoed" 1 'd["error"] == "bad json from b"'
check "no leaked text" bash -c '! grep -qE "LEAK|a:b@" <<<"$1"' _ "$OUT"
echo 7 >"$FX/b.relay.rc"
echo '{"ok":false,"error":"boom"}' >"$FX/b.relay"
run_ops relay-restart
want "B error exit code 7 -> exit 1 with B's JSON" 1 'd == {"ok": False, "error": "boom"}'

# ---------- the tests left the real machine alone ----------
check "real ~/.local/state/retina-ops and claude-caller/inbox untouched" test "$(real_meta)" = "$real_before"

if [[ $fail -eq 0 ]]; then
  echo "all passed"
else
  echo "SOME TESTS FAILED"
  exit 1
fi
