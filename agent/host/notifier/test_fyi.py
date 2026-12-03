"""Tests for fyi_queue (stdlib only; never imports claude_caller or Telethon).
Run from the repo root: python3 -m unittest -v host/notifier/test_fyi.py"""
import asyncio
import fcntl
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fyi_queue as fq  # noqa: E402

DAY = 24 * 3600
log = logging.getLogger("test-fyi")
log.addHandler(logging.NullHandler())


def line(text, t=1000):
    return json.dumps({"t": t, "text": text}).encode() + b"\n"


class TmpDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.fyi = self.dir / "fyi.jsonl"
        self.state_file = self.dir / "fyi.offset"

    def append(self, data: bytes):
        with open(self.fyi, "ab") as f:
            f.write(data)


class ReadNewLines(TmpDirCase):
    def test_new_lines_returned_with_correct_offset(self):
        a, b = line("first"), line("second")
        self.append(a + b)
        r = fq.read_new_lines(self.fyi, 0)
        self.assertEqual([i.text for i in r.items], ["first", "second"])
        self.assertEqual(r.new_offset, len(a) + len(b))
        self.assertEqual([(i.start, i.end) for i in r.items], [(0, len(a)), (len(a), len(a) + len(b))])
        self.assertEqual(r.invalid, [])
        self.assertFalse(r.reset)
        # nothing new from the returned offset ...
        self.assertEqual(fq.read_new_lines(self.fyi, r.new_offset, r.ino).items, [])
        # ... and only the appended line afterwards
        self.append(line("third"))
        r2 = fq.read_new_lines(self.fyi, r.new_offset, r.ino)
        self.assertEqual([i.text for i in r2.items], ["third"])
        self.assertEqual(r2.new_offset, self.fyi.stat().st_size)

    def test_missing_file_is_empty_and_keeps_offset(self):
        r = fq.read_new_lines(self.dir / "nope.jsonl", 42, 7)
        self.assertEqual((r.items, r.new_offset, r.reset, r.ino), ([], 42, False, 7))

    def test_partial_last_line_is_held_back(self):
        a = line("whole")
        part = line("half done")[:-5]  # no newline, cut mid-JSON
        self.append(a + part)
        r = fq.read_new_lines(self.fyi, 0)
        self.assertEqual([i.text for i in r.items], ["whole"])
        self.assertEqual(r.new_offset, len(a))  # stops before the partial line
        self.assertEqual(r.invalid, [])  # not counted as invalid either
        # the writer finishes the line: now it is delivered, exactly once
        self.append(line("half done")[-5:])
        r2 = fq.read_new_lines(self.fyi, r.new_offset, r.ino)
        self.assertEqual([i.text for i in r2.items], ["half done"])
        self.assertEqual(r2.new_offset, self.fyi.stat().st_size)

    def test_complete_json_without_newline_is_still_held_back(self):
        self.append(line("no newline yet")[:-1])
        r = fq.read_new_lines(self.fyi, 0)
        self.assertEqual((r.items, r.new_offset), ([], 0))

    def test_invalid_lines_are_skipped_and_offset_moves_past_them(self):
        bad = [b"not json at all\n", b'{"t": 1, "text": \n', b"[1, 2, 3]\n", b'"just a string"\n',
               b'{"t": 1}\n', b'{"t": 1, "text": 5}\n', b'{"t": 1, "text": "  \\n\\u0007 "}\n',
               b"\xff\xfe\x00 bad utf8\n"]
        good1, good2 = line("before"), line("after")
        self.append(good1 + b"".join(bad[:4]) + b"\n   \n" + b"".join(bad[4:]) + good2)
        r = fq.read_new_lines(self.fyi, 0)
        self.assertEqual([i.text for i in r.items], ["before", "after"])
        self.assertEqual(len(r.invalid), len(bad))  # blank lines are ignored, not counted
        self.assertEqual(r.invalid[0], len(good1))
        self.assertEqual(r.new_offset, self.fyi.stat().st_size)

    def test_overlong_line_is_skipped(self):
        self.append(b'{"t": 1, "text": "' + b"x" * (fq.MAX_LINE + 10) + b'"}\n' + line("ok"))
        r = fq.read_new_lines(self.fyi, 0)
        self.assertEqual([i.text for i in r.items], ["ok"])
        self.assertEqual(len(r.invalid), 1)

    def test_endless_line_without_newline_does_not_block_the_queue(self):
        self.append(b"x" * 5000)
        r = fq.read_new_lines(self.fyi, 0, max_bytes=1000)
        self.assertEqual((r.items, r.new_offset, r.invalid), ([], 1000, [0]))

    def test_large_backlog_is_read_in_chunks_on_line_boundaries(self):
        one = line("a")
        self.append(one * 50)
        r = fq.read_new_lines(self.fyi, 0, max_bytes=len(one) * 10 + 3)
        self.assertEqual(len(r.items), 10)
        self.assertEqual(r.new_offset, len(one) * 10)

    def test_truncated_file_resets_offset(self):
        self.append(line("old one") + line("old two"))
        r = fq.read_new_lines(self.fyi, 0)
        self.fyi.write_bytes(line("new"))  # truncated, shorter than the stored offset
        r2 = fq.read_new_lines(self.fyi, r.new_offset, r.ino)
        self.assertTrue(r2.reset)
        self.assertEqual([i.text for i in r2.items], ["new"])
        self.assertEqual(r2.new_offset, self.fyi.stat().st_size)

    def test_replaced_file_resets_offset_even_if_longer(self):
        self.append(line("old"))
        r = fq.read_new_lines(self.fyi, 0)
        os.rename(self.fyi, self.dir / "fyi.jsonl.1")  # rotated
        self.append(line("brand new first") + line("brand new second") + line("brand new third"))
        r2 = fq.read_new_lines(self.fyi, r.new_offset, r.ino)
        self.assertTrue(r2.reset)
        self.assertEqual(len(r2.items), 3)

    def test_waits_for_writer_lock_then_reads(self):
        self.append(line("x"))
        with open(self.fyi, "ab") as w:
            fcntl.flock(w, fcntl.LOCK_EX)  # a writer in the middle of an append
            with self.assertRaises(TimeoutError):
                fq.read_new_lines(self.fyi, 0, lock_timeout=0.2)
            fcntl.flock(w, fcntl.LOCK_UN)
        self.assertEqual(len(fq.read_new_lines(self.fyi, 0, lock_timeout=0.2).items), 1)

    def test_readers_do_not_block_each_other_or_a_following_writer(self):
        self.append(line("x"))
        fq.read_new_lines(self.fyi, 0)
        with open(self.fyi, "ab") as w:  # the reader released its lock when it returned
            fcntl.flock(w, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Sanitize(unittest.TestCase):
    def test_strips_control_chars_and_turns_newlines_into_spaces(self):
        self.assertEqual(fq.sanitize("a\nb\r\nc\x00d\x07e\x1b[31mf\x7fg\tz"), "a b cde[31mfgz")

    def test_strips_format_chars_and_lone_surrogates(self):
        self.assertEqual(fq.sanitize("a‮b​c\ud800d"), "abcd")
        fq.sanitize("\ud800").encode("utf-8")  # whatever is left can be encoded for Telegram

    def test_keeps_normal_unicode_and_trims(self):
        self.assertEqual(fq.sanitize("  disk 91% — ไทย \U0001f6a8  "), "disk 91% — ไทย \U0001f6a8")

    def test_caps_at_400_characters(self):
        out = fq.sanitize("x" * 1000)
        self.assertEqual(len(out), 400)
        self.assertEqual(len(fq.sanitize("y" * 400)), 400)
        self.assertEqual(len(fq.sanitize("ก" * 401)), 400)  # characters, not bytes
        self.assertEqual(len(fq.sanitize("\x00" * 50 + "z" * 500)), 400)  # cap applies after stripping

    def test_non_strings_and_empty_give_empty(self):
        for v in (None, 5, 1.5, ["a"], {"a": 1}, True, "", "  \n\x00 "):
            self.assertEqual(fq.sanitize(v), "", repr(v))


class RateLimit(unittest.TestCase):
    def fill(self, n, t0=1_000_000.0, step=1.0):
        sent = []
        for i in range(n):
            self.assertTrue(fq.rate_allows(sent, t0 + i * step), f"send {i + 1} should be allowed")
            sent = fq.rate_record(sent, t0 + i * step)
        return sent

    def test_allows_20_then_blocks_within_24h(self):
        t0 = 1_000_000.0
        sent = self.fill(20, t0)
        self.assertEqual(len(sent), 20)
        self.assertFalse(fq.rate_allows(sent, t0 + 20))
        self.assertFalse(fq.rate_allows(sent, t0 + DAY - 100))  # 23 h 58 m later
        self.assertFalse(fq.rate_allows(sent, t0 + DAY - 1))  # the oldest send is still inside the window
        self.assertTrue(fq.rate_allows(sent, t0 + DAY))  # the oldest has just aged out: 19 count, one slot free

    def test_allows_again_after_the_window(self):
        t0 = 1_000_000.0
        sent = self.fill(20, t0)
        self.assertTrue(fq.rate_allows(sent, t0 + DAY + 100))
        self.assertEqual(fq.rate_prune(sent, t0 + DAY + 100), [])

    def test_window_is_rolling_not_a_daily_reset(self):
        t0 = 1_000_000.0
        sent = []
        for t in [t0] * 10 + [t0 + 12 * 3600] * 10:  # 10 early, 10 half a day later
            sent = fq.rate_record(sent, t)
        self.assertFalse(fq.rate_allows(sent, t0 + 13 * 3600))
        self.assertTrue(fq.rate_allows(sent, t0 + DAY))  # the early 10 expired, 10 remain
        sent2 = fq.rate_prune(sent, t0 + DAY)
        self.assertEqual(len(sent2), 10)

    def test_future_timestamps_from_a_clock_step_back_are_forgotten(self):
        sent = [5_000_000.0] * 20
        self.assertTrue(fq.rate_allows(sent, 1_000_000.0))
        self.assertFalse(fq.rate_allows([1_000_100.0] * 20, 1_000_000.0))  # small skew still counts

    def test_custom_limit(self):
        sent = [1.0, 2.0]
        self.assertFalse(fq.rate_allows(sent, 3.0, limit=2))
        self.assertTrue(fq.rate_allows(sent, 3.0, limit=3))


class StateFile(TmpDirCase):
    def test_roundtrip_and_no_rewrite_when_unchanged(self):
        st = fq.State(offset=123, ino=77, sent=[1.5, 2.5])
        fq.save_state(self.state_file, st)
        self.assertEqual(oct(self.state_file.stat().st_mode & 0o777), "0o600")
        back = fq.load_state(self.state_file, log)
        self.assertEqual((back.offset, back.ino, back.sent), (123, 77, [1.5, 2.5]))
        mtime = self.state_file.stat().st_mtime_ns
        fq.commit(back, self.state_file, log)  # unchanged: no write
        self.assertEqual(self.state_file.stat().st_mtime_ns, mtime)
        back.offset = 200
        fq.commit(back, self.state_file, log)
        self.assertEqual(fq.load_state(self.state_file, log).offset, 200)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["fyi.offset"])  # no temp file left

    def test_missing_bare_int_and_garbage(self):
        self.assertEqual(fq.load_state(self.state_file, log), fq.State())
        self.state_file.write_text("4096\n")
        self.assertEqual(fq.load_state(self.state_file, log).offset, 4096)
        for bad in ("", "garbage", "[1]", '{"offset": -5}', '{"offset": "x"}', '{"offset": 1, "sent": ["a"]}',
                    '{"offset": true}'):
            self.state_file.write_text(bad)
            self.assertEqual(fq.load_state(self.state_file, log), fq.State(), bad)


class RunRound(TmpDirCase):
    def run_round(self, state, send, now=lambda: 1_000_000.0, **kw):
        return asyncio.run(fq.run_round(send, state, self.fyi, self.state_file, now=now, log=log, **kw))

    def test_sends_each_new_line_once_and_persists_offset(self):
        self.append(line("one") + line("two"))
        got = []

        async def send(text):
            got.append(text)

        st = fq.State()
        self.assertEqual(self.run_round(st, send), 2)
        self.assertEqual(got, ["one", "two"])
        self.assertEqual(st.offset, self.fyi.stat().st_size)
        self.assertEqual(self.run_round(st, send), 0)  # nothing new
        self.append(line("three"))
        self.assertEqual(self.run_round(st, send), 1)
        self.assertEqual(got, ["one", "two", "three"])
        # a restart picks up from the persisted state, no repeats
        st2 = fq.load_state(self.state_file, log)
        self.assertEqual(self.run_round(st2, send), 0)
        self.assertEqual(len(got), 3)
        self.assertEqual(len(st2.sent), 3)

    def test_failed_send_keeps_the_offset_and_retries_next_round(self):
        a = line("a")
        self.append(a + line("b") + line("c"))
        got, fail = [], {"on": True}

        async def send(text):
            if text == "b" and fail["on"]:
                raise ConnectionError("network down")
            got.append(text)

        st = fq.State()
        self.assertEqual(self.run_round(st, send), 1)  # a goes, b fails, c is not attempted
        self.assertEqual(got, ["a"])
        self.assertEqual(st.offset, len(a))
        self.assertEqual(fq.load_state(self.state_file, log).offset, len(a))
        self.assertEqual(len(st.sent), 1)  # a failed send does not use up the daily budget
        fail["on"] = False
        self.assertEqual(self.run_round(st, send), 2)
        self.assertEqual(got, ["a", "b", "c"])

    def test_invalid_lines_before_a_failing_one_are_not_retried(self):
        bad = b"garbage\n"
        self.append(bad + line("x"))

        async def send(text):
            raise OSError("boom")

        st = fq.State()
        self.run_round(st, send)
        self.assertEqual(st.offset, len(bad))  # parked at the failing line, past the junk before it

    def test_rate_limit_skips_excess_but_still_advances(self):
        self.append(b"".join(line(f"msg {i}") for i in range(25)))
        got = []

        async def send(text):
            got.append(text)

        st = fq.State()
        self.assertEqual(self.run_round(st, send), 20)
        self.assertEqual(len(got), 20)
        self.assertEqual(st.offset, self.fyi.stat().st_size)  # the 5 excess lines are gone, not queued
        self.append(line("late"))
        self.assertEqual(self.run_round(st, send, now=lambda: 1_000_000.0 + 60), 0)  # still inside 24 h
        self.assertEqual(st.offset, self.fyi.stat().st_size)
        self.append(line("next day"))
        self.assertEqual(self.run_round(st, send, now=lambda: 1_000_000.0 + DAY + 1), 1)
        self.assertEqual(got[-1], "next day")

    def test_truncation_restarts_from_zero(self):
        self.append(line("old") + line("older"))
        got = []

        async def send(text):
            got.append(text)

        st = fq.State()
        self.run_round(st, send)
        self.fyi.write_bytes(line("n"))
        self.run_round(st, send)
        self.assertEqual(got, ["old", "older", "n"])

    def test_missing_file_is_quiet(self):
        async def send(text):
            raise AssertionError("nothing to send")

        st = fq.State(offset=10)
        self.assertEqual(self.run_round(st, send), 0)
        self.assertEqual(st.offset, 10)

    def test_texts_are_sanitized_before_sending(self):
        self.append(line("line1\nline2\x00\x1b!" + "z" * 600))
        got = []

        async def send(text):
            got.append(text)

        self.run_round(fq.State(), send)
        self.assertEqual(len(got[0]), 400)
        self.assertTrue(got[0].startswith("line1 line2!zzz"))


if __name__ == "__main__":
    unittest.main()
