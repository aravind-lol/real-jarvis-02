"""A friend's memory for the call's voice: what it knows about the user from earlier calls, and how it greets them.

One small JSON file (`data/friend.json`, never committed): a few short facts the voice chose to remember (through its
`remember` tool), the last few lines of the previous conversation, and when you last spoke. At the start of a call this
becomes part of what the voice is told and the greeting is built from it; at the end the conversation is folded back in.
Everything stays on this laptop except what the voice is told at the start of a call, which goes to Gemini with the
rest of the instructions. The `friend` setting turns the manner and the memory off."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

FACT_MAX = 160            # characters in one remembered fact
FACTS_MAX = 40            # facts kept; the oldest go first
RECENT_LINES = 8          # lines of the last conversation kept
LINE_MAX = 160


def _clean(text: object, limit: int) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def part_of_day(now: datetime) -> str:
    h = now.hour
    return "late at night" if h < 5 else "morning" if h < 12 else "afternoon" if h < 17 else "evening" if h < 22 else "night"


def gap_words(seconds: float) -> str:
    if seconds < 120:
        return "a moment ago"
    if seconds < 3600:
        return f"{int(seconds // 60)} minutes ago"
    if seconds < 86400:
        h = int(seconds // 3600)
        return "about an hour ago" if h == 1 else f"about {h} hours ago"
    d = int(seconds // 86400)
    if d < 14:
        return "yesterday" if d == 1 else f"{d} days ago"
    return "a while ago"


class Friend:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        facts = [_clean(f, FACT_MAX) for f in d.get("facts", []) if isinstance(f, str)]
        recent = [_clean(x, LINE_MAX) for x in d.get("recent", []) if isinstance(x, str)]
        return {"facts": [f for f in facts if f][-FACTS_MAX:], "recent": [x for x in recent if x][-RECENT_LINES:],
                "last_call_at": d.get("last_call_at") if isinstance(d.get("last_call_at"), str) else "",
                "calls": d.get("calls") if isinstance(d.get("calls"), int) else 0}

    def _save(self, d: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass                                    # a memory that can't be written is simply not kept

    def facts(self) -> list[str]:
        return self._load()["facts"]

    def remember(self, fact: object) -> bool:
        """Keeps one short fact about the user. Returns False for something empty, tiny or already known."""
        fact = _clean(fact, FACT_MAX)
        if len(fact) < 4:
            return False
        with self._lock:
            d = self._load()
            if fact.lower() in (f.lower() for f in d["facts"]):
                return False
            d["facts"] = (d["facts"] + [fact])[-FACTS_MAX:]
            self._save(d)
        return True

    def end_call(self, lines: list[tuple[str, str]], now: datetime | None = None) -> None:
        """A call that had a conversation: remember when it was and how it ended. An empty call changes nothing."""
        lines = [(who, _clean(text, LINE_MAX)) for who, text in lines if _clean(text, LINE_MAX)]
        if not lines:
            return
        with self._lock:
            d = self._load()
            d["recent"] = [f"{'they' if who == 'you' else 'you'}: {text}" for who, text in lines][-RECENT_LINES:]
            d["last_call_at"] = (now or datetime.now()).isoformat(timespec="seconds")
            d["calls"] += 1
            self._save(d)

    def forget(self) -> None:
        with self._lock:
            self._save({"facts": [], "recent": [], "last_call_at": "", "calls": 0})

    def context_lines(self, now: datetime | None = None) -> list[str]:
        """What the voice is told at the start of a call about the user (empty when there is nothing yet)."""
        now = now or datetime.now()
        d = self._load()
        out = []
        if d["facts"]:
            out.append("What you remember about the user from earlier calls (use it the way a close friend would: naturally, "
                       "only when it fits, never as a list and never by reciting it):")
            out += [f"- {f}" for f in d["facts"]]
        if d["recent"]:
            out.append(f"The last time you talked ({self._gap(d, now)}) went roughly like this:")
            out += [f"  {x}" for x in d["recent"]]
        return out

    def _gap(self, d: dict, now: datetime) -> str:
        try:
            return gap_words((now - datetime.fromisoformat(d["last_call_at"])).total_seconds())
        except ValueError:
            return "a while ago"

    def greeting(self, now: datetime | None = None) -> str:
        """The first thing the voice is asked to do on a call: greet the user the way a friend would."""
        now = now or datetime.now()
        d = self._load()
        when = f"It is {part_of_day(now)} on {now:%A}."
        known = bool(d["facts"] or d["recent"])
        gap = f" You last talked {self._gap(d, now)}." if d["last_call_at"] else " This may be the first time you talk."
        ask = ("If something you remember fits naturally (how a plan went, how they were feeling, what they were working on), "
               "ask about that; otherwise ask how their day is going." if known
               else "Ask how their day is going, and get to know them a little.")
        return (f"The call has just connected. {when}{gap} Greet the user the way a close friend would when they pick up: "
                f"warm and relaxed, in one or two short sentences, in your own words. {ask} Do not list what you remember, "
                "and do not offer help the way an assistant would.")
