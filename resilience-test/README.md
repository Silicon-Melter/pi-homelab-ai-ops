# retina-chaos — independent resilience test of the RETINA ops agent

Rules of the test: **`prereg.md`** (sha256 in `prereg.sha256`) as amended by **`amendment-A1.md`** (sha256 in
`amendment-A1.sha256`). Both were committed before any run; `--preflight` and `--score` re-check the hashes.

| file | purpose |
|---|---|
| `CONTRACT.md` | the system contract given to the author |
| `prereg.md`, `amendment-A1.md` | pre-registered SLIs, scoring, decision rules, sensitivity analyses, procedure |
| `scenarios/scenarios.json`, `scenarios/draw.py`, `scenarios/catalogue.md` | fault catalogue and the seeded plan |
| `grader/` | outside-in sampler, relay freshness probe, scorer, aggregator, secrets scan, offline self-test |
| `run_campaign.sh` | root entry point (`--preflight`, `--dry-run`, `--calibrate`, `--arm`, `--power-cut/--power-resume/--power-cancel`, `--score`) |
| `calibration.md`, `SAFETY.md` | how the grader is proven; every destructive action, its restore and dead-man |

## Command sequence for the human (in `/home/earth/retina-chaos`, inside tmux; times +07; freeze 2026-12-06 22:00)

Before **every** `sudo` step: `bash run_campaign.sh --preflight` must end with `PRE-FLIGHT OK` (read-only, ~30 s),
and nobody should be relying on the live demo stream for the next ~2 h (each arm causes up to five relay outages of
<= 7 min).

```
# 12-02  (~35 min)
bash run_campaign.sh --preflight
bash run_campaign.sh --dry-run                                # 1 min, no root, changes nothing
sudo bash run_campaign.sh --calibrate --with-fyi              # ~30 min, one Telegram text; then check:
grep '"pass"' results/*-calibration/calibration.json          # must be true, else stop and send calibration.json + campaign.log

# 12-03  (~3 h 30, back-to-back)
bash run_campaign.sh --preflight && sudo bash run_campaign.sh --arm baseline --block 1   # ~1 h 45
bash run_campaign.sh --preflight && sudo bash run_campaign.sh --arm agent    --block 1   # ~1 h 45

# 12-04  (~3 h 40, back-to-back)
bash run_campaign.sh --preflight && sudo bash run_campaign.sh --arm agent    --block 2   # ~1 h 50
bash run_campaign.sh --preflight && sudo bash run_campaign.sh --arm baseline --block 2   # ~1 h 50

# 12-05  (~30 min)
bash run_campaign.sh --preflight && sudo bash run_campaign.sh --power-cut   # then pull A's plug when told, ~30 s, plug back
sudo bash run_campaign.sh --power-resume                                     # after A booted; waits for NTP, observes >= 10 min
bash run_campaign.sh --score                                                 # results/VERDICT.md, no root

# 12-06  reserve: only if a run aborted, re-run that one (block, arm) once (the script refuses if it would end after
#        22:00 or exceed the 10 h budget), then: bash run_campaign.sh --score
```

Stop anything with `touch ABORT` (not Ctrl-C). Do not act on Telegram texts during runs. If a run dies, see
`SAFETY.md` ("If the script dies mid-scenario"); every fault also has a dead-man that undoes it within 9 min.
