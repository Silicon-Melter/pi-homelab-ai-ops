#!/usr/bin/env bash
# Boot/outage fallback for the relay. Run from cron at @reboot and every 2 minutes.
#  1. If the mediamtx container isn't running, `docker compose up -d` (never touches a running one).
#  2. If the camera doesn't answer on CAM_URL's host:554, find it by CAM_MAC (the router may hand out a new DHCP
#     address, or a whole new subnet, after a power cut), rewrite only the IP in .env and recreate mediamtx.
#     Lookup order: the neighbour table, then a ping sweep of the LAN interfaces' /24s (eth*/wlan*/en*/wl* only,
#     never docker0/br-*/tailscale0), at most once per 10 minutes while the camera is missing.
# Never prints CAM_URL (it holds the password). Log: logs/cam_watchdog.log.
# Test without side effects: DRY_RUN=1 ENV_FILE=<copy of .env with another IP> scripts/cam_watchdog.sh
set -u
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs
LOG=logs/cam_watchdog.log
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

exec 9>/tmp/retina-cam-watchdog.lock
flock -n 9 || exit 0

# Docker may still be starting right after boot.
for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 2; done

state=$(docker compose ps -a --format '{{.State}}' mediamtx 2>/dev/null)
if [ "$state" != "running" ]; then
  log "mediamtx state='${state:-missing}', starting it"
  docker compose up -d mediamtx >> "$LOG" 2>&1
fi

ENV=${ENV_FILE:-.env}
CAM_URL=$(grep -m1 '^CAM_URL=' "$ENV" | cut -d= -f2-)
CAM_MAC=$(grep -m1 '^CAM_MAC=' "$ENV" | cut -d= -f2- | tr 'A-F' 'a-f')
host=$(printf '%s' "$CAM_URL" | sed -E 's#^[a-z]+://([^@/]*@)?([^:/]+).*#\2#')
port=$(printf '%s' "$CAM_URL" | sed -nE 's#^[a-z]+://([^@/]*@)?[^:/]+:([0-9]+).*#\2#p')
port=${port:-554}

up() { timeout 3 bash -c "</dev/tcp/$1/$port" 2>/dev/null; }
up "$host" && exit 0

if [ -z "$CAM_MAC" ]; then
  log "camera $host:$port not answering and CAM_MAC unset; nothing to do"
  exit 0
fi

lookup() { ip -4 neigh | awk -v m="$CAM_MAC" 'tolower($5)==m && $NF !~ /FAILED|INCOMPLETE/ {print $1; exit}'; }

new=$(lookup)
if [ -z "$new" ]; then
  STAMP=logs/.last_sweep
  last=$(cat "$STAMP" 2>/dev/null || echo 0)
  [ $(( $(date +%s) - last )) -lt 600 ] && exit 0
  date +%s > "$STAMP"
  nets=$(ip -4 -o addr show | awk '$2 ~ /^(eth|wlan|en|wl)/ {split($4, a, "/"); if (a[2] >= 24) print $4}')
  for cidr in $nets; do
    base=${cidr%/*}; base=${base%.*}
    for i in $(seq 1 254); do ping -c1 -W1 "$base.$i" >/dev/null 2>&1 & done
  done
  wait
  new=$(lookup)
fi

if [ -z "$new" ]; then
  log "camera $host:$port down, MAC $CAM_MAC not found on ${nets:-the neighbour table} (camera off or still booting?)"
  exit 0
fi
if [ "$new" = "$host" ]; then
  log "camera found at $host but port $port closed (still booting?)"
  exit 0
fi
if ! up "$new"; then
  log "camera MAC at $new but port $port closed (still booting?)"
  exit 0
fi

if [ -n "${DRY_RUN:-}" ]; then
  log "DRY_RUN: camera moved $host -> $new, would update .env and recreate mediamtx"
  exit 0
fi
sed -i "s#@$host:#@$new:#" "$ENV"
log "camera moved $host -> $new, $ENV updated, recreating mediamtx"
docker compose up -d --force-recreate mediamtx >> "$LOG" 2>&1
