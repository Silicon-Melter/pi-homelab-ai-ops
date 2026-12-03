# Ops agent (P3) — design v1: the model decides, deterministic code acts

Claude diagnoses and **chooses** from a fixed menu; root-owned code checks a deterministic precondition and only then
acts. The model has **no tools** (`--tools ""`, only StructuredOutput — verified by canary 2026-11-27: init tools
`['StructuredOutput']`, `mcp_servers: []`, $0.012/run). This replaces the v0 "agent with a Bash allowlist" design after
an independent red-team (findings + dispositions at the end). Deterministic layers (restart policies, cam_watchdog,
Gatus → homelab-caller) keep working without it.

## Components
| piece | owner / runs as | job |
|---|---|---|
| `ops-tick` (python3 -I, stdlib) | root-owned, runs as `retina-ops` (systemd timer, 2 min) | collect → detect → ask Claude → gate → act → notify → record |
| `ops-run` (bash) | root-owned, run as `earth` via one sudo rule | fixed verbs, no free-form args; `cd /`, `env -i`, absolute paths, compose `-f/-p` |
| `ops-shell` (bash, on B) | earth on B, forced command of a dedicated key | exact-match verbs; enforces relay preconditions itself |
| homelab-caller FYI queue | earth (existing service) | `fyi.jsonl` → immediate Telegram text, never a call |

`retina-ops`: system user, no docker group, home `/var/lib/retina-ops` (state, runs.jsonl, incidents), cannot read
`/home/earth`. Sudo: `retina-ops ALL=(earth) NOPASSWD: /usr/local/lib/retina-ops/ops-run` (absolute path, env_reset).
Claude binary: root-owned pinned copy `/usr/local/lib/retina-ops/claude` (earth's install is under a 700 home).

## `ops-run` verbs (stdout JSON; exit 0 ok, 2 refused, 1 error)
- `status` → JSON (below), from primary sources, each with `ok`/`error`; never secrets.
- `restart gatus|alert-bridge|homelab-caller` → only if that service is down/unhealthy now; 3/h per service.
- `relay-restart` → forwards to B's `ops-shell relay-restart` (which re-checks preconditions); 3/h.
- `notify fyi|page` → message on **stdin** (≤ 400 chars, control chars stripped, prefixed `[AI]`), written with
  `json.dumps`: fyi → `~/claude-caller/inbox/fyi.jsonl`; page → inbox Notification row, session `ops:<uuid>`. Caps: fyi 20/day, page 6/day (AI) + separate 6/day budget for deterministic fallback pages.
State (rate counters, locks) in earth-owned `~/.local/state/retina-ops/` (0700), check+increment under one flock.

## `ops-shell` on B (key: `restrict,from="<A LAN+tailnet IPs>",command="…/ops-shell"`)
`status` (relay container state + StartedAt, last probe result + age, redacted last 20 relay log lines, uplink tx
rate) and `relay-restart`, which runs only if ALL: local ffprobe of cam1 fails now, last good probe > 3 min old (no probe file → refused), no
recreate in 10 min, not in the freeze window — under `flock -w 60 /tmp/retina-cam-watchdog.lock` (shared with
cam_watchdog), else exit 2 "healthy"/"busy"/"frozen". ssh from ops-run: `-F /dev/null -o IdentitiesOnly=yes
-o IdentityAgent=none -i <opskey> -o StrictHostKeyChecking=yes -o UserKnownHostsFile=<pinned>`.

## `status` JSON (interface between ops-run and ops-tick)
`{"ts":…, "sources":{"gatus":{"ok":…},"node_a":{"ok":…},"node_b":{"ok":…},"vm":{"ok":…},"docker_a":{"ok":…},"b":{"ok":…}},
"gatus":{"<key>":true|false,…}, "containers_a":{"<svc>":"running|exited|unhealthy|missing"},
"units_a":{"homelab-caller":"active|…"}, "a":{"mem_avail_mib":…, "disk_free_pct":…, "temp_c":…, "throttled_now":…, "undervoltage_now":…, "load1":…},
"b":{"relay":"running|…", "relay_started_at":…, "cam_up":0|1, "cam_last_ok_age_s":…, "uplink_tx_mbps":…, "mem_avail_mib":…, "disk_free_pct":…, "temp_c":…, "relay_log_tail":[…redacted…]},
"internet":{"ok":…, "rtt_ms":…}}`

## `ops-tick` loop
1. Gate: NTP synchronized (A booted at 1970 after a power cut), not already running (flock). The heartbeat
   (healthchecks.io `HC_OPS_URL`, file root:retina-ops 640) is pinged *after* the tick: success URL, or `/fail` if
   the tick raised.
2. `ops-run status`; unparsable or a dead source → that is itself a finding.
3. Deterministic findings: Gatus key false; cam_up 0 or last ok > 300 s; container/unit not running; disk < 10 %;
   mem < 300 MiB; temp > 80 °C; throttled/undervoltage now; source dead.
4. Only `gatus:host_internet` (dashboard-only) → no model run, no notification. A set already decided with no
   action is not asked again until it changes. New or changed finding set → Claude (Sonnet, `--max-budget-usd 0.25`, `timeout 300`) with the runbook, the status
   JSON (untrusted data, fenced) and the last 10 runs from runs.jsonl (structured fields only). Response schema:
   `{severity: none|P3|P2|P1, diagnosis ≤400, action: none|restart_gatus|restart_alert_bridge|restart_homelab_caller|relay_restart, notify: none|fyi|page, message ≤400}`.
5. Validate; execute the action via `ops-run` (its own preconditions decide); record; notify.
   Faults Gatus already pages for (edge_*, cam_down, plus the `source:b`/`source:node_b` errors that come with B being
   down) → `fyi` at most from the AI, and no deterministic fallback page (no duplicate pages).
6. Same finding still open after an action → deterministic `page` with raw findings. A fallback page counts as sent
   only when ops-run queued it (exit 0); refused/failed/timed-out ones are retried after the 30-min cooldown.
7. Caps: 30 Claude runs/day; on cap, `claude` error, timeout or no internet → deterministic fallback page budget.
8. Daily: deterministic FYI summary from runs.jsonl (no AI), on the first tick at or after 08:00 that day.
   Timeouts: status 60 + claude 300 + action 270 (B relay-restart ssh 240) + notify 30×2 + heartbeat 10 < unit 780 s.
9. Freeze policy `/etc/retina-ops/policy.json`: 2026-12-07T00:00 → 2026-12-14T23:59 no `relay_restart`;
   2026-12-13 no Claude runs at all (deterministic only).

## Red-team findings (2026-11-27) and dispositions
1 token via Bash expansion / env → **removed** (no tools). 2 planted cwd files → `ops-run` `cd /`, `env -i`, compose
`-f -p`, python `-I`. 3 claude.ai connectors → `--strict-mcp-config --mcp-config '{"mcpServers":{}}'`, verified none load.
4 notify row forging → stdin + json.dumps + `ops:<uuid>` sessions. 5 freeze/demo → policy file + B-side preconditions.
6 watchdog race → shared flock. 7 restricted-key bypass → `IdentitiesOnly`, `from=`. 8 shim/secure_path/NoNewPrivileges
→ absolute paths, no NoNewPrivileges, pinned claude copy. 9 state files → earth-owned 0700 dir, flock. 10 status when
VM/Gatus down → primary sources + `ok` flags. 11 duplicate pages / budget starvation → fyi for Gatus-covered faults,
separate fallback budget. 12 persistent injection → no file tools; incidents written by ops-tick, treated as untrusted
and redacted before publishing. 13 VM admin APIs → set auth keys; `compose restart` under setsid.
Cut from v1: free-form `query`, `logs` verb, `camera-find` (cron does it), `docker-prune`, Opus escalation, AI daily summary.
Not detectable yet: frozen/looped-but-valid video, hub not receiving, pager session revoked, config drift (todo: hash
sudoers/ops-run/authorized_keys in status).
