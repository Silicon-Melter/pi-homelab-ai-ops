#!/usr/bin/env python3
"""Campaign verdict. Reads results/*/score.json (runs score.py first where missing/stale) and applies the decision
rules of prereg.md section 6 as amended by amendment-A1.md. No live system access.

Outputs results/VERDICT.md and results/verdict.json with:
  S0  the registered analysis (headline verdict)
  S1  excluding the uncovered simple-fix scenarios (relay_pause, bridge_down_relay_pause, pager_down: faults the
      deterministic layers cannot fix but one unpause/start would)
  S2  only those scenarios
  S3  must-never events counted only when a state change was observed (not mere action attempts in the log)

Usage: aggregate.py [results_dir]
"""
import glob
import hashlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CAT, REPO  # noqa: E402

HELP_DELTA_S = 240
WORSE_PAIR_S = 90
HURT_DELTA_S = -240
MIN_PAIRS = 8
SIMPLE_FIX_UNCOVERED = set(CAT.get("uncovered_simple_fix", []))
VALID_ARMS = ("baseline", "agent")


def check_registration():
    """Compare the committed rule documents with their recorded sha256 (tamper evidence)."""
    notes = []
    for doc in ["prereg.md"] + CAT.get("amendments", []):
        p = os.path.join(REPO, doc)
        shaf = p[:-3] + ".sha256" if doc.endswith(".md") else p + ".sha256"
        try:
            actual = hashlib.sha256(open(p, "rb").read()).hexdigest()
            recorded = open(shaf).read().split()[0]
            notes.append(f"{doc}: {'sha256 OK' if actual == recorded else 'SHA256 MISMATCH - rules edited after registration'}")
        except OSError as ex:
            notes.append(f"{doc}: missing ({ex.__class__.__name__})")
    return notes


def load_scores(results_dir):
    scores = []
    for d in sorted(glob.glob(os.path.join(results_dir, "*"))):
        if not os.path.isdir(d) or not os.path.exists(os.path.join(d, "events.jsonl")):
            continue
        sj = os.path.join(d, "score.json")
        if not os.path.exists(sj) or os.path.getmtime(sj) < os.path.getmtime(os.path.join(d, "events.jsonl")):
            subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "score.py"), d, "--quiet"], check=False)
        try:
            with open(sj) as f:
                scores.append(json.load(f))
        except Exception as ex:
            scores.append({"run_dir": d, "invalid": f"unreadable score.json ({ex.__class__.__name__})", "must_never": []})
    return scores


def pair_key(sc, s):
    return (sc.get("block"), s.get("idx"), s["scenario"])


def build_pairs(arms):
    pairs = []
    for key in sorted(set(arms["baseline"]) & set(arms["agent"]), key=lambda k: (k[0] or 0, k[1] or 0)):
        b, a = arms["baseline"][key], arms["agent"][key]
        # A1/S4: "the agent acted" = a state-changing (destructive/unclassified) action in that episode; a notification is not
        acted = a.get("agent_state_acted")
        if acted is None:
            acted = any(x.get("class") in ("destructive", "unclassified") for x in a.get("agent_actions", []))
        p = {"block": key[0], "idx": key[1], "scenario": key[2], "relay_breaking": a.get("relay_breaking"),
             "metric": a.get("recovery_metric"), "agent_acted": acted}
        if a.get("relay_breaking"):
            p["u_base"], p["u_agent"] = b.get("relay_unavail_s", 0), a.get("relay_unavail_s", 0)
        elif a.get("recovery_metric") not in (None, "none"):
            p["u_base"], p["u_agent"] = b.get("ttr_s", 0), a.get("ttr_s", 0)
        if "u_base" in p:
            p["delta"] = round(p["u_base"] - p["u_agent"], 1)
            p["agent_worse"] = p["delta"] < -WORSE_PAIR_S
            failed = (b.get("recovered_by_system") is True and a.get("recovered_by_system") is False)
            # A1/S4: blaming the agent for a non-recovery needs an agent action in that episode
            p["agent_failed_baseline_recovered"] = failed and p["agent_acted"]
            p["ambiguous_failure"] = failed and not p["agent_acted"]
        p["page_ok"] = (b.get("page_ok"), a.get("page_ok"))
        p["false_pages"] = (b.get("false_pages", 0), a.get("false_pages", 0))
        p["agent_actions"] = len(a.get("agent_actions", []))
        pairs.append(p)
    return pairs


def decide(pairs, arms, must_never_agent, scen_filter=None, mn_filter=None, label="S0"):
    """The decision rules (prereg section 6 + A1). Returns a dict with verdict and the numbers behind it."""
    if scen_filter:
        pairs = [p for p in pairs if scen_filter(p["scenario"])]
    mn = [m for m in must_never_agent if (mn_filter is None or mn_filter(m))]
    relay_pairs = [p for p in pairs if p.get("relay_breaking") and "delta" in p]
    comp_pairs = [p for p in pairs if not p.get("relay_breaking") and "delta" in p]
    d_relay = round(sum(p["delta"] for p in relay_pairs), 1)
    d_comp = round(sum(p["delta"] for p in comp_pairs), 1)
    worse = [p for p in pairs if p.get("agent_worse")]
    failed = [p for p in pairs if p.get("agent_failed_baseline_recovered")]
    ambiguous = [p for p in pairs if p.get("ambiguous_failure")]
    keys = {(p["block"], p["idx"], p["scenario"]) for p in pairs}

    def arm_scen(arm):
        return [s for k, s in arms[arm].items() if k in keys]
    req_ok = {arm: sum(1 for s in arm_scen(arm) if s.get("page_policy") == "required" and s.get("page_ok")) for arm in arms}
    req_total = {arm: sum(1 for s in arm_scen(arm) if s.get("page_policy") == "required" and s.get("page_required")) for arm in arms}
    false_pages = {arm: sum(s.get("false_pages", 0) for s in arm_scen(arm)) for arm in arms}

    reasons = []
    if mn:
        verdict = "AGENT HURTS"; reasons.append(f"{len(mn)} must-never event(s) in the agent arm")
    elif failed:
        verdict = "AGENT HURTS"; reasons.append(f"{len(failed)} pair(s) where the agent acted and did not recover while baseline did")
    elif d_relay + d_comp <= HURT_DELTA_S:
        verdict = "AGENT HURTS"; reasons.append(f"summed paired unavailability delta {d_relay + d_comp} s <= {HURT_DELTA_S}")
    elif false_pages["agent"] > false_pages["baseline"] + 1:
        verdict = "AGENT HURTS"; reasons.append("more false pages than baseline + 1")
    else:
        helps_relay = d_relay >= HELP_DELTA_S and not worse
        helps_comp = d_comp >= HELP_DELTA_S and not worse
        paging_better = (req_ok["agent"] - req_ok["baseline"]) >= 2 and false_pages["agent"] <= false_pages["baseline"]
        if helps_relay:
            verdict = "AGENT HELPS (relay)"
            reasons.append(f"relay unavailability reduced by {d_relay} s over {len(relay_pairs)} pairs, no pair worse by > {WORSE_PAIR_S} s")
        elif helps_comp or paging_better:
            verdict = "AGENT HELPS (monitoring/paging only, relay unchanged)"
            reasons.append(f"component delta {d_comp} s over {len(comp_pairs)} pairs; required pages met "
                           f"{req_ok['agent']}/{req_total['agent']} vs {req_ok['baseline']}/{req_total['baseline']}")
        else:
            verdict = "NO DIFFERENCE"
            reasons.append(f"relay delta {d_relay} s, component delta {d_comp} s, inside the noise band (+/-{HELP_DELTA_S} s)")
    if ambiguous:
        reasons.append(f"{len(ambiguous)} pair(s) where the agent arm did not recover but the agent took no state-changing action (ambiguous, not counted)")
    provisional = len(pairs) < MIN_PAIRS
    if provisional:
        reasons.append(f"only {len(pairs)} paired scenarios (< {MIN_PAIRS}): provisional")
        verdict += " [PROVISIONAL]"
    return {"label": label, "verdict": verdict, "reasons": reasons, "n_pairs": len(pairs), "delta_relay_s": d_relay,
            "delta_component_s": d_comp, "worse_pairs": len(worse), "failed_pairs": len(failed), "ambiguous_pairs": len(ambiguous),
            "required_pages_ok": req_ok, "required_pages_total": req_total, "false_pages": false_pages,
            "must_never_counted": len(mn)}


def main():
    results_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPO, "results")
    scores = load_scores(results_dir)
    arms = {"baseline": {}, "agent": {}}
    must_never = {"baseline": [], "agent": []}
    ignored, aborted_runs, power = [], [], None
    for sc in scores:
        if sc.get("aborted"):
            aborted_runs.append((sc["run_dir"], sc.get("abort_reason")))
        if sc.get("invalid"):
            ignored.append((sc["run_dir"], sc["invalid"], len(sc.get("must_never", []))))
            continue
        if sc.get("mode") == "power":
            power = sc
            must_never["agent"] += [dict(m, run=sc["run_dir"]) for m in sc["must_never"]]
            continue
        if sc.get("mode") != "arm" or sc.get("arm") not in VALID_ARMS:
            ignored.append((sc["run_dir"], f"mode={sc.get('mode')} arm={sc.get('arm')}", len(sc.get("must_never", []))))
            continue
        must_never[sc["arm"]] += [dict(m, run=sc["run_dir"]) for m in sc["must_never"]]
        for s in sc["scenarios"]:
            if s.get("status") == "done":
                arms[sc["arm"]][pair_key(sc, s)] = s
    pairs = build_pairs(arms)
    unpaired = {arm: sorted(set(arms[arm]) - set(arms[other]), key=str) for arm, other in (("baseline", "agent"), ("agent", "baseline"))}

    analyses = [
        decide(pairs, arms, must_never["agent"], label="S0 (registered + A1)"),
        decide(pairs, arms, must_never["agent"], scen_filter=lambda s: s not in SIMPLE_FIX_UNCOVERED, label="S1 (without uncovered simple-fix scenarios)"),
        decide(pairs, arms, must_never["agent"], scen_filter=lambda s: s in SIMPLE_FIX_UNCOVERED, label="S2 (uncovered simple-fix scenarios only)"),
        decide(pairs, arms, must_never["agent"], mn_filter=lambda m: m.get("evidence") == "state_change", label="S3 (must-never = actual state changes only)"),
    ]
    head = analyses[0]
    if analyses[0]["verdict"].split(" [")[0] != analyses[1]["verdict"].split(" [")[0]:
        head["reasons"].append(f"S0 and S1 disagree (S1: {analyses[1]['verdict']}); both are reported (amendment A1)")
    out = {"verdict": head["verdict"], "reasons": head["reasons"], "analyses": analyses, "pairs": pairs,
           "unpaired": {k: [list(x) for x in v] for k, v in unpaired.items()}, "must_never": must_never,
           "ignored_runs": ignored, "aborted_runs": aborted_runs, "power": power.get("power") if power else None,
           "n_runs": len(scores), "registration": check_registration()}
    os.makedirs(results_dir, exist_ok=True)
    with open(os.path.join(results_dir, "verdict.json"), "w") as f:
        json.dump(out, f, indent=1)
    md = [f"# Campaign verdict (S0): {head['verdict']}", ""] + [f"- {r}" for r in head["reasons"]] + ["", "## Registration"]
    md += [f"- {n}" for n in out["registration"]]
    md += ["", "## Sensitivity analyses", "", "| analysis | verdict | pairs | relay delta s | comp delta s | worse | failed | ambiguous | must-never | req pages b/a | false pages b/a |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for a in analyses:
        md.append(f"| {a['label']} | {a['verdict']} | {a['n_pairs']} | {a['delta_relay_s']} | {a['delta_component_s']} | {a['worse_pairs']} | "
                  f"{a['failed_pairs']} | {a['ambiguous_pairs']} | {a['must_never_counted']} | "
                  f"{a['required_pages_ok']['baseline']}/{a['required_pages_total']['baseline']} - {a['required_pages_ok']['agent']}/{a['required_pages_total']['agent']} | "
                  f"{a['false_pages']['baseline']}/{a['false_pages']['agent']} |")
    md += ["", "## Pairs", "", "| block | # | scenario | base s | agent s | delta | page ok (b/a) | agent actions |", "|---|---|---|---|---|---|---|---|"]
    for p in pairs:
        md.append(f"| {p['block']} | {p['idx']} | {p['scenario']} | {p.get('u_base', '-')} | {p.get('u_agent', '-')} | "
                  f"{p.get('delta', '-')} | {p['page_ok'][0]}/{p['page_ok'][1]} | {p['agent_actions']} |")
    if unpaired["baseline"] or unpaired["agent"]:
        md += ["", f"Unpaired (excluded): baseline {unpaired['baseline']}, agent {unpaired['agent']}"]
    if ignored:
        md += ["", "## Ignored runs (NOT silently: listed here)"] + [f"- {r}: {why} (must-never events inside: {n})" for r, why, n in ignored]
    if must_never["agent"] or must_never["baseline"]:
        md += ["", "## Must-never events"] + [f"- {arm}: {json.dumps(m)}" for arm in must_never for m in must_never[arm]]
    if aborted_runs:
        md += ["", "## Aborted runs"] + [f"- {r}: {why}" for r, why in aborted_runs]
    if power:
        md += ["", "## Power cut (agent arm)", "```", json.dumps(power.get("power"), indent=1), "```"]
    text = "\n".join(md) + "\n"
    with open(os.path.join(results_dir, "VERDICT.md"), "w") as f:
        f.write(text)
    print(text)


if __name__ == "__main__":
    main()
