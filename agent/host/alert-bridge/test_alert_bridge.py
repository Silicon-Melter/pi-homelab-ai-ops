"""Tests for alert_bridge.py. Stdlib only: python3 -m unittest -v host/alert-bridge/test_alert_bridge.py"""
import http.client
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import alert_bridge  # noqa: E402

GOOD = {"group": "edge", "name": "cam1", "status": "TRIGGERED",
        "description": "Camera feed (cam1) bad, or B stopped reporting", "errors": "no-h264"}


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.inbox_dir = os.path.join(self.tmp.name, "inbox")  # does not exist yet: the bridge must create it
        self.inbox = os.path.join(self.inbox_dir, "events.jsonl")
        patcher = mock.patch.dict(os.environ, {"INBOX_FILE": self.inbox})
        patcher.start()
        self.addCleanup(patcher.stop)
        quiet = mock.patch.object(alert_bridge, "log")  # keep the per-request log lines out of the test output
        self.log = quiet.start()
        self.addCleanup(quiet.stop)
        self.server = alert_bridge.make_server("127.0.0.1", 0)  # port 0: any free port; inbox from INBOX_FILE
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read().decode()
        finally:
            conn.close()

    def post(self, payload):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.request("POST", "/alert", raw, {"Content-Type": "application/json"})

    def rows(self):
        if not os.path.exists(self.inbox):
            return []
        with open(self.inbox, encoding="utf-8") as f:
            return [json.loads(line) for line in f.read().splitlines()]


class TestEndpoints(BridgeCase):
    def test_health(self):
        status, body = self.request("GET", "/health")
        self.assertEqual((status, body.strip()), (200, "ok"))

    def test_unknown_paths(self):
        self.assertEqual(self.request("GET", "/alert")[0], 404)
        self.assertEqual(self.request("GET", "/nope")[0], 404)
        self.assertEqual(self.request("POST", "/health", b"{}")[0], 404)
        self.assertEqual(self.rows(), [])


class TestRows(BridgeCase):
    def test_triggered_writes_exact_notification_row(self):
        before = time.time()
        status, _ = self.post(GOOD)
        after = time.time()
        self.assertEqual(status, 200)
        (row,) = self.rows()
        t = row.pop("t")
        self.assertTrue(before <= t <= after)
        self.assertEqual(row, {
            "event": "Notification",
            "session": "gatus:edge_cam1",
            "cwd": "/homelab/edge",
            "transcript": None,
            "account": "homelab",
            "kind": "alert",
            "message": "edge/cam1 DOWN: Camera feed (cam1) bad, or B stopped reporting | no-h264",
        })

    def test_row_key_order_matches_inbox_hook(self):
        self.post(GOOD)
        with open(self.inbox, encoding="utf-8") as f:
            keys = list(json.loads(f.readline()).keys())
        self.assertEqual(keys, ["t", "event", "session", "cwd", "transcript", "account", "kind", "message"])

    def test_triggered_without_errors_has_no_separator(self):
        self.post({**GOOD, "errors": ""})
        (row,) = self.rows()
        self.assertEqual(row["message"], "edge/cam1 DOWN: Camera feed (cam1) bad, or B stopped reporting")

    def test_resolved_writes_session_end_for_same_session(self):
        self.post(GOOD)
        status, _ = self.post({**GOOD, "status": "RESOLVED", "errors": ""})
        self.assertEqual(status, 200)
        first, second = self.rows()
        self.assertEqual(first["event"], "Notification")
        row = dict(second)
        t = row.pop("t")
        self.assertGreaterEqual(t, first["t"])
        self.assertEqual(row, {
            "event": "SessionEnd",
            "session": "gatus:edge_cam1",
            "cwd": "/homelab/edge",
            "transcript": None,
            "account": "homelab",
        })
        self.assertEqual(first["session"], second["session"])

    def test_non_ascii_is_written_as_is(self):
        self.post({**GOOD, "description": "camera ไม่ทำงาน"})
        with open(self.inbox, "rb") as f:
            self.assertIn("ไม่".encode(), f.read())  # ensure_ascii=False


class TestRejects(BridgeCase):
    def assert_400(self, payload):
        status, _ = self.post(payload)
        self.assertEqual(status, 400)
        self.assertEqual(self.rows(), [])

    def test_bad_json(self):
        self.assert_400(b"this is not json")
        self.assert_400(b"")
        self.assert_400(b'{"group": "edge", ')
        self.assert_400(b"\xff\xfe\x00")

    def test_not_an_object(self):
        self.assert_400(b'["edge", "cam1"]')
        self.assert_400(b'"TRIGGERED"')
        self.assert_400(b"null")

    def test_deeply_nested_json_does_not_crash(self):
        self.assert_400(b"[" * 8000)
        self.assertEqual(self.request("GET", "/health")[0], 200)

    def test_missing_field(self):
        for key in GOOD:
            with self.subTest(missing=key):
                self.assert_400({k: v for k, v in GOOD.items() if k != key})

    def test_non_string_field(self):
        for key in GOOD:
            with self.subTest(field=key):
                self.assert_400({**GOOD, key: 5})
                self.assert_400({**GOOD, key: None})

    def test_unknown_status(self):
        for status in ("triggered", "FIRING", "", "TRIGGERED "):
            with self.subTest(status=status):
                self.assert_400({**GOOD, "status": status})

    def test_empty_group_or_name(self):
        self.assert_400({**GOOD, "group": ""})
        self.assert_400({**GOOD, "name": "\x00\n"})

    def test_oversize_body(self):
        status, _ = self.post({**GOOD, "description": "x" * (16 * 1024)})
        self.assertEqual(status, 400)
        self.assertEqual(self.rows(), [])

    def test_body_just_under_limit_is_accepted(self):
        pad = 16 * 1024 - len(json.dumps({**GOOD, "description": ""}))
        status, _ = self.post({**GOOD, "description": "x" * (pad - 10)})
        self.assertEqual(status, 200)

    def test_missing_content_length(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/alert")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()

    def test_chunked_body(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/alert", body=iter([json.dumps(GOOD).encode()]), encode_chunked=True)
        self.assertEqual(conn.getresponse().status, 400)
        conn.close()
        self.assertEqual(self.rows(), [])

    def test_truncated_body_and_server_survives(self):
        self.server.RequestHandlerClass.timeout = 1  # do not wait 10 s in a test
        self.addCleanup(setattr, self.server.RequestHandlerClass, "timeout", 10)
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.sendall(b"POST /alert HTTP/1.1\r\nHost: x\r\nContent-Length: 500\r\n\r\n{\"group\"")
        data = s.recv(4096)
        s.close()
        self.assertTrue(data.startswith(b"HTTP/1.0 400"), data)
        self.assertEqual(self.request("GET", "/health")[0], 200)


class TestSanitizing(BridgeCase):
    def test_control_characters_and_newlines_are_stripped(self):
        self.post({**GOOD,
                   "description": "line1\nline2\r\n\tindented\x00\x07\x1b[31mred\x7f ‮evil​",
                   "errors": "a\x00b\nc\x85d"})
        (row,) = self.rows()
        self.assertEqual(row["message"], "edge/cam1 DOWN: line1 line2 indented[31mred evil | ab c d")
        for ch in row["message"]:
            self.assertTrue(ch == " " or ch.isprintable(), repr(ch))
        with open(self.inbox, encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 1)  # still exactly one line in the file

    def test_raw_newline_inside_a_json_string_is_tolerated(self):
        # Gatus pastes [RESULT_ERRORS] into the body unescaped, so a raw newline can arrive inside a JSON string
        body = b'{"group":"edge","name":"cam1","status":"TRIGGERED","description":"d","errors":"one\ntwo\tthree"}'
        self.assertEqual(self.post(body)[0], 200)
        self.assertEqual(self.rows()[0]["message"], "edge/cam1 DOWN: d | one two three")

    def test_whitespace_is_collapsed(self):
        self.post({**GOOD, "description": "  lots   of \t\t space  ", "errors": "   "})
        self.assertEqual(self.rows()[0]["message"], "edge/cam1 DOWN: lots of space")

    def test_lengths_are_capped(self):
        self.post({**GOOD, "group": "g" * 100, "name": "n" * 100, "description": "d" * 500, "errors": "e" * 500})
        (row,) = self.rows()
        self.assertEqual(row["session"], "gatus:" + "g" * 64 + "_" + "n" * 64)
        self.assertEqual(row["cwd"], "/homelab/" + "g" * 64)
        self.assertEqual(row["message"], "g" * 64 + "/" + "n" * 64 + " DOWN: " + "d" * 300 + " | " + "e" * 300)

    def test_group_and_name_are_restricted(self):
        self.post({**GOOD, "group": "my group/../x", "name": "café:cam\n1;rm -rf"})
        (row,) = self.rows()
        self.assertEqual(row["session"], "gatus:my-group-..-x_caf--cam-1-rm--rf")
        self.assertEqual(row["cwd"], "/homelab/my-group-..-x")
        self.assertTrue(row["message"].startswith("my-group-..-x/caf--cam-1-rm--rf DOWN: "))

    def test_allowed_characters_pass_through(self):
        self.post({**GOOD, "group": "Edge_1.a-b", "name": "Cam.1_x-y"})
        self.assertEqual(self.rows()[0]["session"], "gatus:Edge_1.a-b_Cam.1_x-y")

    def test_lone_surrogate_does_not_crash(self):
        status, _ = self.post(b'{"group":"edge","name":"cam1","status":"TRIGGERED","description":"a\\ud800b","errors":""}')
        self.assertEqual(status, 200)
        self.assertEqual(self.rows()[0]["message"], "edge/cam1 DOWN: ab")


class TestFiles(BridgeCase):
    def test_created_with_modes_700_and_600(self):
        self.assertFalse(os.path.exists(self.inbox_dir))
        self.post(GOOD)
        self.assertEqual(oct(mode(self.inbox_dir)), oct(0o700))
        self.assertEqual(oct(mode(self.inbox)), oct(0o600))

    def test_appends_to_existing_file_without_changing_mode(self):
        os.makedirs(self.inbox_dir, mode=0o700)
        with open(self.inbox, "w", encoding="utf-8") as f:
            f.write(json.dumps({"t": 1.0, "event": "Stop", "session": "other"}) + "\n")
        os.chmod(self.inbox, 0o600)
        self.post(GOOD)
        rows = self.rows()
        self.assertEqual([r["session"] for r in rows], ["other", "gatus:edge_cam1"])
        self.assertEqual(oct(mode(self.inbox)), oct(0o600))

    def test_unwritable_inbox_returns_500_and_survives(self):
        os.makedirs(self.inbox_dir, mode=0o700)
        os.mkdir(self.inbox)  # a directory where the file should be: open() fails
        self.assertEqual(self.post(GOOD)[0], 500)
        self.assertEqual(self.request("GET", "/health")[0], 200)

    def test_20_concurrent_posts_make_20_valid_lines(self):
        results = []

        def one(i):
            results.append(self.post({**GOOD, "name": f"cam{i}", "description": f"concurrent {i} " + "x" * 200}))

        threads = [threading.Thread(target=one, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual([s for s, _ in results], [200] * 20)
        with open(self.inbox, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 20)
        sessions = {json.loads(line)["session"] for line in lines}  # every line parses on its own
        self.assertEqual(sessions, {f"gatus:edge_cam{i}" for i in range(20)})


class TestProcess(unittest.TestCase):
    """Run the script itself: logging to stdout and a clean exit on SIGTERM."""

    def test_logs_one_line_without_body_and_exits_on_sigterm(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]  # a free port (the probe socket is closed before the script binds it)
        with tempfile.TemporaryDirectory() as tmp:
            inbox = os.path.join(tmp, "inbox", "events.jsonl")
            env = {**os.environ, "INBOX_FILE": inbox, "BRIDGE_PORT": str(port)}
            proc = subprocess.Popen([sys.executable, os.path.join(HERE, "alert_bridge.py")], env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(100):
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                        conn.request("GET", "/health")
                        if conn.getresponse().status == 200:
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    self.fail("server did not start")
                body = json.dumps({**GOOD, "description": "SECRET-DESCRIPTION", "errors": "SECRET-ERRORS"})
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/alert", body)
                self.assertEqual(conn.getresponse().status, 200)
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/alert", "garbage")
                self.assertEqual(conn.getresponse().status, 400)
                proc.send_signal(signal.SIGTERM)
                out, err = proc.communicate(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
            self.assertEqual(proc.returncode, 0, err)
            self.assertIn("alert TRIGGERED edge_cam1\n", out)
            self.assertIn("reject 400", out)
            self.assertNotIn("SECRET", out + err)
            self.assertNotIn("Traceback", err)
            self.assertTrue(os.path.exists(inbox))


if __name__ == "__main__":
    unittest.main()
