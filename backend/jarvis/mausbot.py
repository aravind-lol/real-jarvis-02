"""The brain: a MausBot bot. Spidey's fixed command rules still run Spidey's own actions; everything that needs a brain
(chat, questions, look-ups, research, plans, "think harder", web tasks, remembering things) is handed to a bot in
MausBot through MausBot's Bot API, and its answer is spoken or shown.

MausBot's Bot API, as the MausBot app serves it: POST <bot's Bot API address> with a bearer key and
{"message", "thread"?, "wait"?}; the answer is {"reply", "thread"} when the bot finished, or {"thread", "status"} with
status "working" or "needs_approval"; GET <address>?thread=<id> asks again. Turn it on for a bot in MausBot (the bot's
Bot API settings show the address and a key, once). Both go in .env as MAUSBOT_API_URL and MAUSBOT_API_KEY;
setup.bat asks for them. The key is never logged or shown."""
from __future__ import annotations

import asyncio
import os
import re
import json
from dataclasses import dataclass
from pathlib import Path

import httpx

WAIT_S = 50              # one request waits this long for the bot (MausBot's own default); then it's "still working"
_THREAD = re.compile(r"^[\w-]{1,128}$")
# What the bot is told about where its answer goes. Spidey reads replies aloud in voice mode.
ENGLISH_ONLY = True      # set from the english_only setting at start-up (server.py)
SPOKEN_BASE = ("[Said aloud to you through Spidey, your voice on this laptop. Reply as yourself, warmly and naturally, like a "
               "companion talking: one to three short spoken sentences, no markdown.")
SPOKEN_ENGLISH = " Reply in English only, whatever language the words seem to be in: they are English, possibly misheard."


STYLE = ""               # the manner of the line (persona.brain_hint), set from the settings by server.py


def spoken_note() -> str:
    return SPOKEN_BASE + (SPOKEN_ENGLISH if ENGLISH_ONLY else "") + STYLE + "]"


@dataclass
class Reply:
    text: str = ""            # what the bot said; "" unless state is "done"
    state: str = "done"       # done | working | needs_approval | not_set_up | offline | refused | error
    thread: str | None = None


class MausBot:
    """The one way into the brain: ask() a request, get the bot's Reply. One MausBot thread per Spidey conversation."""

    def __init__(self, url: str | None = None, key: str | None = None, client: httpx.AsyncClient | None = None):
        self.url = (os.environ.get("MAUSBOT_API_URL", "") if url is None else url).strip()
        self.key = (os.environ.get("MAUSBOT_API_KEY", "") if key is None else key).strip()
        self._client = client
        self.wake = None          # set by the server: () -> state; brings the MausBot app up (mausbot_app.py), blocking
        self.last_state = "not_set_up" if not self.configured else "unknown"

    @property
    def configured(self) -> bool:
        return self.url.startswith(("http://", "https://")) and bool(self.key)

    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(WAIT_S + 15, connect=5))
        return self._client

    async def ask(self, text: str, thread: str | None = None, spoken: bool = False) -> Reply:
        """Send one request to the bot (in the given MausBot thread) and wait for its answer."""
        message = f"{spoken_note()}\n{text}" if spoken else text
        body = {"message": message[:20000], "wait": WAIT_S, **({"thread": thread} if thread and _THREAD.match(thread) else {})}
        return await self._call("POST", json=body)

    async def follow(self, thread: str) -> Reply:
        """Ask again about a request that was still working."""
        if not _THREAD.match(thread or ""):
            return Reply(state="error")
        return await self._call("GET", params={"thread": thread})

    def status(self) -> dict:
        return {"brain": "mausbot", "configured": self.configured, "state": self.last_state}

    async def _call(self, method: str, **kw) -> Reply:
        if not self.configured:
            self.last_state = "not_set_up"
            return Reply(state="not_set_up")
        try:
            r = await self.client().request(method, self.url, headers={"Authorization": f"Bearer {self.key}"}, **kw)
        except httpx.HTTPError:
            r = None
        if r is None and self.wake is not None:       # MausBot isn't up: start it (or wait for it), then try once more
            if await asyncio.to_thread(self.wake, "request") == "ready":
                try:
                    r = await self.client().request(method, self.url, headers={"Authorization": f"Bearer {self.key}"}, **kw)
                except httpx.HTTPError:
                    r = None
        if r is None:
            self.last_state = "offline"
            return Reply(state="offline")
        try:
            data = r.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        thread = data.get("thread") if isinstance(data.get("thread"), str) else None
        if r.status_code in (401, 403):
            reply = Reply(state="refused", thread=thread)
        elif isinstance(data.get("reply"), str) and r.status_code < 300:
            reply = Reply(text=data["reply"].strip(), thread=thread)
        elif data.get("status") in ("working", "needs_approval"):
            reply = Reply(state=data["status"], thread=thread)
        else:
            reply = Reply(state="error", thread=thread)
        self.last_state = reply.state
        return reply


# ---------------- the team: other MausBot bots Spidey can hand work to ----------------
def team_from_env(env: dict | None = None) -> dict[str, MausBot]:
    """More bots besides the main one, each with its own Bot API address and key (turned on per bot in MausBot):
    MAUSBOT_TEAM=Coach=<address>|<key>;Relay=<address>|<key>. setup.bat can fill it in. Keys are never logged."""
    env = os.environ if env is None else env
    team: dict[str, MausBot] = {}
    for part in (env.get("MAUSBOT_TEAM") or "").split(";"):
        name, _, rest = part.partition("=")
        url, _, key = rest.partition("|")
        name = name.strip()
        if re.fullmatch(r"[A-Za-z][\w -]{0,30}", name or "") and url.strip() and key.strip():
            team[name] = MausBot(url=url.strip(), key=key.strip())
    return team


def bot_names(path: Path | None = None) -> list[str]:
    """The names of the bots in MausBot on this laptop, read from its bots list (names only, read-only), so Spidey
    knows "ask Coach…" means a bot even before that bot's Bot API is turned on. Empty if it can't be read."""
    path = path or Path.home() / ".openmausbot" / "bots.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [b["name"] for b in items if isinstance(b, dict) and isinstance(b.get("name"), str)
            and re.fullmatch(r"[A-Za-z][\w -]{0,30}", b["name"])] if isinstance(items, list) else []
