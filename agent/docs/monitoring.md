# Monitoring: who watches whom

One Gatus runs on A (`host/`). It watches B and the camera feed. Alerts reach the owner through claude-caller:

```
Gatus (A) --POST /alert--> alert-bridge (A, compose network only) --append--> claude-caller inbox
   inbox row "Notification"  ->  Telegram text after 2 min  ->  phone call after 15 min, unless the owner replies "ok"
   inbox row "SessionEnd"    ->  the item is cleared (no "resolved" message is sent)
```

The texting/calling process is `host/notifier/homelab_caller.py` (user unit `homelab-caller.service`), not
`claude-caller serve`. It reuses claude-caller's notifier unchanged but replaces the live Claude briefing call with a
prerecorded clip (`host/notifier/alert.ogg`, played twice), so it needs no speech model, TTS or Claude, and starts in
seconds even on a bad link. Replace `alert.ogg` with any audio file (e.g. your own voice). Incoming calls are not answered.
Verified 2026-11-26: text 2 min after the alert, call after the (test) 1 min, answered call marks the item done, "ok" cancels the call.

Gatus uses failure-threshold 2, success-threshold 1 and send-on-resolved on every alert. A fault therefore writes one
`Notification` row, and its recovery writes one `SessionEnd` row for the same session, `gatus:<group>_<name>` (for example
`gatus:edge_cam1`). The bridge is `host/alert-bridge/alert_bridge.py` (stdlib Python, no published port). It appends to
`/home/earth/claude-caller/inbox/events.jsonl` the same way claude-caller's own hook does (flock, O_APPEND, mode 600).

| Part | Runs on | Does |
|---|---|---|
| `gatus` | A `raspberrypi`, dashboard `:8080` | `edge_ssh` (B tcp 22), `edge_rtsp` (B tcp 8554), `edge_cam1` (pushed by B), `host_internet` (dashboard only, no alert) |
| `alert-bridge` | A | turns Gatus's custom alert into inbox rows |
| `alive` | A | pings the healthchecks.io check "retina-pi alive" every minute while A's Gatus answers `/health` |
| `cam_probe.sh` | B `retina-edge` (cron) | ffprobes the relay every minute; pings the healthchecks.io check "retina-edge cam1" (`/fail` on a bad probe) and pushes to A's Gatus |

The camera IP is not in any config here; it moves. B's `cam_probe.sh` ffprobes the relay every minute and reports the
result, so a camera that vanishes shows up as `edge_cam1` failing.

## Backstops: when A is dead

Gatus, alert-bridge and claude-caller all run on A, so none of them can page when A is down. Two healthchecks.io checks
cover that. They alert through healthchecks.io's own Telegram integration, not through claude-caller:

- **retina-edge cam1** is pinged by B's probe on every good probe and gets `/fail` on a bad one. It fires when B is dead,
  the probe stops, or the camera feed is bad, whether or not A is alive.
- **retina-pi alive** is pinged by A's `alive` service. It fires when A is dead, when A's Gatus is dead or hung, or when
  A's Docker is down. A running Gatus is what keeps it green.

## What alerts for what

| Fault | Alert (about) | Fires after |
|---|---|---|
| B dead (power, network) | Gatus on A: `edge/ssh`, `edge/rtsp`, `edge/cam1`; healthchecks.io "retina-edge cam1" | Gatus 2-3 min (`cam1` via heartbeat 6-9 min), then text +2 min, call +15 min |
| Relay down, B alive | Gatus: `edge/rtsp`, and `edge/cam1` if the probe pushes `success=false`; `ssh` stays green | about 2 min |
| Camera gone, relay up | Gatus: `edge/cam1` only; healthchecks.io "retina-edge cam1" via `/fail` | about 2 min (two failed pushes) |
| B stops pushing (cron or probe broken) | Gatus: `edge/cam1` (heartbeat, 3m interval, 2 misses); healthchecks.io "retina-edge cam1" | 6-9 min |
| A dead | healthchecks.io "retina-pi alive" | its grace period |
| Only A's Gatus down | healthchecks.io "retina-pi alive" | its grace period |
| alert-bridge down, rest of A fine | Nothing pages for new faults: Gatus gets a connection error on each alert and logs it, then retries on its next check. `docker compose ps` shows the unhealthy bridge | n/a |
| homelab-caller not running | Rows pile up in the inbox but nothing is texted. Rows older than 24 h are ignored | n/a |
| A and B both dead | Both healthchecks.io checks | their grace periods |
| Internet down | Red `host/internet` on A's dashboard; no page. The bridge write is local, so the row still lands in the inbox, but texting and calling need the internet | n/a |

An alert that resolves before the owner is texted (inside 2 min) is cleared silently. Once texted, the owner gets no
"resolved" message; the item just stops escalating.

A failed `TRIGGERED` send is retried on every check until the bridge accepts it. A failed `RESOLVED` send is not retried
(Gatus marks the alert resolved either way), so if the bridge was down at that moment the item stays waiting in
claude-caller until the owner replies "ok" or the row is 24 h old.

## B's push format

```
POST $GATUS_URL/api/v1/endpoints/edge_cam1/external?success=true|false&error=...
Authorization: Bearer $GATUS_PUSH_TOKEN
```
`$GATUS_URL` is A's Gatus, e.g. `http://100.64.0.1:8080` (A's Tailscale IP). `error` is optional, used when `success=false`.
Key = `<group>_<name>`: `edge` + `cam1`. The token is `GATUS_PUSH_TOKEN` in `host/gatus.env`.

## How to test (stop the thing, wait, expect a page, restore, expect it to clear)

Reply "ok" to a test text if you do not want the phone call.

- **Alert path, no hardware:** push `success=false&error=test` twice with curl (a minute apart). Expect a row
  `gatus:edge_cam1` in the inbox, a Telegram text 2 min later, then `success=true` to clear it.
- **Bridge alone:** on A, `docker compose exec alive curl -fsS -X POST -H 'Content-Type: application/json'
  -d '{"group":"test","name":"manual","status":"TRIGGERED","description":"manual test","errors":""}' http://alert-bridge:8099/alert`,
  then the same with `"status":"RESOLVED"`. Check `docker compose logs alert-bridge` for `alert TRIGGERED test_manual`.
- **Relay down:** on B, `docker compose stop mediamtx` in `~/retina-edge`; start it again to clear.
- **B stops pushing (heartbeat):** comment out the probe cron line on B for 10 minutes, then restore it.
- **A's Gatus down:** `docker compose stop gatus` in `host/` on A; "retina-pi alive" goes red after its grace period
  (the `alive` service stops pinging when Gatus does not answer). Start Gatus again to recover.
- **B dead:** power B off (or pull its network cable). Expect the Gatus alerts on A and "retina-edge cam1".
- **A dead:** power A off. Only the healthchecks.io alerts arrive.
- **Internet down:** unplug the router's uplink; `host/internet` goes red, no page. Plug back in.

## Setup notes

- Secrets: copy `host/gatus.env.example` to `host/gatus.env`, `chmod 600`. There is no Telegram token in this repo: the
  bot belongs to claude-caller, and healthchecks.io has its own Telegram integration.
- `HC_ALIVE_URL` in `host/gatus.env` is the ping URL of the healthchecks.io check "retina-pi alive"; empty means no pings.
  B's `edge/probe.env` carries the ping URL of "retina-edge cam1" as `HC_URL`. Both URLs are secrets.
- claude-caller must be running in `serve` mode on A, and `/home/earth/claude-caller/inbox` must exist and be owned by
  uid 1000 (`alert-bridge` runs as `1000:1000` and mounts that directory at `/inbox`).
- `EDGE_HOST` on A is `100.64.0.2` once B's node is shared to A's tailnet account, else B's LAN IP (DHCP).
