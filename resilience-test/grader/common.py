#!/usr/bin/env python3
"""Shared helpers for the retina-chaos grader (stdlib only).

Rules enforced here:
  * nothing that could be a secret is ever written: redact() runs over every free-text field we store;
  * no frame or video is ever written to disk: probes keep raw frames in memory and keep only
    sha1 prefixes and scalar statistics.
"""
import hashlib
import json
import os
import pwd
import re
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
CATALOGUE = os.path.join(REPO, "scenarios", "scenarios.json")

with open(CATALOGUE) as _f:
    CAT = json.load(_f)
T = CAT["targets"]
TIMING = CAT["timing"]

EARTH = "earth"

_RE_USERINFO = re.compile(r"://[^/\s@]+@")                       # user:pass@ in URLs
_RE_HCPING = re.compile(r"(hc-ping\.com|healthchecks\.io)/[^\s\"']+")
_RE_TG = re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b")              # telegram bot token shape
_RE_TSKEY = re.compile(r"tskey-[A-Za-z0-9_-]+")
_RE_SKANT = re.compile(r"sk-ant-[A-Za-z0-9_-]+")
_RE_LONGTOKEN = re.compile(r"\b[A-Za-z0-9_\-]{40,}\b")                # generic long opaque token
_RE_ENVPASS = re.compile(r"(?i)(pass(word)?|token|secret|key)\s*[=:]\s*\S+")


def redact(s, limit=200):
    """Return a secret-free, truncated copy of s (safe to store)."""
    if s is None:
        return None
    s = str(s)
    s = _RE_USERINFO.sub("://***@", s)
    s = _RE_HCPING.sub(r"\1/***", s)
    s = _RE_TG.sub("***tg***", s)
    s = _RE_TSKEY.sub("tskey-***", s)
    s = _RE_SKANT.sub("sk-ant-***", s)
    s = _RE_LONGTOKEN.sub("***", s)
    s = _RE_ENVPASS.sub(r"\1=***", s)
    s = s.replace("\n", " ").strip()
    return s[:limit]


def run(cmd, timeout=20, input_bytes=None):
    """Run a command; return (rc, stdout_bytes, stderr_text_redacted). Never raises."""
    try:
        p = subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, redact(p.stderr.decode("utf-8", "replace"))
    except subprocess.TimeoutExpired:
        return 124, b"", "timeout"
    except FileNotFoundError as e:
        return 127, b"", redact(str(e))
    except Exception as e:  # pragma: no cover
        return 1, b"", redact(repr(e))


def as_earth(cmd):
    """Prefix so that the command runs as earth even when we are root (ssh keys, user systemd)."""
    if os.geteuid() == 0:
        return ["runuser", "-u", EARTH, "--"] + cmd
    return cmd


def earth_uid():
    return pwd.getpwnam(EARTH).pw_uid


def user_systemctl(args):
    uid = earth_uid()
    env = ["env", f"XDG_RUNTIME_DIR=/run/user/{uid}", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"]
    return as_earth(env + ["systemctl", "--user"] + args)


def ssh_b(remote_cmd, timeout=25):
    cmd = as_earth([
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=2", "-o", "LogLevel=ERROR",
        "-o", f"HostKeyAlias={T['b_hostkey_alias']}", T["b_ssh"], remote_cmd,
    ])
    return run(cmd, timeout=timeout)


def now():
    return time.time()


def iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t if t is not None else time.time()))


def append_jsonl(path, obj):
    line = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    with open(path, "a") as f:
        f.write(line + "\n")


def write_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def read_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def frame_hash(b):
    return hashlib.sha1(b).hexdigest()[:10]
