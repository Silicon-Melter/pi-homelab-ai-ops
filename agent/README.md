# homelab

Two Raspberry Pi 5s (4 GB) and one VIGI IP camera, kept running by deterministic self-healing, monitoring with
Telegram alerts, and a Claude ops agent inside OS-enforced guardrails. RETINA is the worked example.

| dir | runs on | what |
|---|---|---|
| `edge/` | B `retina-edge` (demo relay) | cam1 probe (cron), tiny Gatus watching A. Nothing heavy, ever. |
| `host/` | A `raspberrypi` | Gatus, VictoriaMetrics, exporters, the ops agent, extra workloads |
| `docs/` | | design, runbooks, results |

Secrets live in `*.env` files next to each compose file (mode 600, git-ignored). Never commit frames or recordings (PDPA).
