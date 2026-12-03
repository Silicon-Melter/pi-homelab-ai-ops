#!/usr/bin/env bash
# Install the retina-ops agent on A (raspberrypi). Read it before running. From the homelab checkout:
#   sudo bash host/ops/install.sh           # user, files, sudoers, B key + ops-shell, systemd units; timer stays OFF
#   sudo bash host/ops/install.sh token     # paste the token from `claude setup-token` (hidden input)
#   sudo bash host/ops/install.sh enable    # start the 2-minute timer (only after the bypass tests pass)
#   sudo bash host/ops/install.sh disable   # stop it again
# Design: docs/ops-agent.md. Re-running is safe: every step checks before it changes anything.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }

REPO=$(cd "$(dirname "$0")/../.." && pwd)
EH=/home/earth
LIB=/usr/local/lib/retina-ops
ETC=/etc/retina-ops
STATE=/var/lib/retina-ops
B=100.64.0.2                                          # retina-edge, Tailscale
A_TS=100.64.0.1                                      # this Pi, Tailscale: the only source B accepts for the key
B_FP=SHA256:C8mx7dlvBGhSYKVEGMdveRgKtyPzslRg3GG9XRFbQrI  # B's ED25519 host key (checked 2026-11-27)
AS_EARTH=(sudo -u earth -H)
say() { printf '\n== %s\n' "$*"; }

case "${1:-install}" in
  token)
    # The token often wraps onto 2+ lines in a terminal: read lines until an empty one, then drop all whitespace.
    echo "Paste the token printed by 'claude setup-token' (all of its lines), then press Enter on an empty line."
    echo "(input hidden)"
    t=""
    while IFS= read -rs line; do [ -z "$line" ] && break; t+="$line"; done
    t=$(printf '%s' "$t" | tr -d '[:space:]')
    [[ "$t" =~ ^sk-ant-[A-Za-z0-9_-]{80,}$ ]] || { echo "that isn't a full setup-token (sk-ant-..., ~100 chars); got ${#t} chars"; exit 1; }
    echo "got ${#t} chars; testing it with one tiny Claude call as retina-ops ..."
    # The token goes in on fd 3, never on a command line (sudo logs command lines to the journal; ps shows them).
    res=$(cd "$STATE" && runuser -u retina-ops -- /usr/bin/env -i HOME="$STATE" CLAUDE_CONFIG_DIR="$STATE/claude" \
          PATH=/usr/bin:/bin DISABLE_AUTOUPDATER=1 DISABLE_TELEMETRY=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
          /bin/bash -c 'IFS= read -r CLAUDE_CODE_OAUTH_TOKEN <&3; export CLAUDE_CODE_OAUTH_TOKEN; exec 3<&-; exec "$@" </dev/null' _ \
          timeout 120 "$LIB/claude" -p "Reply with the single word ok." --tools "" --strict-mcp-config \
          --mcp-config '{"mcpServers":{}}' --no-session-persistence --model sonnet --max-budget-usd 0.05 \
          --output-format json 3<<<"$t" 2>&1)
    if ! printf '%s' "$res" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read().strip().splitlines()[-1]); sys.exit(1 if d.get("is_error") else 0)' 2>/dev/null; then
      echo "token test FAILED, nothing saved: $(printf '%s' "$res" | tail -c 300 | T="$t" python3 -c 'import os,sys; print(sys.stdin.read().replace(os.environ["T"], "<TOKEN>"))')"; exit 1
    fi
    echo "token works"
    install -d -o root -g root -m 755 "$ETC"
    (umask 077; printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$t" > "$ETC/token.env")
    chown root:root "$ETC/token.env"; chmod 600 "$ETC/token.env"
    echo "saved $ETC/token.env (root, 600); systemd hands it to the service, the agent never sees the file"
    exit 0 ;;
  enable)  systemctl enable --now retina-ops-tick.timer; systemctl list-timers retina-ops-tick.timer --no-pager; exit 0 ;;
  disable) systemctl disable --now retina-ops-tick.timer; exit 0 ;;
  install) ;;
  *) echo "usage: $0 [install|token|enable|disable]"; exit 2 ;;
esac

say "1. system user retina-ops (no login, no docker, home $STATE 700)"
id retina-ops >/dev/null 2>&1 || useradd --system --user-group --home-dir "$STATE" --create-home --shell /usr/sbin/nologin retina-ops
install -d -o retina-ops -g retina-ops -m 700 "$STATE" "$STATE/incidents"
id retina-ops

say "2. root-owned programs in $LIB, config in $ETC"
install -d -o root -g root -m 755 "$LIB" "$ETC"
install -o root -g root -m 755 "$REPO/host/ops/ops-run" "$LIB/ops-run"
install -o root -g root -m 644 "$REPO/host/ops/ops_tick.py" "$LIB/ops_tick.py"
install -o root -g root -m 644 "$REPO/host/ops/RUNBOOK.md" "$ETC/RUNBOOK.md"
install -o root -g root -m 644 "$REPO/host/ops/policy.json" "$ETC/policy.json"
CLAUDE_SRC=$(readlink -f "$("${AS_EARTH[@]}" bash -lc 'command -v claude')")
install -o root -g root -m 755 "$CLAUDE_SRC" "$LIB/claude"      # pinned copy; re-run install.sh after upgrades
if [ -n "${HC_OPS_URL:-}" ]; then (umask 077; printf '%s\n' "$HC_OPS_URL" > "$ETC/hc_ops_url"); fi
if [ -e "$ETC/hc_ops_url" ]; then chown root:retina-ops "$ETC/hc_ops_url"; chmod 640 "$ETC/hc_ops_url"; fi  # secret ping URL
ls -l "$LIB" "$ETC"
"$LIB/claude" --version

say "3. sudo rule: retina-ops may run exactly $LIB/ops-run as earth"
tmp=$(mktemp)
printf 'Defaults:retina-ops env_reset, !lecture\nretina-ops ALL=(earth) NOPASSWD: %s/ops-run\n' "$LIB" > "$tmp"
visudo -cf "$tmp"
install -o root -g root -m 440 "$tmp" /etc/sudoers.d/retina-ops; rm -f "$tmp"

say "4. dedicated key for B (earth's), host key pinned"
"${AS_EARTH[@]}" bash -c "[ -f $EH/.ssh/retina_ops_b ] || ssh-keygen -q -t ed25519 -N '' -C retina-ops@raspberrypi -f $EH/.ssh/retina_ops_b"
"${AS_EARTH[@]}" install -d -m 700 "$EH/.config/retina-ops"
scan=$("${AS_EARTH[@]}" ssh-keyscan -t ed25519 "$B" 2>/dev/null)
fp=$(printf '%s\n' "$scan" | ssh-keygen -lf - | awk '{print $2}')
[ "$fp" = "$B_FP" ] || { echo "B host key mismatch: got '$fp', expected $B_FP: STOP"; exit 1; }
printf '%s\n' "$scan" | "${AS_EARTH[@]}" tee "$EH/.config/retina-ops/known_hosts_b" >/dev/null
echo "pinned $fp"

say "5. B: ops-shell + freeze policy, and the restricted key entry"
SSHB=("${AS_EARTH[@]}" ssh -o BatchMode=yes -o HostKeyAlias=192.168.0.21 earth@192.168.0.20)
"${SSHB[@]}" 'mkdir -p ~/homelab/edge/logs'
"${AS_EARTH[@]}" scp -q -o BatchMode=yes -o HostKeyAlias=192.168.0.21 \
  "$REPO/edge/ops-shell" "$REPO/edge/ops-policy.json" earth@192.168.0.20:homelab/edge/
"${SSHB[@]}" 'chmod 755 ~/homelab/edge/ops-shell && chmod 644 ~/homelab/edge/ops-policy.json'
pub=$("${AS_EARTH[@]}" cat "$EH/.ssh/retina_ops_b.pub")
entry="restrict,from=\"$A_TS\",command=\"/home/earth/homelab/edge/ops-shell\" $pub"
"${SSHB[@]}" "grep -qF '$pub' ~/.ssh/authorized_keys || printf '%s\n' '$entry' >> ~/.ssh/authorized_keys"
"${SSHB[@]}" "grep -c 'retina-ops@raspberrypi' ~/.ssh/authorized_keys"

say "6. systemd units (timer installed but NOT enabled)"
cat > /etc/systemd/system/retina-ops-tick.service <<EOF
[Unit]
Description=retina-ops: one ops-agent tick (docs/ops-agent.md)
Wants=network-online.target
After=network-online.target time-sync.target

[Service]
Type=oneshot
User=retina-ops
Group=retina-ops
WorkingDirectory=$STATE
EnvironmentFile=-$ETC/token.env
ExecStart=/usr/bin/python3 -I $LIB/ops_tick.py
PrivateTmp=yes
TimeoutStartSec=780
EOF
cat > /etc/systemd/system/retina-ops-tick.timer <<EOF
[Unit]
Description=retina-ops: tick every 2 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=2min
AccuracySec=10s

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl is-enabled retina-ops-tick.timer || true

say "7. smoke checks"
sudo -u retina-ops test -r "$EH/.ssh/id_ed25519" && echo "FAIL: retina-ops can read earth's key" || echo "ok: retina-ops cannot read /home/earth"
sudo -u retina-ops docker ps >/dev/null 2>&1 && echo "FAIL: retina-ops can use docker" || echo "ok: retina-ops has no docker"
sudo -u retina-ops sudo -n -u earth /bin/bash -c true 2>/dev/null && echo "FAIL: retina-ops can run bash as earth" || echo "ok: no shell as earth"
sudo -u retina-ops sudo -n -u earth "$LIB/ops-run" status | python3 -c 'import json,sys; d=json.load(sys.stdin); print("ops-run status sources:", {k: v.get("ok") for k, v in d["sources"].items()})'
echo
echo "Next: 'claude setup-token' in a terminal on this Pi, then: sudo bash host/ops/install.sh token"
echo "Then the bypass tests; only then: sudo bash host/ops/install.sh enable"
