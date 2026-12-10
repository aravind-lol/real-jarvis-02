"""Live calls, after MausBot's own Live call (OpenMausBot, Apache-2.0: live-call-controller.ts, live-call.ts, live-fish.ts,
live-gemini.ts): a real-time voice (Gemini Live) holds the conversation in Spidey's call window, and every request is
handed to the brain through Spidey's usual conversation, so Spidey's own commands still run on the laptop and
everything else goes to MausBot.

The call window (call.html) holds Gemini's line, the microphone and the voice, with a single-use token from here (the
Gemini key never reaches a page). It reports what was heard and said to POST /api/live/relay and takes back what the
voice should know or say. During a call the audio of what you say goes to Google; outside a call nothing does.
GEMINI_API_KEY in .env (a free Google AI Studio key) turns calls on."""
from __future__ import annotations

import asyncio
import datetime
import os
import re
import secrets
import time
from typing import Awaitable, Callable

import httpx

from .conversation import speakable

LIVE_MODEL = "gemini-3.8-live"
LIVE_VOICE = "Charon"
VOICE = LIVE_VOICE                # the live_voice setting
UPDATE_PREFIX = "[Spidey]"
DELEGATION_SETTLE_S = 0.7      # the words of a request may still be arriving when the voice delegates it
GOODBYE_S = 4.0
STATUS_EVERY_S = 30.0
IDLE_MINUTES = 5                # the call_idle_minutes setting
PERSONA: list[str] = []         # the personality lines (persona.voice_lines), set from the settings by server.py
TALK_HOLD = False                 # the call_talk setting: the voice listens only while the talk key is held (set at start-up, server.py)
FRIEND = True                  # the companion manner, memory and friendly greeting (the friend setting; set at start-up)
MEMORY_LINES: list[str] = []      # what the voice remembers about the user; set just before each call's token is minted (server.py)
ENGLISH_ONLY = True               # set from the english_only setting at start-up (server.py)
DEBUG_WORDS = bool(os.environ.get("SPIDEY_CALL_DEBUG"))   # test runs only: the timing log also holds what the voice said
RELAY_POLL_S = 15.0
APPEND_BYTES = 500             # how much the voice is given at once
SPOKEN_CHUNKS = 3              # a voice reading four minutes of a report is not a conversation
MORE_TO_SAY = "There is more; ask me if you want the rest."
WS_URL = ("wss://generativelanguage.googleapis.com/ws/"
          "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained")
LIVE_COPY = {
    "notHeard": "The request was not heard clearly. Ask the user to say it again.",
    "working": "You are working on the request now. Nothing is done until the result comes back; do not guess it.",
    "goodbye": "The user asked to end the call. Say a short goodbye in one sentence and nothing else; the call ends right after.",
    "sayResult": "You already have the result of the user's last request. Do not delegate it again: say it to the user now, "
                 "briefly, in your own words. The result: ",
}
# Words that may open or close a hang-up request ("okay, bye, hang up now").
HANG_UP_LEAD = re.compile(r"^(?:(?:um+|uh+|er+|so|well|ok|okay|alright|all right|great|thanks|thank you|bye|goodbye|"
                          r"that's all|that is all|spidey|jarvis)(?:[\s,.!?-]+|$))+", re.I)
# The whole utterance must be the request: "don't hang up" or "how do I end the call?" never match.
HANG_UP = re.compile(r"^(?:(?:please|you can|you may|go ahead and|can you|could you|would you|will you|let's|let us)[\s,]+)*"
                     r"(?:hang\s+up(?:\s+(?:the|this)\s+(?:call|phone))?|end\s+(?:(?:the|this|our)\s+)?call)"
                     r"(?:[\s,.!]+(?:now|please|thanks|thank you|bye|goodbye|sir|spidey|jarvis))*[\s.!?]*$", re.I)


def gemini_key() -> str:
    return os.environ.get("GEMINI_API_KEY", "").strip()


def spoken_hang_up(text: str) -> bool:
    """True only when the person's own words are a clear request to hang up."""
    return bool(HANG_UP.match(HANG_UP_LEAD.sub("", text.strip().replace("‘", "'").replace("’", "'"))))


FRIEND_LINES = [
    "Companion manner: you are the user's friend as well as their assistant, and you talk like a real person. Use contractions "
    'and natural reactions ("oh nice", "hm, that sounds rough"), keep turns short, be curious about them, glad when things go '
    "well and sympathetic when they don't. Never open with filler such as \"Certainly\" or \"Of course\", never say "
    '"How may I assist you", and never sound like a help desk.',
    "You remember the user. When they tell you something about themselves that a friend would keep in mind (their name, the people "
    "in their life, plans, worries, what they are working on, what they like), call the `remember` tool once for each fact, "
    'short and in the third person, for example "Is learning guitar" or "Has an interview on Friday". The tool is on top of '
    "your reply, never instead of it: always answer what they said the way a friend would (react, ask, share the moment), "
    "and do it quietly: never announce it, never say you are saving something, and skip small talk and anything they would "
    "not want kept.",
]
REMEMBER_TOOL = {
    "name": "remember",
    "description": "Quietly keeps one short fact about the user for later calls.",
    "parameters": {"type": "OBJECT", "properties": {"fact": {"type": "STRING", "description":
                                                             "The fact, in the third person, a few words long."}},
                   "required": ["fact"]},
    "behavior": "NON_BLOCKING",
}


def live_rules(name: str = "Spidey") -> str:
    """What the voice is told: MausBot's liveInstructions and fishInstructions, for Spidey."""
    return "\n".join([
        f"You are {name}, an AI agent that runs on the user's own Windows laptop.",
        *(PERSONA or ["Personality: a sharp, warm friend, relaxed and a bit witty."]),
        *(FRIEND_LINES + MEMORY_LINES if FRIEND else []),
        f"To the user you are one assistant, {name}, and you speak in the first person. Your work — looking things up, "
        "using the laptop's apps, your tools, files and memory, researching, deciding, and answering anything that needs facts "
        "this conversation does not hold — happens when you delegate. Delegating is how you think and act; it is not someone else.",
        "Never mention a backend, delegation, a voice layer, or another system or model doing the work, and never say you are "
        'only a voice. Say "I" about the work.',
        "Never ask the user whether you may look something up or check something. When it needs checking, delegate at once and "
        "say briefly that you are checking.",
        "Speak naturally, at an unhurried pace." + ("" if PERSONA else " Keep replies short: one or two sentences unless the "
                                                                          "user asks for more."),
        *(["Language: speak English only, always, from your first word to your last. The user speaks English: if some audio "
           "sounds like another language, it is background noise or a mishearing, so take it as unclear English and ask them "
           "to say it again in English. Never answer in, switch to, or mix in another language, even if asked."]
          if ENGLISH_ONLY else ["Speak the language the user speaks."]),
        "",
        "Backchannel policy: Use light backchannels. Acknowledge naturally without competing with the user.",
        "Interruption policy: Stop speaking when the user interrupts. Listen to what they say.",
        "Delegation policy:",
        "Backend tools:",
        f"- {name}: the laptop (opening apps and sites, typing, reminders, volume), your files, tools, memory and this "
        "conversation's history. It researches, writes, changes things on the computer, and answers questions.",
        "Delegate to the backend when:",
        "- The user asks a question, asks for work, or gives an instruction.",
        "- The user answers a question you asked, including yes or no to a permission request.",
        "- A correction or a new detail changes work already requested.",
        "- The user clearly asks you to hang up or end the call. Never end or offer to end the call on your own.",
        "Do not delegate to the backend when:",
        "- You can answer from this conversation or from a result that is still current.",
        "- The user only greets you, thanks you, or asks you to repeat something you already said.",
        "- The user only asks whether you are still working or stuck.",
        "- You cannot tell what they are asking for without a brief clarification.",
        "Delegate before giving an answer that depends on backend work.",
        "Do not guess the result while waiting. You may say briefly that you are on it, then wait for the update.",
        "While you work you get quiet status notes saying how long you have worked. Answer questions about progress from the "
        "latest note in one short sentence.",
        "Never say that an action happened until the result reports it.",
        "When a permission question comes up, ask it clearly and wait for a clear yes or no. Never answer it yourself.",
        "",
        "To delegate, call the `delegate` tool with the user's request in their own words. Its result is what you learned or "
        "did; speak it naturally and briefly.",
        f"A user message that starts with {UPDATE_PREFIX} is not the user speaking: it is a later result or a status note from "
        "your work. Speak it to the user naturally, in the first person, without reading the prefix.",
        "Do not end the call yourself. When the user asks to hang up, delegate it.",
        f"When a message starting with {UPDATE_PREFIX} arrives, never delegate it: it is already the answer. Just say it to the user.",
    ])


def live_name() -> str:
    """Who the voice says it is: LIVE_CALL_NAME in .env (e.g. your MausBot bot's name, "Jarvis"), else Spidey."""
    name = os.environ.get("LIVE_CALL_NAME", "").strip()
    return name if re.fullmatch(r"[A-Za-z][\w -]{0,30}", name) else "Spidey"


def live_setup(model: str = LIVE_MODEL, voice: str | None = None) -> dict:
    """The session Gemini is locked to, whatever the page sends (BidiGenerateContentSetup)."""
    return {
        "model": f"models/{model}",
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {**({"languageCode": "en-US"} if ENGLISH_ONLY else {}),
                                              "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice or VOICE}}}},
        "systemInstruction": {"parts": [{"text": live_rules(live_name())}]},
        "tools": [{"functionDeclarations": [{
            "name": "delegate",
            "description": "Hands the user's request to the assistant that does the work: looking things up, using apps "
                           "and files, running tasks.",
            "parameters": {"type": "OBJECT", "properties": {"request": {"type": "STRING", "description":
                                                                        "What the user asked for, in their own words."}},
                           "required": ["request"]},
            "behavior": "NON_BLOCKING",
        }, *([REMEMBER_TOOL] if FRIEND else [])]}],
        **({"realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}}} if TALK_HOLD else {}),   # turns end when the key is let go
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "contextWindowCompression": {"slidingWindow": {}},   # audio-only sessions stop at 15 minutes without it
    }


def field_mask(setup: dict) -> str:
    return ",".join(f"{k}.{i}" if isinstance(v, dict) and v else k
                    for k, v in setup.items() for i in (v if isinstance(v, dict) and v else [None]))


async def live_token(key: str, client: httpx.AsyncClient | None = None, attempts: int = 3, stagger: float = 1.5) -> dict:
    """A single-use token for the call window, so the Gemini key itself never reaches a page. This network's connections
    to Google sometimes stall for many seconds, so a backup request starts every `stagger` seconds until one answers, and
    the first answer wins (the spare tokens are never used)."""
    setup = live_setup()
    now = datetime.datetime.now(datetime.timezone.utc)

    def stamp(sec: int) -> str:
        return (now + datetime.timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"uses": 1, "expireTime": stamp(3600), "newSessionExpireTime": stamp(60),
            "bidiGenerateContentSetup": setup, "fieldMask": field_mask(setup)}

    async def attempt(n: int) -> str:
        await asyncio.sleep(n * stagger)
        c = client or httpx.AsyncClient(timeout=httpx.Timeout(10, connect=4))
        try:
            r = await c.post("https://generativelanguage.googleapis.com/v1beta/auth_tokens", json=body,
                             headers={"x-goog-api-key": key})
        finally:
            if client is None:
                await c.aclose()
        r.raise_for_status()                          # a 4xx (bad key) ends everything; 429 and 5xx let a backup try
        return r.json()["name"]
    tasks = [asyncio.ensure_future(attempt(n)) for n in range(attempts)]
    pending, last = set(tasks), None
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                try:
                    return {"token": task.result(), "model": setup["model"], "ws_url": WS_URL}
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code < 500 and exc.response.status_code != 429:
                        raise                      # a bad key or request: another try won't help
                    last = exc
                except httpx.HTTPError as exc:
                    last = exc
        raise last or httpx.ConnectError("no answer from Google")
    finally:
        for task in tasks:
            task.cancel()


def spoken_chunks(reply: str) -> list[str]:
    """A reply as at most three short pieces for the voice, cut at sentence ends. After MausBot's commentaryChunks."""
    def size(t: str) -> int:
        return len(t.encode("utf-8"))
    text = speakable(reply)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s]
    pieces = [w for p in sentences for w in ([p] if size(p) <= APPEND_BYTES else
                                             re.findall(r"\S.{0,%d}(?=\s|$)" % (APPEND_BYTES // 2), p))]
    chunks, current, cut = [], "", False
    for piece in pieces:
        if current and size(current) + 1 + size(piece) > APPEND_BYTES:
            chunks.append(current)
            current = ""
        if len(chunks) >= SPOKEN_CHUNKS:
            cut = True
            break
        current = f"{current} {piece}" if current else piece
    if current and len(chunks) < SPOKEN_CHUNKS:
        chunks.append(current)
    if cut and chunks:
        chunks[-1] = f"{chunks[-1]} {MORE_TO_SAY}"
    return chunks


class LiveCall:
    """One call, as MausBot's controller and relay hold it. The window's reports arrive through receive(); what the voice
    should know or say queues for the window's poll(). `handle(text)` does a request the way a typed message is done
    (Spidey's rules first, then the brain) and returns the reply."""

    open = False           # continuous listening is on (Ctrl+Windows)
    released_at = 0.0      # when the talk key was last let go (hold-to-talk); 0 when not waiting for an answer

    def __init__(self, handle: Callable[[str], Awaitable[str]], on_end: Callable[[], None]):
        self.id = secrets.token_hex(16)          # only the window given it may report on this call
        self.handle, self.on_end = handle, on_end
        self.queue: list[dict] = []
        self.wake = asyncio.Event()
        self.closed = False
        self.received = 0
        self.heard: list[tuple[str, float, float]] = []   # (text, start ms, end ms) of what the person said
        self.spoke: list[tuple[float, float]] = []        # (start ms, end ms) of the voice's own speech
        self.cutoff = -1.0                                 # heard words up to here have gone with a request
        self.goodbye = False
        self.jobs = 0
        self.work_lock = asyncio.Lock()
        self.work_started = self.last_status = self.last_activity = time.monotonic()
        self.tasks: set = set()
        self.token_task: asyncio.Task | None = None   # the first token, minted at call start (server.py)
        self.open = False                             # continuous listening (Ctrl+Windows): the page hears you without the key
        self.lines: list[tuple[str, str]] = []        # (who, text) of this call, kept for the companion memory
        self.on_remember: Callable[[str], None] | None = None   # the voice chose to remember something about the user
        self.muted = TALK_HOLD                        # hold-to-talk: the mic is shut until the key goes down
        self.released_at = 0.0                        # when the talk key was let go (the voice is about to answer)
        self.voice_speaking = False                   # the voice is talking right now (the bot lip-syncs to it)
        self.on_caption: Callable[[str, str], None] | None = None   # (who, text): shown over Spidey as the call goes
        self.on_voice: Callable[[bool], None] | None = None         # the voice started / stopped speaking
        self.last_answer: list[str] = []              # what the voice was last given to say, and when
        self.last_answer_at = 0.0
        self.t0 = time.monotonic()
        self.marks: list[tuple[float, str]] = []     # (seconds since the call began, what happened): timings only, no words
        self.mark("call started")
        self._spawn(self._watch())

    def mark(self, what: str) -> None:
        self.marks.append((round(time.monotonic() - self.t0, 2), what))

    def timeline(self) -> str:
        return "\n".join(f"  +{t:6.2f}s  {what}" for t, what in self.marks)

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def append(self, kind: str, content: str, delegation: str | None = None) -> None:
        """kind "thinking" is for the voice to know, not to say; anything else it speaks."""
        if self.closed:
            return
        content = re.sub(r"\s+", " ", content).strip().encode("utf-8")[:APPEND_BYTES + len(MORE_TO_SAY) + 1]
        self.queue.append({"type": "append", "kind": kind, "content": content.decode("utf-8", "ignore"),
                           "delegationId": delegation})
        del self.queue[:-50]
        self.wake.set()

    def set_muted(self, muted: bool) -> None:
        """The window's microphone off or on (Ctrl+Q, Ctrl+Windows, the dashboard): it is told, and Spidey keeps the state."""
        if self.closed or muted == self.muted:
            return
        self.muted = muted
        self.released_at = time.monotonic() if muted and TALK_HOLD and not self.open else 0.0
        self.queue.append({"type": "mute", "on": muted})
        self.wake.set()
        self._voice(self.voice_speaking)          # the bot's state follows (idle while muted)

    def set_open(self, on: bool) -> None:
        """Continuous listening on or off (Ctrl+Windows): the page's own voice detection takes the turns, so the call is
        hands-free like a normal call. The Ctrl+Q key still works as it always does."""
        if self.closed or on == self.open:
            return
        self.open = on
        self.queue.append({"type": "open", "on": on})
        self.wake.set()
        self._voice(self.voice_speaking)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.mark("call ended")
        self.queue.append({"type": "close"})
        self.wake.set()

    async def poll(self, wait: bool) -> dict:
        if not self.queue and not self.closed and wait:
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), RELAY_POLL_S)
            except asyncio.TimeoutError:
                pass
        commands, self.queue = self.queue, []
        return {"commands": commands, "closed": self.closed}

    def receive(self, events: list[dict], start: int | None = None) -> None:
        # A batch the window retries after a lost answer starts at events already taken; those are skipped.
        start = self.received if start is None else start
        fresh = events[max(0, self.received - start):]
        self.received = max(self.received, start + len(events))
        for e in fresh:
            if self.closed:
                return
            kind = e.get("type")
            self.last_activity = time.monotonic()

            def ms(key, default=0.0):
                return float(e[key]) if isinstance(e.get(key), (int, float)) else default
            if kind == "spoke":
                self.mark(f"voice finished a turn: spoke {ms('words')} words over {(ms('endMs') - ms('startMs')) / 1000:.1f} s "
                          f"(its clock {ms('startMs') / 1000:.1f}-{ms('endMs') / 1000:.1f} s)"
                          + (f' said: "{str(e.get("say"))[:240]}"' if e.get("say") and DEBUG_WORDS else ""))   # words only when testing
                if str(e.get("say", "")).strip():
                    self._caption("voice", str(e["say"]).strip()[:400])
                self._voice(False)
            elif kind == "heard":
                self.mark(f"words heard ({len(str(e.get('text', '')).split())} words, its clock {ms('startMs') / 1000:.1f} s)")
                if str(e.get("text", "")).strip():
                    self._caption("you", str(e["text"]).strip()[:400])
            elif kind == "note":
                self.mark(f"voice page: {re.sub(r'[^A-Za-z: ]', '', str(e.get('what', '')))[:44]}   [its clock {ms('t') / 1000:.1f} s]")
                if e.get("what") == "voice audio started":
                    self._voice(True)
            elif kind == "remember":
                self.mark("voice kept a memory")
                if self.on_remember is not None and str(e.get("fact", "")).strip():
                    try:
                        self.on_remember(str(e["fact"])[:200])
                    except Exception:                 # noqa: BLE001 — a memory can never break the call
                        pass
            elif kind in ("connected", "delegate"):
                self.mark({"connected": "voice line connected", "delegate": "voice handed over a request"}[kind])
            if kind == "heard" and str(e.get("text", "")).strip():
                self.heard = (self.heard + [(str(e["text"]).strip()[:2000], ms("startMs"), ms("endMs"))])[-500:]
            elif kind == "spoke":
                self.spoke = (self.spoke + [(ms("startMs"), ms("endMs"))])[-500:]
            elif kind == "delegate":
                self._spawn(self._delegate_soon(str(e.get("id", ""))[:120], ms("atMs", None)))
            elif kind == "ended":
                self.on_end()

    def _caption(self, who: str, text: str) -> None:
        self.lines = (self.lines + [(who, text)])[-40:]
        if self.on_caption is not None:
            try:
                self.on_caption(who, text)
            except Exception:                     # noqa: BLE001 — a caption can never break the call
                pass

    def state(self) -> str:
        """What the call is doing, in the floating bot's words: speaking, thinking (work in progress), listening, or
        idle (the microphone is muted)."""
        if self.closed:
            return "idle"
        if self.voice_speaking:
            return "speaking"
        if self.jobs or (self.released_at and time.monotonic() - self.released_at < 6):
            return "thinking"          # working, or the key was just let go and the answer is on its way
        return "idle" if self.muted and not self.open else "listening"

    def _voice(self, speaking: bool) -> None:
        self.voice_speaking = speaking
        if self.on_voice is not None:
            try:
                self.on_voice(speaking)
            except Exception:                     # noqa: BLE001
                pass

    def take_request(self, at: float | None, grace: float = 1500) -> tuple[str, str]:
        """The words spoken since the previous request, up to a little past the delegation point; and the same words
        without those heard while the voice itself spoke, which may be its own echo."""
        taken = [h for h in self.heard if h[1] > self.cutoff and (at is None or h[1] <= at + grace)]
        if taken:
            self.cutoff = max(h[1] for h in taken)
        own = [h for h in taken if not any(h[1] < end and h[2] > start for start, end in self.spoke)]
        return " ".join(h[0] for h in taken).strip(), " ".join(h[0] for h in own).strip()

    async def _delegate_soon(self, did: str, at: float | None) -> None:
        await asyncio.sleep(DELEGATION_SETTLE_S)
        await self.delegate(did, at)

    async def delegate(self, did: str, at: float | None = None) -> None:
        """The request is read from what was heard, never from the voice's own account of it."""
        if self.closed or self.goodbye:
            return
        said, own = self.take_request(at)
        # Only the person's own words, never what the voice said back, and all of them: "don't" may be lost in the echo.
        if spoken_hang_up(own) and spoken_hang_up(said):
            self.goodbye = True
            self.append("instructions", LIVE_COPY["goodbye"], did)
            await asyncio.sleep(GOODBYE_S)
            self.on_end()
        elif not said and self.last_answer and time.monotonic() - self.last_answer_at < 30:
            # the voice delegated again with nothing new said: it took the answer for a question. Hand it the answer again.
            self.mark("voice delegated again with no new words: result given to it again")
            self.append("instructions", LIVE_COPY["sayResult"] + " ".join(self.last_answer), did)
        elif not said:
            self.append("instructions", LIVE_COPY["notHeard"], did)
        else:
            self.mark(f"request taken ({len(said.split())} words), working note sent")
            self.append("thinking", LIVE_COPY["working"], did)
            self._spawn(self._work(said, did))

    async def _work(self, said: str, did: str) -> None:
        if not self.jobs:
            self.work_started = self.last_status = time.monotonic()
        self.jobs += 1
        self._voice(self.voice_speaking)              # the bot thinks while the work runs
        try:
            async with self.work_lock:      # one request at a time, in the order asked
                reply = "" if self.closed else await self.handle(said)
        except Exception as exc:            # noqa: BLE001 — the voice must hear something
            reply = f"That could not be done just now: {str(exc)[:200]}"
        finally:
            self.jobs -= 1
            self._voice(self.voice_speaking)
        self.last_activity = time.monotonic()
        self.mark("answer ready, handed to the voice")
        if self.goodbye or self.closed:
            return
        chunks = spoken_chunks(reply) or ["I'm done, but there is nothing to say about it."]
        self.last_answer, self.last_answer_at = chunks, time.monotonic()
        for chunk in chunks:
            self.append("commentary", chunk, did)

    async def _watch(self) -> None:
        """Quiet status notes while work runs; hangs up a call nobody has used for a while."""
        while not self.closed:
            await asyncio.sleep(1)
            now = time.monotonic()
            if self.jobs:
                self.last_activity = now
                if now - self.last_status >= STATUS_EVERY_S:
                    self.last_status = now
                    worked = int(now - self.work_started)
                    took = f"{worked // 60} min {worked % 60} s" if worked >= 60 else f"{worked} s"
                    self.append("thinking", f"Status note, do not announce it: you are still working on it ({took} so far).")
            elif now - self.last_activity >= IDLE_MINUTES * 60:
                self.on_end()
