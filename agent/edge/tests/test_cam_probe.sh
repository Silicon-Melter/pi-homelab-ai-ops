#!/usr/bin/env bash
# test_cam_probe.sh - tests edge/cam_probe.sh with a fake ffprobe and a fake curl (no network, no camera).
# Run: bash edge/tests/test_cam_probe.sh   -> 7 PASS lines and "all passed"
# Each case runs the real script from a temp copy, so logs/ and metrics/ land in the temp dir.

set -u

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/cam_probe.sh"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

fails=0
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1 $2"; fails=$((fails + 1)); }

# fake ffprobe: prints $FAKE_OUT, exits $FAKE_RC, records its arguments
cat > "$T/ffprobe" <<'EOF'
#!/bin/bash
echo "$*" >> "$FAKE_FFPROBE_LOG"
[ -n "${FAKE_OUT:-}" ] && printf '%s\n' "$FAKE_OUT"
exit "${FAKE_RC:-0}"
EOF
# fake curl: records its arguments, exits $FAKE_CURL_RC
cat > "$T/curl" <<'EOF'
#!/bin/bash
echo "$*" >> "$FAKE_CURL_LOG"
exit "${FAKE_CURL_RC:-0}"
EOF
chmod +x "$T/ffprobe" "$T/curl"

export FAKE_FFPROBE_LOG="$T/ffprobe.calls"
export FAKE_CURL_LOG="$T/curl.calls"
HEALTHY='stream|codec_name=h264|width=1280|height=720'
AUDIO='stream|codec_name=pcm_alaw'
ALLOUT="$T/probe.out" # stdout+stderr of every probe run
: > "$ALLOUT"

# a script copy with its own logs/ and metrics/; the env file has fake secrets in it
new_dir() {
  mkdir -p "$T/$1/edge"
  cp "$SRC" "$T/$1/edge/cam_probe.sh"
  chmod +x "$T/$1/edge/cam_probe.sh"
  cat > "$T/$1/probe.env" <<EOF
PROBE_URL=rtsp://user:s3cret@127.0.0.1:8554/cam1
HC_URL=https://hc.example/abc
GATUS_URL=http://g.example:8080
GATUS_TOKEN=tok
TEXTFILE_DIR=$T/$1/m
EOF
}

# run_probe DIR [env-file|none]: one probe run, curl calls of this run only in $FAKE_CURL_LOG
run_probe() {
  local envfile="$T/$1/probe.env"
  [ "${2:-}" = none ] && envfile=""
  : > "$FAKE_CURL_LOG"
  : > "$FAKE_FFPROBE_LOG"
  if [ -n "$envfile" ]; then
    PROBE_ENV="$envfile" FFPROBE="$T/ffprobe" CURL="$T/curl" PROBE_LOCK="$T/lock" \
      "$T/$1/edge/cam_probe.sh" >> "$ALLOUT" 2>&1
  else
    env -u PROBE_ENV FFPROBE="$T/ffprobe" CURL="$T/curl" PROBE_LOCK="$T/lock" \
      "$T/$1/edge/cam_probe.sh" >> "$ALLOUT" 2>&1
  fi
  RC=$?
}

prom() { cat "$T/$1/m/retina_cam1.prom" 2>/dev/null; }
metric() { prom "$1" | grep "^$2 " | cut -d' ' -f2; }
loglines() { cat "$T/$1/edge/logs/cam_probe.log" 2>/dev/null | wc -l; }

# ---- 1. healthy
new_dir main
FAKE_OUT="$HEALTHY" FAKE_RC=0 run_probe main
why=""
[ "$RC" -eq 0 ] || why="exit $RC;"
[ "$(metric main retina_cam1_up)" = 1 ] || why="$why retina_cam1_up not 1;"
grep -qE ' https://hc\.example/abc$' "$FAKE_CURL_LOG" || why="$why no plain HC ping;"
grep -q '/fail' "$FAKE_CURL_LOG" && why="$why unexpected /fail;"
grep -q 'success=true' "$FAKE_CURL_LOG" || why="$why no success=true;"
grep -q 'Authorization: Bearer tok' "$FAKE_CURL_LOG" || why="$why no bearer header;"
grep -q 'g.example:8080/api/v1/endpoints/edge_cam1/external?' "$FAKE_CURL_LOG" || why="$why wrong gatus url;"
grep -q -- '-rtsp_transport tcp' "$FAKE_FFPROBE_LOG" || why="$why ffprobe args;"
[ "$(loglines main)" -eq 1 ] && grep -q 'cam1 UP (' "$T/main/edge/logs/cam_probe.log" || why="$why log not one UP line;"
[ -z "$why" ] && pass 1 || fail 1 "$why"

# ---- 2. second healthy run, no state change
sleep 1
FAKE_OUT="$HEALTHY" FAKE_RC=0 run_probe main
why=""
[ "$RC" -eq 0 ] || why="exit $RC;"
[ "$(loglines main)" -eq 1 ] || why="$why log has $(loglines main) lines, want 1;"
[ -z "$why" ] && pass 2 || fail 2 "$why"
LAST_OK=$(metric main retina_cam1_last_success_timestamp_seconds) # value from the latest healthy run

# ---- 3. ffprobe exit 1
sleep 1 # a new timestamp would differ from LAST_OK
FAKE_OUT="" FAKE_RC=1 run_probe main
why=""
[ "$RC" -eq 0 ] || why="exit $RC;"
[ "$(metric main retina_cam1_up)" = 0 ] || why="$why retina_cam1_up not 0;"
grep -qE ' https://hc\.example/abc/fail$' "$FAKE_CURL_LOG" || why="$why no HC /fail;"
grep -q 'success=false' "$FAKE_CURL_LOG" || why="$why no success=false;"
grep -q 'error=ffprobe-exit-1' "$FAKE_CURL_LOG" || why="$why no error=ffprobe-exit-1;"
[ "$(metric main retina_cam1_last_success_timestamp_seconds)" = "$LAST_OK" ] || why="$why last_success changed (want $LAST_OK);"
[ "$LAST_OK" -gt 0 ] 2>/dev/null || why="$why last_success was not set by the healthy runs;"
grep -q 'cam1 DOWN (ffprobe-exit-1)' "$T/main/edge/logs/cam_probe.log" || why="$why no DOWN log line;"
[ "$(loglines main)" -eq 2 ] || why="$why log has $(loglines main) lines, want 2;"
[ -z "$why" ] && pass 3 || fail 3 "$why"

# ---- 4. audio-only stream (exit 0) is down with no-h264; exit 124 is a timeout
FAKE_OUT="$AUDIO" FAKE_RC=0 run_probe main
why=""
[ "$RC" -eq 0 ] || why="exit $RC;"
[ "$(metric main retina_cam1_up)" = 0 ] || why="$why retina_cam1_up not 0;"
grep -q 'error=no-h264' "$FAKE_CURL_LOG" || why="$why no error=no-h264;"
grep -qE ' https://hc\.example/abc/fail$' "$FAKE_CURL_LOG" || why="$why no HC /fail;"
FAKE_OUT="" FAKE_RC=124 run_probe main
grep -q 'error=timeout' "$FAKE_CURL_LOG" || why="$why exit 124 gave no error=timeout;"
[ "$(loglines main)" -eq 2 ] || why="$why down->down wrote a log line;"
[ -z "$why" ] && pass 4 || fail 4 "$why"

# ---- 5. curl exits 22 (and the .prom is gone): still exit 0, .prom rewritten, down->up logged
rm -f "$T/main/m/retina_cam1.prom"
FAKE_OUT="$HEALTHY" FAKE_RC=0 FAKE_CURL_RC=22 run_probe main
why=""
[ "$RC" -eq 0 ] || why="exit $RC;"
[ "$(metric main retina_cam1_up)" = 1 ] || why="$why .prom not rewritten;"
[ -s "$FAKE_CURL_LOG" ] || why="$why curl was not called;"
[ "$(loglines main)" -eq 3 ] && tail -n 1 "$T/main/edge/logs/cam_probe.log" | grep -q 'cam1 UP (' || why="$why no UP line after down;"
FAKE_OUT="" FAKE_RC=1 FAKE_CURL_RC=22 run_probe main # a failing probe with failing curl: result unchanged
[ "$RC" -eq 0 ] || why="$why exit $RC with probe+curl failing;"
[ "$(metric main retina_cam1_up)" = 0 ] || why="$why probe failure hidden by curl failure;"
[ -z "$why" ] && pass 5 || fail 5 "$why"

# ---- 6. no config file: defaults, default ./metrics, no curl calls
new_dir bare
rm -f "$T/bare/probe.env" # nothing at all: no PROBE_ENV, no probe.env next to the script
FAKE_OUT="$HEALTHY" FAKE_RC=0 run_probe bare none
why=""
[ "$RC" -eq 0 ] || why="exit $RC;"
grep -q '^retina_cam1_up 1$' "$T/bare/edge/metrics/retina_cam1.prom" 2>/dev/null || why="$why no ./metrics/retina_cam1.prom with up 1;"
[ ! -s "$FAKE_CURL_LOG" ] || why="$why curl was called;"
grep -q 'rtsp://127.0.0.1:8554/cam1' "$FAKE_FFPROBE_LOG" || why="$why default PROBE_URL not used;"
for f in "$T"/bare/edge/metrics/retina_cam1.prom.*; do [ -e "$f" ] && why="$why leftover temp file;"; done
# a PROBE_ENV that points at a missing file behaves the same
FAKE_OUT="$HEALTHY" FAKE_RC=0 PROBE_ENV="$T/nope.env" FFPROBE="$T/ffprobe" CURL="$T/curl" PROBE_LOCK="$T/lock" \
  "$T/bare/edge/cam_probe.sh" >> "$ALLOUT" 2>&1 || why="$why missing PROBE_ENV file: exit nonzero;"
[ ! -s "$FAKE_CURL_LOG" ] || why="$why curl was called with missing PROBE_ENV file;"
[ -z "$why" ] && pass 6 || fail 6 "$why"

# ---- 7. no secrets in the logs, the metrics or the probe's own output
why=""
for secret in tok hc.example g.example s3cret; do
  grep -rqF "$secret" "$T"/main/edge/logs "$T"/bare/edge/logs "$T"/main/m "$T"/bare/edge/metrics "$ALLOUT" 2>/dev/null && why="$why '$secret' leaked;"
done
[ -s "$T/main/edge/logs/cam_probe.log" ] || why="$why log empty (nothing was checked);"
[ -z "$why" ] && pass 7 || fail 7 "$why"

if [ "$fails" -eq 0 ]; then
  echo "all passed"
  exit 0
fi
echo "$fails case(s) failed"
exit 1
