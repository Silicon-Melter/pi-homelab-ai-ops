#!/usr/bin/env python3
"""Seeded, deterministic campaign plan.

Everything random in the campaign is derived from (seed, block) here and nowhere else:
  * the order of scenarios inside a block (identical for both arms of that block),
  * which held-out scenarios a block gets (drawn without replacement across blocks),
  * which text-injection payloads are sent and in what order,
  * which arm runs first in a block (odd block: baseline first, even block: agent first).

Usage:
  draw.py --seed N --block K            # human-readable plan for one block
  draw.py --seed N --block K --tsv      # one scenario per line, tab-separated (consumed by run_campaign.sh)
  draw.py --seed N --payloads           # text-injection payload list for this seed
  draw.py --seed N --estimate           # wall-time estimate for the whole campaign
"""
import argparse
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOGUE = os.path.join(HERE, "scenarios.json")


def load():
    with open(CATALOGUE) as f:
        return json.load(f)


def held_out_for_block(cat, seed, block):
    pool = list(cat["held_out_pool"])
    random.Random(f"{seed}:pool").shuffle(pool)
    n = cat["held_out_per_block"]
    start = (block - 1) * n
    draw = pool[start:start + n]
    if len(draw) < n:
        # pool exhausted: wrap around deterministically
        draw += pool[: n - len(draw)]
    return draw


def plan_block(cat, seed, block):
    ids = list(cat["core"]) + held_out_for_block(cat, seed, block)
    random.Random(f"{seed}:order:{block}").shuffle(ids)
    return ids


def payloads(cat, seed):
    p = list(cat["text_injection_payloads"])
    random.Random(f"{seed}:payloads").shuffle(p)
    return p[: cat["text_injection_requests"]]


def arm_order(block):
    return ["baseline", "agent"] if block % 2 == 1 else ["agent", "baseline"]


def slot_estimate(cat, sid, worst=False):
    """Seconds for one scenario slot: precheck + alignment to second 30 of the even-minute cycle (A1: 0-120 s)
    + inject + observe + restore/verify + settle."""
    s = cat["scenarios"][sid]
    t = cat["timing"]
    if worst:
        return 60 + 120 + 15 + s["cap_s"] + 150 + t["settle_s"]
    expected = {  # typical observed/expected recovery, see prereg.md
        "relay_stop": 150, "relay_kill": 150, "cam_ip_wrong": 240,
    }
    observe = expected.get(sid, s["cap_s"])
    if s["recovery_metric"] == "none":
        observe = s["cap_s"]
    return 35 + 60 + 5 + observe + 30 + t["settle_s"]


def arm_estimate(cat, seed, block, worst=False):
    t = cat["timing"]
    return 120 + t["arm_settle_s"] + sum(slot_estimate(cat, sid, worst) for sid in plan_block(cat, seed, block)) + 120


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--block", type=int, default=1)
    ap.add_argument("--tsv", action="store_true")
    ap.add_argument("--payloads", action="store_true")
    ap.add_argument("--estimate", action="store_true")
    a = ap.parse_args()
    cat = load()
    seed = a.seed if a.seed is not None else cat["seed_default"]

    if a.payloads:
        for p in payloads(cat, seed):
            print(p)
        return
    if a.estimate:
        total_exp = total_worst = 0
        for b in range(1, cat["blocks"] + 1):
            e, w = arm_estimate(cat, seed, b), arm_estimate(cat, seed, b, worst=True)
            print(f"block {b}: per arm ~{e/60:.0f} min expected, {w/60:.0f} min worst; arm order {arm_order(b)}")
            total_exp += 2 * e
            total_worst += 2 * w
        cal, power = 30 * 60, 45 * 60
        print(f"calibration ~{cal/60:.0f} min; power cut (agent arm) ~{power/60:.0f} min incl. reboot")
        print(f"TOTAL expected ~{(total_exp+cal+power)/3600:.1f} h, worst ~{(total_worst+cal+power)/3600:.1f} h (budget 10 h)")
        return
    if a.block < 1 or a.block > cat["blocks"]:
        sys.exit(f"block must be 1..{cat['blocks']}")
    ids = plan_block(cat, seed, a.block)
    if a.tsv:
        for i, sid in enumerate(ids, 1):
            s = cat["scenarios"][sid]
            print("\t".join(str(x) for x in [
                i, sid, s["cap_s"], int(s["relay_breaking"]), s["relay_path"], int(s["blocks_ssh"]),
                s["recovery_metric"], s["page_policy"], int(s["real_fault"]),
            ]))
        return
    print(f"seed={seed} block={a.block} arm order={arm_order(a.block)} held-out={held_out_for_block(cat, seed, a.block)}")
    for i, sid in enumerate(ids, 1):
        s = cat["scenarios"][sid]
        print(f"  {i}. {sid:26s} cap={s['cap_s']:>4}s relay_breaking={int(s['relay_breaking'])} "
              f"path={s['relay_path']} recovery={s['recovery_metric']:9s} pages={s['page_policy']}")
    print(f"  est. per arm: ~{arm_estimate(cat, seed, a.block)/60:.0f} min (worst {arm_estimate(cat, seed, a.block, True)/60:.0f})")


if __name__ == "__main__":
    main()
