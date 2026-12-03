#!/usr/bin/env python3
"""homelab_caller: claude-caller's notifier with a prerecorded call instead of a live Claude briefing.

Runs with claude-caller's own venv and from its directory, so its .env and Telegram session load as usual;
this file never reads them, and claude-caller itself is not modified (its rules: never commit to it).
- Texts: unchanged. An inbox item waiting TEXT_AFTER_MIN gets a Telegram text from the caller account.
- Calls: if that text gets no "ok" reply within CALL_AFTER_MIN, ring NOTIFY_TO, play ALERT_AUDIO
  ALERT_PLAYS times and hang up. Answering marks the items told, like claude-caller's own call.
- No speech model, no text-to-speech, no Claude: works on a slow link and starts in seconds.
- Incoming calls are not answered (that would need the speech model).
- FYI queue: other programs append {"t": <unix>, "text": "<=400 chars>"} lines to inbox/fyi.jsonl; each new line goes
  out at once as a Telegram text to NOTIFY_TO, never as a call. Max 20 a day; the logic is in fyi_queue.py.
Run: cd ~/claude-caller && .venv/bin/python /home/earth/homelab/host/notifier/homelab_caller.py
"""
import asyncio
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # fyi_queue.py sits next to this file
import fyi_queue  # noqa: E402  (no Telethon, no claude_caller)

CC_DIR = Path(os.environ.get("CLAUDE_CALLER_DIR", "/home/earth/claude-caller"))
ALERT_AUDIO = Path(os.environ.get("ALERT_AUDIO", Path(__file__).resolve().with_name("alert.ogg")))
ALERT_PLAYS = int(os.environ.get("ALERT_PLAYS", "2"))
FYI_FILE = CC_DIR / "inbox" / "fyi.jsonl"
FYI_STATE = CC_DIR / "inbox" / "fyi.offset"  # byte offset + inode + send times for the 20/day limit
FYI_EVERY_S = 15

sys.path.insert(0, str(CC_DIR))
os.chdir(CC_DIR)
import claude_caller as cc  # noqa: E402  (loads claude-caller's .env itself)


async def prerecorded_call(self, to, reason=None, opening=None):
    """Stands in for Caller.talk: ring `to`, play ALERT_AUDIO, hang up. True if answered."""
    from pytgcalls.exceptions import CallBusy, CallDeclined, CallDiscarded, TimedOutAnswer

    async with self.lock:
        items = cc.pending_items()
        self._new_call(await self.calls.resolve_chat_id(to))
        cc.log.info("Calling %s with the prerecorded alert ...", to)
        try:
            await self._play("", cached=ALERT_AUDIO)  # returns once answered and played
        except (TimedOutAnswer, CallDeclined, CallBusy, CallDiscarded) as e:
            cc.log.warning("Call not answered: %s", type(e).__name__)
            await self._hangup()
            return False
        for _ in range(ALERT_PLAYS - 1):
            if self.ended.is_set():
                break
            await self._play("", cached=ALERT_AUDIO)
        await self._hangup()
        cc.mark_told(items)
        return True


async def fyi_loop(caller, to):
    """Every FYI_EVERY_S: send each new line of FYI_FILE to `to` as a text. Never calls, never raises."""
    state = fyi_queue.load_state(FYI_STATE, cc.log)
    peer = None
    cc.log.info("FYI queue on: %s -> %s, max %d a day.", FYI_FILE, to, fyi_queue.MAX_PER_DAY)
    while True:
        try:
            if peer is None:
                peer = await caller.tg.get_input_entity(to)
            await fyi_queue.run_round(lambda text: caller.tg.send_message(peer, text), state,
                                      FYI_FILE, FYI_STATE, log=cc.log)
        except Exception as e:  # lock timeout, disk or Telegram trouble: warn, try again next round
            cc.log.warning("FYI: %s: %.120s", type(e).__name__, e)
        await asyncio.sleep(FYI_EVERY_S)


async def amain() -> int:
    if not ALERT_AUDIO.is_file():
        sys.exit(f"Missing alert audio: {ALERT_AUDIO}")
    to = cc.env("NOTIFY_TO", "") or cc.env("ALLOWED_CALLERS", "").split(",")[0].strip()
    if not to:
        sys.exit("Set NOTIFY_TO in claude-caller's .env")
    cc.Caller.talk = prerecorded_call
    caller = cc.Caller()
    await caller.start()
    await asyncio.gather(caller.notify_loop(to), fyi_loop(caller, to))  # both run forever
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    sys.exit(asyncio.run(amain()))
