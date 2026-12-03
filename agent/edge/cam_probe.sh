#!/usr/bin/env bash
# cam_probe.sh - checks that cam1 really delivers h264 video through the local MediaMTX relay.
# Reports to healthchecks.io (dead-man's switch), a Gatus external endpoint and a node_exporter textfile.
# Config: probe.env next to this script (or $PROBE_ENV), read with grep, never sourced. See probe.env.example.
# Cron on retina-edge:  * * * * * /home/earth/homelab/edge/cam_probe.sh
# Test:                 bash edge/tests/test_cam_probe.sh
# Logs only state changes to logs/cam_probe.log. Never prints secrets. Always exits 0.

set -u
export LC_ALL=C

# a relative $PROBE_ENV means relative to where we were started, not to the script dir
ENV_FILE="${PROBE_ENV:-}"
case "$ENV_FILE" in
  '' | /*) ;;
  *) ENV_FILE="$PWD/$ENV_FILE" ;;
esac
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 0
[ -n "$ENV_FILE" ] || ENV_FILE=probe.env

FFPROBE="${FFPROBE:-ffprobe}"
CURL="${CURL:-curl}"
LOCK="${PROBE_LOCK:-/tmp/homelab-cam-probe.lock}"

# one probe at a time; a locked run is silently skipped
exec 9>"$LOCK" || exit 0
flock -n 9 || exit 0

# cfg KEY DEFAULT: last "KEY=value" line of $ENV_FILE, found by grep (never sourced); quotes/CR/blanks stripped
cfg() {
  local v=""
  if [ -r "$ENV_FILE" ]; then
    v=$(grep -E "^[[:space:]]*$1=" "$ENV_FILE" | tail -n 1)
  fi
  v="${v#*=}"
  v="${v%$'\r'}"
  v="${v#"${v%%[![:space:]]*}"}"
  v="${v%"${v##*[![:space:]]}"}"
  case "$v" in
    \"*\") v="${v#\"}"; v="${v%\"}" ;;
    \'*\') v="${v#\'}"; v="${v%\'}" ;;
  esac
  printf '%s' "${v:-$2}"
}

# log MESSAGE: append a timestamped line to logs/cam_probe.log
log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> logs/cam_probe.log
}

# urlenc STRING: percent-encode everything except unreserved characters
urlenc() {
  local s="$1" i c out=""
  for ((i = 0; i < ${#s}; i++)); do
    c="${s:i:1}"
    case "$c" in
      [a-zA-Z0-9._~-]) out+="$c" ;;
      *) out+=$(printf '%%%02X' "'$c") ;;
    esac
  done
  printf '%s' "$out"
}

PROBE_URL=$(cfg PROBE_URL rtsp://127.0.0.1:8554/cam1)
HC_URL=$(cfg HC_URL "")
GATUS_URL=$(cfg GATUS_URL "")
GATUS_KEY=$(cfg GATUS_KEY edge_cam1)
GATUS_TOKEN=$(cfg GATUS_TOKEN "")
TEXTFILE_DIR=$(cfg TEXTFILE_DIR ./metrics)
HC_URL="${HC_URL%/}"
GATUS_URL="${GATUS_URL%/}"

# probe: healthy = ffprobe exit 0 and an h264 stream in its output
t0=$(date +%s.%N)
out=$(timeout 15 "$FFPROBE" -v error -rtsp_transport tcp -show_entries stream=codec_name,width,height -of compact "$PROBE_URL" 2>/dev/null)
rc=$?
t1=$(date +%s.%N)
dur=$(awk -v a="$t0" -v b="$t1" 'BEGIN { printf "%.3f", b - a }')

if [ "$rc" -eq 0 ] && printf '%s\n' "$out" | grep -Eq 'codec_name=h264([|]|$)'; then
  up=1
  reason=""
elif [ "$rc" -eq 124 ]; then
  up=0
  reason="timeout"
elif [ "$rc" -ne 0 ]; then
  up=0
  reason="ffprobe-exit-$rc"
else
  up=0
  reason="no-h264"
fi

# textfile for node_exporter: written atomically, last success kept across failures
now=$(date +%s)
prom="$TEXTFILE_DIR/retina_cam1.prom"
last_ok=0
if [ -r "$prom" ]; then
  last_ok=$(grep -m1 '^retina_cam1_last_success_timestamp_seconds ' "$prom" | cut -d' ' -f2)
fi
case "$last_ok" in '' | *[!0-9]*) last_ok=0 ;; esac
[ "$up" -eq 1 ] && last_ok="$now"
if mkdir -p "$TEXTFILE_DIR"; then
  {
    echo '# HELP retina_cam1_up 1 if the last probe saw an h264 stream on cam1, else 0.'
    echo '# TYPE retina_cam1_up gauge'
    echo "retina_cam1_up $up"
    echo '# HELP retina_cam1_probe_duration_seconds How long the last probe took.'
    echo '# TYPE retina_cam1_probe_duration_seconds gauge'
    echo "retina_cam1_probe_duration_seconds $dur"
    echo '# HELP retina_cam1_last_success_timestamp_seconds Unix time of the last healthy probe (0 = never).'
    echo '# TYPE retina_cam1_last_success_timestamp_seconds gauge'
    echo "retina_cam1_last_success_timestamp_seconds $last_ok"
  } > "$prom.$$" && mv -f "$prom.$$" "$prom"
  rm -f "$prom.$$"
fi

# log only on a state change (or the first run)
mkdir -p logs
if [ "$up" -eq 1 ]; then state=up; else state=down; fi
prev=""
[ -r logs/.cam_probe_state ] && prev=$(head -n 1 logs/.cam_probe_state)
if [ "$state" != "$prev" ]; then
  if [ "$up" -eq 1 ]; then log "cam1 UP (${dur}s)"; else log "cam1 DOWN ($reason)"; fi
  echo "$state" > "logs/.cam_probe_state.$$" && mv -f "logs/.cam_probe_state.$$" logs/.cam_probe_state
  rm -f "logs/.cam_probe_state.$$"
fi

# healthchecks.io: ping on success, /fail on failure. curl errors are ignored and kept off stderr (URLs are secrets)
if [ -n "$HC_URL" ]; then
  if [ "$up" -eq 1 ]; then
    "$CURL" -fsS -m 10 --retry 2 -o /dev/null "$HC_URL" 2>/dev/null
  else
    "$CURL" -fsS -m 10 --retry 2 -o /dev/null "$HC_URL/fail" 2>/dev/null
  fi
fi

# Gatus external endpoint on the other Pi
if [ -n "$GATUS_URL" ] && [ -n "$GATUS_TOKEN" ]; then
  if [ "$up" -eq 1 ]; then ok=true; else ok=false; fi
  "$CURL" -fsS -m 10 -o /dev/null -X POST -H "Authorization: Bearer $GATUS_TOKEN" \
    "$GATUS_URL/api/v1/endpoints/$GATUS_KEY/external?success=$ok&error=$(urlenc "$reason")&duration=${dur}s" 2>/dev/null
fi

exit 0
