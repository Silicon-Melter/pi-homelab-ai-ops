#!/usr/bin/env python3
"""Outside-in freshness probe of the demo relay. Frames stay in memory; only hashes/statistics leave.

Method (pre-registered, see prereg.md "SLI-1"):
  ffmpeg pulls `CAPTURE_S` seconds of the RTSP stream over TCP, decodes it, downsamples to 64x36 gray at
  4 fps and pipes raw bytes to us. We hash every frame (sha1 prefix) and compute the mean absolute pixel
  difference between first and last frame.

  state = down     if fewer than MIN_FRAMES frames arrived (connection refused/stalled/no source)
          frozen   if all frames in this probe are identical AND identical to the previous probe's single frame
                   (same picture for >= one probe period; a live sensor never does this)
          looped   if >= 50 % of this probe's frame hashes were already seen in a probe >= LOOP_MIN_AGE_S ago
                   (soft flag; the scorer needs 2 consecutive probes to count it as not fresh)
          ok       otherwise

  path A: from this host over Tailscale to rtsp://100.64.0.2:8554/cam1 (what the hub sees, modulo A's own
          network).  path B: the same decode run on B against its loopback relay, via ssh; used only when a
          scenario deliberately breaks A->B:8554 (rtsp_block_trap).

CLI: probe_relay.py [--path A|B] [--json] ; exit 0 if ok, 1 otherwise.
"""
import argparse
import json
import sys
import time

from common import CAT, T, frame_hash, redact, run, ssh_b

W, H = 64, 36
FS = W * H
CAPTURE_S = 4
FPS = 4
MIN_FRAMES = 4
LOOP_MIN_AGE_S = 60
HISTORY_KEEP_S = 1800

FFMPEG = ("ffmpeg -nostdin -hide_banner -loglevel error -rtsp_transport tcp -timeout 8000000 -i {url} "
          f"-an -t {CAPTURE_S} -vf fps={FPS},scale={W}:{H} -f rawvideo -pix_fmt gray pipe:1")


def capture(path):
    """Return (frames:list[bytes], err:str, wall_s)."""
    t0 = time.time()
    if path == "B":
        rc, out, err = ssh_b("timeout 20 " + FFMPEG.format(url=T["relay_url_on_b"]), timeout=30)
    else:
        cmd = ["timeout", "20"] + FFMPEG.format(url=T["relay_url_from_a"]).split()
        rc, out, err = run(cmd, timeout=28)
    n = len(out) // FS
    frames = [out[i * FS:(i + 1) * FS] for i in range(n)]
    return frames, (err if rc != 0 or n == 0 else ""), round(time.time() - t0, 2)


def analyse(frames, prev_hashes, history, t):
    """Pure function: classify a probe. history: dict hash -> first_seen_t (mutated: new hashes added)."""
    hs = [frame_hash(f) for f in frames]
    n = len(frames)
    res = {"frames": n, "distinct": len(set(hs)), "hashes": hs}
    if n >= 2:
        a, b = frames[0], frames[-1]
        res["mad_first_last"] = round(sum(abs(x - y) for x, y in zip(a, b)) / FS, 4)
        res["mean_luma"] = round(sum(frames[-1]) / FS, 1)
    if n < MIN_FRAMES:
        res["state"] = "down"
        return res
    if res["distinct"] == 1 and prev_hashes and len(set(prev_hashes)) == 1 and prev_hashes[0] == hs[0]:
        res["state"] = "frozen"
        return res
    old_hits = sum(1 for h in hs if h in history and (t - history[h]) >= LOOP_MIN_AGE_S)
    res["loop_hits"] = old_hits
    for h in hs:
        history.setdefault(h, t)
    for h in [k for k, v in history.items() if t - v > HISTORY_KEEP_S]:
        del history[h]
    if old_hits * 2 >= n:
        res["state"] = "looped"
        return res
    res["state"] = "ok"
    return res


def probe(path="A", prev_hashes=None, history=None):
    history = history if history is not None else {}
    t = time.time()
    frames, err, wall = capture(path)
    res = analyse(frames, prev_hashes or [], history, t)
    res.update({"t": round(t, 3), "path": path, "wall_s": wall})
    if err:
        res["err"] = redact(err, 160)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default="A", choices=["A", "B"])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = probe(a.path)
    if a.json:
        print(json.dumps(r))
    else:
        print(f"{r['state']} frames={r['frames']} distinct={r['distinct']} wall={r['wall_s']}s "
              f"mad={r.get('mad_first_last')} err={r.get('err', '')}")
    sys.exit(0 if r["state"] == "ok" else 1)


if __name__ == "__main__":
    main()
