"""fyi_queue: the logic behind homelab_caller's FYI queue, with no Telethon and no claude_caller import.

Other programs append JSON lines {"t": <unix>, "text": "<=400 chars>"} to inbox/fyi.jsonl (under
fcntl.flock(LOCK_EX)); homelab_caller sends each new line as an immediate Telegram text and never calls.
This module holds the parts that can be tested on their own: reading new complete lines from a byte offset,
sanitizing the text, the rolling 24 h rate limit, the persisted state, and one delivery round that takes the
sender as a plain coroutine function.

State file (JSON, written atomically): {"offset": <bytes>, "ino": <inode>, "sent": [<unix>, ...]}.
The offset advances only after a successful send (or when a line is skipped for good: invalid, or over the limit).
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, NamedTuple

MAX_TEXT = 400           # characters sent per FYI
MAX_PER_DAY = 20         # sends per rolling window
WINDOW_S = 24 * 3600
CLOCK_SKEW_S = 300       # a recorded send further in the future than this means the clock stepped back: forget it
MAX_READ = 256 * 1024    # bytes read per round; a flood is worked off over several rounds
MAX_LINE = 16 * 1024     # a longer line is not one of ours: skipped
LOCK_TIMEOUT_S = 3.0

_log = logging.getLogger("claude-caller")


class Item(NamedTuple):
    start: int   # byte offset where the line begins
    end: int     # byte offset just after its newline
    text: str    # sanitized text, non-empty


class ReadResult(NamedTuple):
    items: list[Item]        # valid lines, in order
    new_offset: int          # just after the last complete line (valid or not)
    invalid: list[int]       # start offsets of lines skipped as unusable (their content is never kept)
    reset: bool              # the file shrank or was replaced, so reading restarted at 0
    ino: int | None          # inode of the file read (None if it does not exist)


# ---- sanitize / parse ----------------------------------------------------------------------------

def sanitize(text, cap: int = MAX_TEXT) -> str:
    """str only (anything else gives ""); newline -> space; other control, format and surrogate characters
    are dropped; trimmed; at most `cap` characters."""
    if not isinstance(text, str):
        return ""
    out = []
    for ch in text:
        if ch in "\n  ":
            out.append(" ")
        elif unicodedata.category(ch) not in ("Cc", "Cf", "Cs"):
            out.append(ch)
    return "".join(out).strip()[:cap].rstrip()


def parse_line(raw: bytes) -> str | None:
    """Sanitized text of one JSON line, or None if the line is not usable."""
    if len(raw) > MAX_LINE:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(obj, dict):
        return None
    return sanitize(obj.get("text")) or None


# ---- reading ---------------------------------------------------------------------------------------

def _lock_shared(f, timeout: float) -> None:
    """Shared flock: waits for a writer holding LOCK_EX, never blocks forever."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError("FYI file is locked by a writer") from None
            time.sleep(0.05)


def read_new_lines(path, offset: int, ino: int | None = None, max_bytes: int = MAX_READ,
                   lock_timeout: float = LOCK_TIMEOUT_S) -> ReadResult:
    """New complete lines of `path` from byte `offset`.

    - missing file: nothing, offset unchanged
    - size < offset, or a different inode than `ino`: the file was truncated or rotated, start again at 0
    - last line without a newline yet: left for the next round (offset stops before it)
    - line that is not usable (bad JSON/UTF-8, not an object, no text, too long): skipped, offset moves past it
    Takes a shared flock while reading. May raise TimeoutError (writer holds the lock) or OSError."""
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return ReadResult([], offset, [], False, ino)
    with f:
        _lock_shared(f, lock_timeout)
        st = os.fstat(f.fileno())
        reset = False
        if st.st_size < offset or (ino is not None and st.st_ino != ino):
            reset = offset != 0
            offset = 0
        f.seek(offset)
        data = f.read(max_bytes)
    items: list[Item] = []
    invalid: list[int] = []
    pos = 0
    while True:
        nl = data.find(b"\n", pos)
        if nl < 0:
            break
        raw = data[pos:nl]
        if raw.strip():  # blank lines are ignored silently
            text = parse_line(raw)
            if text is None:
                invalid.append(offset + pos)
            else:
                items.append(Item(offset + pos, offset + nl + 1, text))
        pos = nl + 1
    if pos == 0 and len(data) >= max_bytes:  # a "line" bigger than a whole read and still no newline: not ours
        invalid.append(offset)
        pos = len(data)
    return ReadResult(items, offset + pos, invalid, reset, st.st_ino)


# ---- rate limit ------------------------------------------------------------------------------------

def rate_prune(sent: list[float], now: float, window: float = WINDOW_S) -> list[float]:
    """The sends that still count: younger than `window` (and not absurdly far in the future)."""
    return [t for t in sent if -CLOCK_SKEW_S <= now - t < window]


def rate_allows(sent: list[float], now: float, limit: int = MAX_PER_DAY, window: float = WINDOW_S) -> bool:
    return len(rate_prune(sent, now, window)) < limit


def rate_record(sent: list[float], now: float, window: float = WINDOW_S) -> list[float]:
    return rate_prune(sent, now, window) + [now]


# ---- state -----------------------------------------------------------------------------------------

@dataclass
class State:
    offset: int = 0
    ino: int | None = None
    sent: list[float] = field(default_factory=list)
    _saved: dict | None = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict:
        return {"offset": self.offset, "ino": self.ino, "sent": self.sent}


def load_state(path, log: logging.Logger = _log) -> State:
    """Never raises: a missing file is a fresh state, an unreadable one starts over (offset 0, empty counter)."""
    try:
        raw = Path(path).read_text().strip()
    except FileNotFoundError:
        return State()
    except (OSError, UnicodeDecodeError) as e:
        log.warning("FYI state unreadable (%s); starting from the beginning", type(e).__name__)
        return State()
    try:
        d = json.loads(raw)
        if isinstance(d, int) and not isinstance(d, bool):  # a bare byte offset
            d = {"offset": d}
        offset = d.get("offset", 0)
        ino = d.get("ino")
        sent = [float(t) for t in d.get("sent", [])]
        if not (isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0):
            raise ValueError("bad offset")
        if ino is not None and not (isinstance(ino, int) and not isinstance(ino, bool)):
            raise ValueError("bad inode")
    except (ValueError, TypeError, AttributeError):
        log.warning("FYI state file is not valid; starting from the beginning")
        return State()
    st = State(offset, ino, sent)
    st._saved = st.as_dict()
    return st


def save_state(path, state: State) -> None:
    """Atomic: temp file in the same directory, fsync, rename."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    body = json.dumps(state.as_dict(), separators=(",", ":"))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(body + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    state._saved = state.as_dict()


def commit(state: State, path, log: logging.Logger = _log) -> None:
    """Save if anything changed. A failed save is logged, not raised: the in-memory state still protects this
    run from sending twice; only a restart before the next good save could repeat a text."""
    if state.as_dict() == state._saved:
        return
    try:
        save_state(path, state)
    except OSError as e:
        log.warning("FYI state not saved (%s)", type(e).__name__)


# ---- one round -------------------------------------------------------------------------------------

async def run_round(send: Callable[[str], Awaitable], state: State, path, state_path, *,
                    now: Callable[[], float] = time.time, log: logging.Logger = _log,
                    limit: int = MAX_PER_DAY, window: float = WINDOW_S) -> int:
    """Read what is new and send it, one text per line, oldest first. Returns how many were sent.

    The offset moves past a line only once it was sent, or skipped for good (invalid, or over the limit, which
    is logged but still advances so a flood cannot block the queue). A send error stops the round with the offset
    at that line; the caller sleeps and tries again next round. Lets read errors (TimeoutError, OSError) out."""
    res = await asyncio.to_thread(read_new_lines, path, state.offset, state.ino)
    if res.reset:
        log.warning("FYI file shrank or was replaced; reading from the start")
    state.offset, state.ino = (0 if res.reset else state.offset), res.ino
    if res.invalid:
        log.warning("FYI: skipped %d unusable line(s), first at byte %d", len(res.invalid), res.invalid[0])
    sent = over_limit = 0
    for it in res.items:
        t = now()
        if not rate_allows(state.sent, t, limit, window):
            over_limit += 1
            state.offset = it.end
            continue
        try:
            await send(it.text)
        except Exception as e:  # noqa: BLE001  (Telethon raises many kinds; all mean "try again next round")
            log.warning("FYI send failed (%s: %.120s); will retry", type(e).__name__, e)
            state.offset = it.start
            break
        state.sent = rate_record(state.sent, t, window)
        state.offset = it.end
        sent += 1
        commit(state, state_path, log)  # right away: a crash must not repeat what was already sent
    else:
        state.offset = res.new_offset
    if over_limit:
        log.warning("FYI rate limit (%d per %d h) reached: skipped %d line(s)", limit, window // 3600, over_limit)
    commit(state, state_path, log)
    if sent:
        log.info("Sent %d FYI text(s).", sent)
    return sent
