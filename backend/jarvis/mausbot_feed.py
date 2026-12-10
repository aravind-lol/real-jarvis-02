"""What is happening on MausBot's own Live call, read from MausBot's message store (read-only, never written).

During a call MausBot saves each thing you ask out loud as a message marked "via call", the bot's written answer to
it, its tool steps ("running PowerShell"), and, when the call ends, a call record. Spidey reads these to show captions
over the floating bot and to know the moment a call ends, without MausBot's window. The voice's own words between
those are not stored, so they can't be shown.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

DB = Path.home() / ".openmausbot" / "messages.db"
BOTS = Path.home() / ".openmausbot" / "bots.json"


@dataclass
class CallEvent:
    kind: str            # "heard" (you, via the call) | "reply" (the bot's answer) | "step" (a tool step) | "ended"
    text: str = ""
    call_id: str = ""


def bot_thread(name: str, path: Path = BOTS) -> str:
    """The main thread of the bot called `name` (the chat its Live call happens in), or ''."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    bots = data if isinstance(data, list) else data.get("bots", data)
    items = bots if isinstance(bots, list) else list(bots.values()) if isinstance(bots, dict) else []
    for bot in items:
        if isinstance(bot, dict) and str(bot.get("name", "")).lower() == name.lower():
            return str(bot.get("threadId") or "")
    return ""


def classify(rows: list[tuple], thread: str, on_call: bool) -> list[CallEvent]:
    """Rows are (thread_id, role, kind, text, json). Only the bot's own chat counts; answers and steps only while a
    call is on (or once one of its requests has been heard in this batch)."""
    out: list[CallEvent] = []
    for thread_id, role, kind, text, raw in rows:
        if thread_id != thread:
            continue
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            data = {}
        text = (text or "").strip()
        if role == "user" and kind == "text" and data.get("via") == "call":
            out.append(CallEvent("heard", text, str(data.get("callId") or "")))
            on_call = True
        elif role == "bot" and kind == "call":
            out.append(CallEvent("ended", text, str((data.get("call") or {}).get("callId") or "")))
            on_call = False
        elif on_call and role == "bot" and kind == "text" and text:
            out.append(CallEvent("reply", text))
        elif on_call and role == "bot" and kind == "activity":
            spoken = str((data.get("tool") or {}).get("spoken") or "").strip()
            if spoken:
                out.append(CallEvent("step", spoken))
    return out


class CallFeed:
    """Polled by Spidey: new call events since the last poll. Never raises."""

    def __init__(self, bot: str, db: Path = DB, bots: Path = BOTS):
        self.bot, self.db_path, self.bots_path = bot, db, bots
        self.thread = ""
        self._db: sqlite3.Connection | None = None
        self._last = -1
        self._bots_mtime = -1.0
        self._idle_until = 0.0                                   # back off while MausBot's data isn't there

    def _refresh_thread(self) -> None:
        """The bot's chat can change (a new main thread in MausBot): re-read it whenever bots.json changes."""
        try:
            mtime = self.bots_path.stat().st_mtime
        except OSError:
            return
        if mtime != self._bots_mtime:
            self._bots_mtime = mtime
            self.thread = bot_thread(self.bot, self.bots_path) or self.thread

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            self._db = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=1,
                                       check_same_thread=False)
        return self._db

    def poll(self, on_call: bool) -> list[CallEvent]:
        if time.monotonic() < self._idle_until:
            return []
        try:
            self._refresh_thread()
            if not self.thread:
                self._idle_until = time.monotonic() + 5
                return []
            db = self._open()
            top = db.execute("select coalesce(max(rowid), 0) from messages").fetchone()[0]
            if self._last < 0 or top < self._last:              # start from now (old calls aren't replayed), or the
                self._last = top                                 # store was rebuilt and numbered afresh
                return []
            rows = db.execute("select rowid, thread_id, role, kind, text, json from messages where rowid > ? "
                              "order by rowid limit 200", (self._last,)).fetchall()
            if rows:
                self._last = rows[-1][0]
            return classify([r[1:] for r in rows], self.thread, on_call)
        except (sqlite3.Error, OSError):
            self.close()
            self._idle_until = time.monotonic() + 2
            return []

    def close(self) -> None:
        db, self._db = self._db, None
        if db is not None:
            try:
                db.close()
            except sqlite3.Error:
                pass
