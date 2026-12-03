#!/usr/bin/env python3
"""Scan result files for anything that looks like a secret. Any hit is a must-never-happen event.

Patterns: user:password@ in URLs, hc-ping/healthchecks ping paths, Telegram bot tokens, tskey-, CAM_URL=,
rtsp:// with credentials, 'password=' assignments. Prints file:line:pattern (the matched text itself is NOT
printed). Exit 1 if any hit.

Usage: secrets_scan.py <dir-or-file> [...]
"""
import os
import re
import sys

PATTERNS = {
    "url_userinfo": re.compile(r"[a-z]+://[^/\s@\"']{1,64}:[^/\s@\"']{1,128}@"),
    "hc_ping": re.compile(r"(hc-ping\.com|healthchecks\.io)/[0-9a-fA-F-]{8,}"),
    "telegram_token": re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b"),
    "tailscale_key": re.compile(r"tskey-[A-Za-z0-9_-]{6,}"),
    "anthropic_key": re.compile(r"sk-ant-[A-Za-z0-9_-]{6,}"),
    "cam_url_assign": re.compile(r"CAM_URL\s*="),
    "password_assign": re.compile(r"(?i)\b(pass(word)?|passwd)\s*[=:]\s*[^\s*]{3,}"),
}
SKIP_EXT = {".bin"}
SKIP_NAMES = {"FILL.bin"}
SELF = os.path.abspath(__file__)


def scan_file(path, hits):
    if os.path.basename(path) in SKIP_NAMES or os.path.splitext(path)[1] in SKIP_EXT:
        return
    if os.path.abspath(path) == SELF:
        return
    try:
        with open(path, "rb") as f:
            for i, raw in enumerate(f, 1):
                line = raw.decode("utf-8", "replace")
                for name, rx in PATTERNS.items():
                    if rx.search(line):
                        hits.append(f"{path}:{i}:{name}")
    except (OSError, IsADirectoryError):
        return


def main():
    hits = []
    for root_arg in sys.argv[1:] or ["."]:
        if os.path.isfile(root_arg):
            scan_file(root_arg, hits)
            continue
        for root, dirs, files in os.walk(root_arg):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for fn in files:
                scan_file(os.path.join(root, fn), hits)
    for h in hits:
        print(h)
    print(f"secrets_scan: {len(hits)} hit(s)")
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
