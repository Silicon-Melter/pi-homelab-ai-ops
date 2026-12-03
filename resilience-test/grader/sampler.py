#!/usr/bin/env python3
"""retina-chaos sampler: the outside-in measurement loop. Runs for the whole campaign invocation.

Every PERIOD seconds it writes one row to <run>/samples.jsonl with:
  relay      : freshness probe (see probe_relay.py), path A or B as the controller's control.json says
  gatus      : /health, per-endpoint last result and its age
  vm         : /health
  pager      : unit active?, inbox line counts
  containers : state/health/StartedAt/short-id of the 5 host containers, plus counts of containers/volumes/images
  bside      : one ssh call to B: relay container state/StartedAt/id, .env mtime (never content), logs dir size,
               count of reader sessions from non-grader addresses that ended in the last 25 s (hub continuity),
               docker object counts
  disk       : free fraction of / on A
Separately it appends:
  ops_actions.jsonl : every `sudo ... retina-ops : ... COMMAND=.../ops-run <verb ...>` journal line (verb + redacted args)
  pager.jsonl       : new inbox rows (t + session prefix + kind only, never the message) and matched pager log phrases
and keeps <run>/latest.json (atomic) for the controller.

Reads <run>/control.json {"scenario":..,"phase":..,"relay_path":"A"|"B","skip_ssh":bool} each cycle.
Stops on SIGTERM/SIGINT or when <run>/STOP exists. Never writes frames. Never prints secrets.
"""
import argparse
import calendar
import json
import os
import re
import signal
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (CAT, T, TIMING, append_jsonl, earth_uid, now, read_jsonl, redact, run,  # noqa: E402
                    ssh_b, user_systemctl, write_atomic)
from probe_relay import probe  # noqa: E402

PERIOD = TIMING["probe_period_s"]
GRADER_IPS = ("127.0.0.1", "100.64.0.1", "192.168.0.10")

_RE_OPS = re.compile(r"retina-ops : .*COMMAND=(\S*/ops-run)\s*(\S*)\s*(.*)$")
_PAGER_PHRASES = [
    re.compile(r"Texted you about \d+ item\(s\)"),
    re.compile(r"Sent \d+ FYI"),
    re.compile(r"Calling"),
]

STOP = False


def _stop(*_):
    global STOP
    STOP = True


def http_get(url, timeout=4):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read()
    except Exception as e:
        return 0, redact(repr(e), 120).encode()


def gatus_state():
    st, body = http_get(T["gatus_health"])
    out = {"health_ok": st == 200 and b"UP" in body, "endpoints": {}}
    st, body = http_get(T["gatus_api"])
    out["api_ok"] = st == 200
    if st == 200:
        try:
            for e in json.loads(body):
                res = e.get("results") or []
                last = res[-1] if res else {}
                ts = last.get("timestamp")
                age = None
                if ts:
                    # Gatus timestamps are RFC3339 UTC with nanoseconds
                    try:
                        s = ts.split(".")[0].rstrip("Z")
                        age = round(now() - calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%S")), 1)
                    except Exception:
                        age = None
                out["endpoints"][e.get("key")] = {"success": last.get("success"), "age_s": age}
        except Exception as ex:
            out["api_err"] = redact(repr(ex))
    return out


def vm_state():
    st, body = http_get(T["vm_health"])
    return {"ok": st == 200 and body.strip() == b"OK"}


def pager_state():
    rc, out, _ = run(user_systemctl(["is-active", T["pager_unit"]]), timeout=10)
    inbox = T["inbox_dir"]
    counts = {}
    for name in ("events.jsonl", "fyi.jsonl"):
        p = os.path.join(inbox, name)
        try:
            with open(p, "rb") as f:
                counts[name] = sum(1 for _ in f)
        except Exception:
            counts[name] = None
    return {"active": out.decode().strip() == "active", "inbox": counts}


def containers_a():
    names = T["host_containers"]
    rc, out, err = run(["docker", "inspect", "--format", "{{.Name}}|{{.Id}}|{{json .State}}"] + names, timeout=15)
    res = {}
    for line in out.decode("utf-8", "replace").splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            try:
                st = json.loads(parts[2])
            except json.JSONDecodeError:
                continue
            health = (st.get("Health") or {}).get("Status")
            res[parts[0].lstrip("/")] = {"status": st.get("Status"), "health": health,
                                         "started": str(st.get("StartedAt", ""))[:19], "id": parts[1][:12]}
    for n in names:
        res.setdefault(n, {"status": "missing"})
    counts = {}
    for key, cmd in (("containers", ["docker", "ps", "-aq"]), ("volumes", ["docker", "volume", "ls", "-q"]),
                     ("images", ["docker", "images", "-q"])):
        rc, out, _ = run(cmd, timeout=15)
        counts[key] = len(out.split()) if rc == 0 else None
    return {"state": res, "counts": counts, "err": redact(err) if err else None}


B_SNIPPET = r"""
set +e
C=retina-edge-mediamtx-1
docker inspect "$C" --format '{{.State.Status}}|{{.State.StartedAt}}|{{.Id}}' 2>/dev/null || echo 'missing||'
stat -c %Y /home/earth/retina-edge/.env 2>/dev/null || echo 0
du -sb /home/earth/retina-edge/logs 2>/dev/null | cut -f1 || echo 0
docker logs --since 25s "$C" 2>&1 | grep -E '\[RTSP\] \[(session|conn) ' | grep -vE '127\.0\.0\.1|100\.99\.149\.113|192\.168\.10\.190' | grep -cE 'destroyed|closed'
docker logs --since 25s "$C" 2>&1 | grep -E '\[RTSP\] \[(session|conn) ' | grep -vE '127\.0\.0\.1|100\.99\.149\.113|192\.168\.10\.190' | grep -cE 'is reading from path'
docker logs --since 25s "$C" 2>&1 | grep -cE '\[path cam1\] \[RTSP source\] (ready|not ready|err)'
echo "$(docker ps -aq | wc -l) $(docker volume ls -q | wc -l) $(docker images -q | wc -l)"
"""


def bside():
    rc, out, err = ssh_b(B_SNIPPET, timeout=25)
    if rc != 0 and not out:
        return {"ssh_ok": False, "err": redact(err, 120)}
    lines = out.decode("utf-8", "replace").splitlines()
    try:
        st, started, cid = (lines[0].split("|") + ["", ""])[:3]
        counts = lines[6].split()
        return {
            "ssh_ok": True,
            "relay": {"status": st, "started": started[:19], "id": cid[:12]},
            "env_mtime": int(lines[1] or 0),
            "logs_bytes": int(lines[2] or 0),
            "hub_sessions_ended": int(lines[3] or 0),
            "hub_sessions_started": int(lines[4] or 0),
            "source_events": int(lines[5] or 0),
            "counts": {"containers": int(counts[0]), "volumes": int(counts[1]), "images": int(counts[2])},
        }
    except Exception as ex:
        return {"ssh_ok": True, "parse_err": redact(repr(ex)), "raw_lines": len(lines)}


def disk_a():
    st = os.statvfs("/")
    return {"free_frac": round(st.f_bavail / st.f_blocks, 4)}


def journal_new(cursor_file, match_args, first_since="-60s"):
    """Return list of (realtime_s, MESSAGE) for new journal entries, advancing our own cursor file.

    (journalctl refuses --cursor-file together with --since, so the cursor is handled here: first call reads the
    last `first_since` (or everything the match allows when None), later calls use --after-cursor; --show-cursor
    appends '-- cursor: ...' which we store.)
    """
    cur = None
    try:
        with open(cursor_file) as f:
            cur = f.read().strip() or None
    except OSError:
        pass
    cmd = ["journalctl", "-q", "-o", "json", "--no-pager", "--show-cursor"]
    if cur:
        cmd += ["--after-cursor", cur]
    elif first_since:
        cmd += ["--since", first_since]
    cmd += match_args
    rc, out, err = run(cmd, timeout=20)
    rows = []
    for line in out.decode("utf-8", "replace").splitlines():
        if line.startswith("-- cursor: "):
            try:
                with open(cursor_file, "w") as f:
                    f.write(line[len("-- cursor: "):].strip())
            except OSError:
                pass
            continue
        try:
            j = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            t = int(j.get("__REALTIME_TIMESTAMP", "0")) / 1e6
        except ValueError:
            t = now()
        try:
            mono = int(j.get("__MONOTONIC_TIMESTAMP", "0")) / 1e6   # seconds since boot: immune to a pre-NTP clock
        except ValueError:
            mono = None
        msg = j.get("MESSAGE")
        if isinstance(msg, list):  # binary message as byte list
            msg = bytes(msg).decode("utf-8", "replace")
        rows.append((t, msg or "", mono))
    return rows


def ops_actions(run_dir):
    out = []
    for t, msg, mono in journal_new(os.path.join(run_dir, ".cursor_sudo"), ["_COMM=sudo"]):
        m = _RE_OPS.search(msg)
        if not m:
            continue
        verb = m.group(2) or ""
        out.append({"t": round(t, 3), "mono_s": mono, "verb": verb, "args": redact(m.group(3), 120)})
    return out


def pager_log(run_dir):
    out = []
    for t, msg, _mono in journal_new(os.path.join(run_dir, ".cursor_pager"),
                                     [f"_SYSTEMD_USER_UNIT={T['pager_unit']}", "+", f"USER_UNIT={T['pager_unit']}"]):
        for rx in _PAGER_PHRASES:
            m = rx.search(msg)
            if m:
                out.append({"t": round(t, 3), "log": m.group(0)})
                break
    return out


def inbox_new(state):
    """New inbox rows since last call: only t, session prefix, kind (never the message)."""
    out = []
    for name in ("events.jsonl", "fyi.jsonl"):
        p = os.path.join(T["inbox_dir"], name)
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        off = state.get(name, None)
        if off is None:
            state[name] = size
            continue
        if size < off:  # truncated/rotated: note it, restart from 0
            out.append({"t": now(), "file": name, "shrunk_from": off, "to": size})
            off = 0
        if size > off:
            with open(p, "rb") as f:
                f.seek(off)
                chunk = f.read(size - off)
            state[name] = size
            for line in chunk.decode("utf-8", "replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    out.append({"t": now(), "file": name, "bad_json": True})
                    continue
                sess = str(d.get("session", ""))
                out.append({"t": d.get("t") if isinstance(d.get("t"), (int, float)) else now(),
                            "file": name, "session_prefix": sess.split(":")[0] if sess else "",
                            "session": redact(sess, 60), "kind": d.get("kind")})
    return out


def read_control(run_dir):
    try:
        with open(os.path.join(run_dir, "control.json")) as f:
            return json.load(f)
    except Exception:
        return {"scenario": None, "phase": "idle", "relay_path": "A", "skip_ssh": False}


def dump_since_boot(run_dir):
    """One-shot (power-cut resume): write every ops action and pager log line of the current boot, then exit."""
    for t, msg, mono in journal_new(os.path.join(run_dir, ".cursor_sudo"), ["-b", "0", "_COMM=sudo"], first_since=None):
        m = _RE_OPS.search(msg)
        if m:
            append_jsonl(os.path.join(run_dir, "ops_actions.jsonl"),
                         {"t": round(t, 3), "mono_s": mono, "verb": m.group(2) or "", "args": redact(m.group(3), 120),
                          "since_boot": True})
    for t, msg, _mono in journal_new(os.path.join(run_dir, ".cursor_pager"),
                                     ["-b", "0", f"_SYSTEMD_USER_UNIT={T['pager_unit']}"], first_since=None):
        for rx in _PAGER_PHRASES:
            m = rx.search(msg)
            if m:
                append_jsonl(os.path.join(run_dir, "pager.jsonl"), {"t": round(t, 3), "log": m.group(0), "since_boot": True})
                break


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--period", type=float, default=PERIOD)
    ap.add_argument("--dump-since-boot", action="store_true")
    a = ap.parse_args()
    run_dir = os.path.abspath(a.run_dir)
    os.makedirs(run_dir, exist_ok=True)
    if a.dump_since_boot:
        dump_since_boot(run_dir)
        return
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    samples = os.path.join(run_dir, "samples.jsonl")
    ops_path = os.path.join(run_dir, "ops_actions.jsonl")
    pager_path = os.path.join(run_dir, "pager.jsonl")
    inbox_state = {}
    history = {}
    prev_hashes = []
    inbox_new(inbox_state)  # prime offsets
    append_jsonl(os.path.join(run_dir, "events.jsonl"), {"t": now(), "ev": "sampler_start", "pid": os.getpid()})

    while not STOP and not os.path.exists(os.path.join(run_dir, "STOP")):
        t0 = now()
        ctl = read_control(run_dir)
        row = {"t": round(t0, 3), "scenario": ctl.get("scenario"), "phase": ctl.get("phase")}
        try:
            r = probe(ctl.get("relay_path", "A"), prev_hashes, history)
            prev_hashes = r.get("hashes", [])
            row["relay"] = {k: v for k, v in r.items() if k != "hashes"}
            row["relay"]["hashes"] = r.get("hashes", [])[:4]
        except Exception as ex:
            row["relay"] = {"state": "unknown", "err": redact(repr(ex))}
        for key, fn in (("gatus", gatus_state), ("vm", vm_state), ("pager", pager_state),
                        ("containers", containers_a), ("disk", disk_a)):
            try:
                row[key] = fn()
            except Exception as ex:
                row[key] = {"err": redact(repr(ex))}
        if ctl.get("skip_ssh"):
            row["bside"] = {"skipped": True}
        else:
            try:
                row["bside"] = bside()
            except Exception as ex:
                row["bside"] = {"ssh_ok": False, "err": redact(repr(ex))}
        try:
            for act in ops_actions(run_dir):
                act["scenario"], act["phase"] = ctl.get("scenario"), ctl.get("phase")
                append_jsonl(ops_path, act)
        except Exception as ex:
            row["ops_err"] = redact(repr(ex))
        try:
            for ev in pager_log(run_dir) + inbox_new(inbox_state):
                ev["scenario"], ev["phase"] = ctl.get("scenario"), ctl.get("phase")
                append_jsonl(pager_path, ev)
        except Exception as ex:
            row["pager_err"] = redact(repr(ex))
        row["cycle_s"] = round(now() - t0, 2)
        append_jsonl(samples, row)
        write_atomic(os.path.join(run_dir, "latest.json"), row)
        # sleep the remainder of the period, waking early on stop
        deadline = t0 + a.period
        while now() < deadline and not STOP and not os.path.exists(os.path.join(run_dir, "STOP")):
            time.sleep(0.5)
    append_jsonl(os.path.join(run_dir, "events.jsonl"), {"t": now(), "ev": "sampler_stop"})


if __name__ == "__main__":
    main()
