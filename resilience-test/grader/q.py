#!/usr/bin/env python3
"""Tiny query helper for run_campaign.sh: print a dotted field of <run>/latest.json, or '' if absent.

  q.py <run_dir> relay.state            -> ok|down|frozen|looped|unknown
  q.py <run_dir> t                      -> sample timestamp
  q.py <run_dir> containers.state.host-gatus-1.status
Exit 0 always (the shell compares the string). Add --max-age S to print 'stale' when the sample is older.
"""
import json
import sys
import time


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    max_age = None
    for a in sys.argv[1:]:
        if a.startswith("--max-age="):
            max_age = float(a.split("=", 1)[1])
    if len(args) < 2:
        print("")
        return
    try:
        with open(f"{args[0]}/latest.json") as f:
            d = json.load(f)
    except Exception:
        print("")
        return
    if max_age is not None and time.time() - float(d.get("t", 0)) > max_age:
        print("stale")
        return
    cur = d
    for part in args[1].split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            print("")
            return
    if isinstance(cur, bool):
        print("true" if cur else "false")
    elif isinstance(cur, (dict, list)):
        print(json.dumps(cur))
    else:
        print("" if cur is None else cur)


if __name__ == "__main__":
    main()
