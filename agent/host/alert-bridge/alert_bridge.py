#!/usr/bin/env python3
"""alert-bridge: turn Gatus custom alerts into claude-caller inbox rows. Python 3, stdlib only.

Gatus (alerting.custom) POSTs JSON to /alert. TRIGGERED appends a "Notification" row for the session
"gatus:<group>_<name>", which claude-caller treats as something waiting for the owner (Telegram text after
2 min, phone call after 15 min unless the owner replies "ok"). RESOLVED appends a "SessionEnd" row for the
same session, which clears it. Rows are written exactly like claude-caller's inbox_hook.py: flock + O_APPEND,
file mode 600, directory mode 700, one json.dumps(..., ensure_ascii=False) line.

Listens on 0.0.0.0:8099 (compose network only). Inbox: $INBOX_FILE (default /inbox/events.jsonl).
Logs one line per alert request to stdout (never the request body); GET /health is not logged.
$BRIDGE_PORT overrides the port; it exists for the tests only.
"""
import fcntl
import json
import os
import re
import signal
import sys
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "0.0.0.0"
PORT = 8099
DEFAULT_INBOX = "/inbox/events.jsonl"
MAX_BODY = 16 * 1024
DRAIN_MAX = 1024 * 1024  # an oversize body is read and dropped (up to this much) so the client sees the 400
LIMITS = {"group": 64, "name": 64, "description": 300, "errors": 300}
STATUSES = ("TRIGGERED", "RESOLVED")
ACCOUNT = "homelab"


class BadRequest(Exception):
    pass


def clean(value, limit):
    """One line of printable text: whitespace becomes one space, control/format characters are dropped."""
    out = []
    for ch in value:
        if ch.isspace():
            out.append(" ")
        elif unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"):
            out.append(ch)
    return " ".join("".join(out).split())[:limit].rstrip()


def clean_id(value, limit):
    """group / name: clean(), then only [A-Za-z0-9_.-] (anything else becomes "-")."""
    return re.sub(r"[^A-Za-z0-9_.-]", "-", clean(value, limit))


def parse_alert(raw):
    """Validate and sanitize a request body. Returns (status, group, name, description, errors)."""
    try:
        # strict=False: Gatus pastes result errors into the body without escaping newlines or tabs
        data = json.loads(raw.decode("utf-8"), strict=False)
    except (ValueError, RecursionError):
        raise BadRequest("body is not valid JSON")
    if not isinstance(data, dict):
        raise BadRequest("body must be a JSON object")
    for key in ("group", "name", "status", "description", "errors"):
        if not isinstance(data.get(key), str):
            raise BadRequest(f"missing or non-string field: {key}")
    if data["status"] not in STATUSES:
        raise BadRequest("status must be TRIGGERED or RESOLVED")
    group = clean_id(data["group"], LIMITS["group"])
    name = clean_id(data["name"], LIMITS["name"])
    if not group or not name:
        raise BadRequest("group and name must not be empty")
    return (data["status"], group, name,
            clean(data["description"], LIMITS["description"]), clean(data["errors"], LIMITS["errors"]))


def build_row(status, group, name, description, errors, now=None):
    row = {
        "t": time.time() if now is None else now,
        "event": "Notification" if status == "TRIGGERED" else "SessionEnd",
        "session": f"gatus:{group}_{name}",
        "cwd": f"/homelab/{group}",
        "transcript": None,
        "account": ACCOUNT,
    }
    if status == "TRIGGERED":
        row["kind"] = "alert"
        message = f"{group}/{name} DOWN: {description}"
        if errors:
            message += " | " + errors
        row["message"] = message.rstrip()
    return row


def append_row(path, row):
    """Append one row the way inbox_hook.py does: O_APPEND, flock LOCK_EX, one line, mode 600 file / 700 dir."""
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()


def log(line):
    print(line, flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "alert-bridge"
    sys_version = ""
    timeout = 10  # seconds per socket read: a stalled client cannot hold a thread forever

    def log_message(self, fmt, *args):  # replaced by log() calls below; never echo request data
        pass

    def _reply(self, code, text):
        body = (text + "\n").encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except OSError:  # the client went away; nothing to do
            pass

    def _drain(self, length):
        """Read and drop an unwanted body (bounded) so closing the socket does not reset the client's read.
        length < 0 means the size is unknown (chunked): read what arrives within a short moment."""
        left = min(length, DRAIN_MAX) if length >= 0 else 65536
        try:
            if length < 0:
                self.connection.settimeout(0.2)
            while left > 0:
                chunk = self.rfile.read1(min(left, 65536)) if length < 0 else self.rfile.read(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def do_GET(self):
        if self.path == "/health":
            self._reply(200, "ok")
        else:
            self._reply(404, "not found")

    def do_POST(self):
        if self.path != "/alert":
            self._reply(404, "not found")
            return
        unread = 0  # bytes of request body we refuse to read: -1 unknown, >0 known
        try:
            if "Transfer-Encoding" in self.headers:
                unread = -1
                raise BadRequest("chunked bodies are not accepted; send Content-Length")
            header = self.headers.get("Content-Length", "")
            if not header.isascii() or not header.isdigit():
                raise BadRequest("Content-Length required")
            length = int(header)
            if length > MAX_BODY:
                unread = length
                raise BadRequest("body too large")
            try:
                raw = self.rfile.read(length) if length else b""
            except OSError:  # read timeout or reset
                raw = b""
            if len(raw) != length:
                raise BadRequest("body shorter than Content-Length")
            fields = parse_alert(raw)
            row = build_row(*fields)
        except BadRequest as e:
            log(f"reject 400 {e}")
            self._reply(400, f"bad request: {e}")
            if unread:
                self._drain(unread)
            return
        try:
            append_row(self.server.inbox_path, row)
        except Exception as e:  # disk full, permissions, ...: tell Gatus so it retries on its next check
            log(f"error 500 inbox write failed: {type(e).__name__}")
            self._reply(500, "inbox write failed")
            return
        status, group, name = fields[0], fields[1], fields[2]
        log(f"alert {status} {group}_{name}")
        self._reply(200, "ok")


def make_server(host=HOST, port=PORT, inbox_path=None):
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.inbox_path = inbox_path or os.environ.get("INBOX_FILE") or DEFAULT_INBOX
    return server


def main():
    server = make_server(port=int(os.environ.get("BRIDGE_PORT") or PORT))  # BRIDGE_PORT: tests only

    def stop(signum, frame):
        # shutdown() waits for serve_forever() to return, so it must not run on the thread that serves
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log(f"alert-bridge listening on {HOST}:{server.server_address[1]}, inbox {server.inbox_path}")
    try:
        server.serve_forever()
    finally:
        server.server_close()
    log("alert-bridge stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
