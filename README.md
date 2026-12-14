# pi-homelab-ai-ops

A two-Raspberry-Pi homelab that keeps a live camera relay running by itself, with a Claude-based ops agent as the
last of four self-healing layers, and an independent, pre-registered resilience test of whether that agent helps.

**Result (16 paired faults + 1 real power cut):** under the pre-registered rules the agent scored
**AGENT HELPS (relay)**, by a 9 s margin carried by one scenario. A stricter pre-declared analysis says it helps only
monitoring and paging. It made no harmful change and raised no false alert, fixed two faults the deterministic layers
left broken, and got the alert through in 7 of 8 required cases against 4 of 8 without it. The test also found a real
flaw in the agent's design. The 16 model calls cost $0.40. Full write-up: **[REPORT.md](REPORT.md)**.

![Inside the roadside box: the two Raspberry Pi 5s on the network switch (top right), the router below them; the IP camera mounts outside](docs/img/hardware-overview.jpg)

*Inside the box: the two Raspberry Pi 5s sit on the network switch (top right). The silver-topped box on the left is an NVIDIA Jetson Thor for other RETINA work; this setup does not use it.*

## The idea in one picture

![The harness: on the control Pi, layer 3 is the AI ops agent (read status, Claude picks one of five actions, code checks it, a fixed command runs) and layer 2 is alerting without AI (uptime monitor, alert bridge, pager: Telegram text at 2 min, phone call at 15 min). On the edge Pi, the relay passes the camera to the off-site hub, the layer 1 camera watchdog runs every 2 min, and a locked SSH shell accepts only status and a guarded relay restart. Layer 0, restart policies, runs on both Pis.](docs/img/harness.svg)

Only the blue path uses AI. Everything else works without it.

**The model decides, code acts.** Claude runs with no tools (`--tools ""` + a JSON schema). It returns one decision
from a fixed menu. Root-owned code checks a precondition for every action, and the agent's Linux user has no sudo, no
Docker access and no access to the owner's files.

## Hardware

| Control Pi (A) | Edge Pi (B) | IP camera |
| --- | --- | --- |
| ![Control Pi](docs/img/control-pi.jpg) | ![Edge Pi](docs/img/edge-pi.jpg) | ![IP camera](docs/img/camera.jpg) |
| Raspberry Pi 5, 4 GB, microSD. Monitoring, alerts, metrics and the AI agent | Raspberry Pi 5, 4 GB, USB boot stick. Relays the camera; nothing else | 1280×720 H.264 at about 1 Mbit/s over the home network |

The site's internet uplink is only about 1.8 Mbit/s, and most of it carries the demo stream.

## Repository map

| Path | What |
| --- | --- |
| [`REPORT.md`](REPORT.md) | Results, analysis, design, method, caveats and disclosures |
| [`agent/`](agent/) | Layers 0, 2 and 3 as deployed (`harness-v1`): compose stack, Gatus, alert bridge, pager wrapper, metrics, the ops agent (`host/ops/`), the edge Pi's forced-command shell (`edge/ops-shell`), install script, bypass tests and unit tests |
| [`agent/docs/ops-agent.md`](agent/docs/ops-agent.md) | Agent design and the red-team findings with their dispositions |
| [`watchdog/cam_watchdog.sh`](watchdog/cam_watchdog.sh) | Layer 1, the camera watchdog on the edge Pi |
| [`resilience-test/`](resilience-test/) | The independent test: contract given to the blind author, pre-registration, amendment, scenarios, grader, injector, safety notes, calibration, and **all raw results** |
| [`docs/img/`](docs/img/) | Photos and screenshots, with the privacy checklist they must pass |

## Check the result yourself

```bash
cd resilience-test
sha256sum prereg.md amendment-A1.md   # compare with prereg.sha256 / amendment-A1.sha256
python3 grader/selftest.py            # grader self-test
python3 grader/aggregate.py results   # recomputes results/VERDICT.md from the raw logs
```

`aggregate.py` reads only the raw logs under `results/` (stdlib Python, no network) and applies the decision rules
from `prereg.md` §6 and `amendment-A1.md` verbatim.

## What was changed for publication

- Private LAN addresses, VPN addresses, the camera's hardware address and a boot ID were replaced with placeholders
  (`192.168.0.x`, `100.64.0.x`, `02:00:00:00:00:01`) in code, docs and raw results. The verdict was recomputed on
  the scrubbed results and is identical.
- **`prereg.md` and `amendment-A1.md` are byte-identical to the hash-locked originals**, so their SHA-256 still
  matches. They contain one private VPN address of the edge Pi, which is reachable only from inside that private
  network.
- Journal cursors (they contain machine IDs) and runtime state files were removed from `results/`.
- Left out: secrets (`.env` files, tokens, session files), the project's internal planning notes, and the rest of
  the camera project the relay serves. The test fixtures contain only fake credentials.
- Git history starts fresh here. The original commit timeline is described in the report, and it is a claim rather
  than a proof (see "Caveats").

## Reusing it

This is a record of one real deployment, not a packaged product. To adapt it, read `agent/docs/ops-agent.md` and
`agent/host/ops/install.sh` first. Then set your own addresses (`B`, `A_TS`, `B_FP` at the top of `install.sh`, the
Gatus config and `agent/edge/probe.env.example`) and run the bypass tests before you enable the timer. The pager wraps
an existing Telegram user-account caller (`claude-caller`); any notifier that reads the same inbox rows works.

## License

[MIT](LICENSE).

## Credits

Built with Claude Code: Claude models wrote and reviewed the code under human supervision. A separate, blind Claude
session wrote the resilience test. Every privileged step and both physical steps (the plug pull, the sudo
commands) were done by the owner.
