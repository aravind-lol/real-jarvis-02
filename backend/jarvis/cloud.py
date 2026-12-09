"""Free cloud speech (Groq's free tier, no card): Whisper large for hearing you, Orpheus for speaking.

Both are optional and wrap the local models: when there's no key, no internet, Groq is down or the free limits run out,
JARVIS quietly uses the local faster-whisper / Piper voices instead, then retries the cloud a little later.
What goes to Groq: the audio of what you said after the hotkey (or wake word) and the replies to be spoken. Nothing else.
The brain is MausBot (mausbot.py), not Groq.
"""
from __future__ import annotations

import io
import logging
import math
import os
import re
import time
import wave

import httpx
import numpy as np

from .interfaces import Transcript

log = logging.getLogger("jarvis.cloud")
GROQ = "https://api.groq.com/openai/v1"


def groq_key() -> str:
    return os.environ.get("GROQ_API_KEY", "").strip()


class _Breaker:
    """After a failure, skip the cloud for a while (longer when the free limit is used up)."""

    def __init__(self):
        self.until = 0.0
        self.reason = ""

    def ok(self) -> bool:
        return time.monotonic() >= self.until

    def trip(self, reason: str, seconds: float) -> None:
        self.until, self.reason = time.monotonic() + seconds, reason
        log.warning("cloud off for %.0fs: %s", seconds, reason)

    def wait_for(self, resp: httpx.Response) -> float:
        if resp.status_code == 429:                       # free limit: wait as long as Groq says
            try:
                return min(3600.0, float(resp.headers.get("retry-after", "30")))
            except ValueError:
                return 30.0
        return 20.0 if resp.status_code >= 500 else 300.0  # 401/403/400: probably the key or the request


class CloudSTT:
    """Groq Whisper (large-v3-turbo): much better with names ("Hanumankind", not "humankind"). Local on failure."""

    def __init__(self, local, key: str, model: str = "whisper-large-v3-turbo"):
        self.local, self.key, self.model_name = local, key, model
        self.model = getattr(local, "model", None)
        self.client = httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0))
        self.breaker = _Breaker()
        self.last_source = "local"

    def transcribe(self, pcm16k: np.ndarray, hint: str = "") -> Transcript:
        if self.key and self.breaker.ok() and len(pcm16k) > 1600:
            t0 = time.perf_counter()
            try:
                buf = io.BytesIO()
                with wave.open(buf, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(16000)
                    w.writeframes(pcm16k.astype(np.int16).tobytes())
                data = {"model": self.model_name, "language": "en", "response_format": "verbose_json", "temperature": "0"}
                if hint:
                    data["prompt"] = hint[:800]
                r = self.client.post(f"{GROQ}/audio/transcriptions", headers={"Authorization": f"Bearer {self.key}"},
                                     data=data, files={"file": ("speech.wav", buf.getvalue(), "audio/wav")})
                if r.status_code == 200:
                    body = r.json()
                    segs = body.get("segments") or []
                    text = (body.get("text") or "").strip()
                    if segs:
                        logp = sum(s.get("avg_logprob", 0.0) for s in segs) / len(segs)
                        no_speech = max(s.get("no_speech_prob", 0.0) for s in segs)
                        confidence = max(0.0, min(1.0, math.exp(logp))) * (1.0 - no_speech * 0.5)
                    else:
                        confidence = 0.9 if text else 0.0
                    self.last_source = "cloud"
                    return Transcript(text=text, confidence=confidence, seconds=time.perf_counter() - t0)
                self.breaker.trip(f"STT HTTP {r.status_code}", self.breaker.wait_for(r))
            except Exception as exc:                       # offline, timeout…
                self.breaker.trip(f"STT {type(exc).__name__}", 30.0)
        self.last_source = "local"
        return self.local.transcribe(pcm16k, hint)


# Orpheus performs these instead of reading them (tested 27 Oct by synthesising, then transcribing with Whisper:
# against a plain 2.9 s line, [laugh] +1.4 s, [chuckle] +0.9 s, [sigh] +1.3 s of sound with no words; [cheerful] made
# it brighter and quicker; [gasp] did next to nothing, so it isn't used). The text you see keeps "Haha"; only what the
# cloud voice is given changes. One cue per sentence, never the local voice (Piper would read "[laugh]" out).
_CUES = [
    (re.compile(r"^(?:ha(?:ha)+|lol|lmao)\b[\s,!.]*", re.I), "[laugh] "),
    (re.compile(r"^(?:heh|he(?:he)+|hah)\b[\s,!.]*", re.I), "[chuckle] "),
    (re.compile(r"^(?:\*?sighs?\*?)\b[\s,!.]*", re.I), "[sigh] "),
    (re.compile(r"^(?=(?:ugh+|oof|phew|ah man|aw+ man)\b)", re.I), "[sigh] "),
    (re.compile(r"^(?=(?:no way|wow|whoa|yay|woo+|let'?s go|congrats|congratulations|amazing|awesome)\b)", re.I),
     "[cheerful] "),
]


def vocal_cues(text: str) -> str:
    """'Haha, the classic.' → '[laugh] the classic.'; 'Ugh, that's rough.' → '[sigh] Ugh, that's rough.'"""
    for pattern, cue in _CUES:
        if pattern.match(text):
            rest = pattern.sub("", text, count=1)
            return cue + (rest[:1].upper() + rest[1:] if rest else "")
    return re.sub(r"(?<=[,.!?] )(?:ha(?:ha)+|lol)\b[,!.]*\s*", "[laugh] ", text, count=1, flags=re.I)


class CloudTTS:
    """Groq's Orpheus voice (much more natural than Piper) for chat replies; the local voice for short command
    confirmations ("Opening Spotify."), which must be instant, and whenever the free limit (~100 a day) runs out.

    kind() says what's being spoken right now: "chat" (the brain's reply) or "tool" (a command result)."""

    sample_rate = 24000                                    # Orpheus' rate; the local voice is resampled to match

    def __init__(self, local, key: str, voice: str = "troy", model: str = "canopylabs/orpheus-v1-english", kind=None,
                 cues=None):
        self.local, self.key, self.voice, self.model = local, key, voice, model
        self.cues = cues or (lambda: True)                 # settings "voice_cues": laugh / sigh / cheerful in the voice
        self.voice_name = getattr(local, "voice_name", "")
        self.kind = kind or (lambda: "chat")
        self.client = httpx.Client(timeout=httpx.Timeout(10.0, connect=3.0))
        self.breaker = _Breaker()
        self.last_source = "local"

    def set_rate(self, rate: float) -> None:
        if hasattr(self.local, "set_rate"):
            self.local.set_rate(rate)

    def synthesize(self, text: str) -> np.ndarray:
        from .components import normalize_for_speech
        spoken = normalize_for_speech(text)
        if not spoken:
            return np.zeros(0, np.int16)
        if self.key and self.breaker.ok() and self.kind() == "chat":
            try:
                r = self.client.post(f"{GROQ}/audio/speech", headers={"Authorization": f"Bearer {self.key}"},
                                     json={"model": self.model, "input": (vocal_cues(spoken) if self.cues() else spoken)[:1000],
                                           "voice": self.voice,
                                           "response_format": "wav"})
                if r.status_code == 200:
                    pcm = _wav_pcm(r.content)
                    if pcm is not None and len(pcm):
                        self.last_source = "cloud"
                        return pcm
                    self.breaker.trip("TTS returned no audio", 60.0)
                else:
                    self.breaker.trip(f"TTS HTTP {r.status_code}: {r.text[:120]}", self.breaker.wait_for(r))
            except Exception as exc:
                self.breaker.trip(f"TTS {type(exc).__name__}", 30.0)
        self.last_source = "local"
        audio = self.local.synthesize(text)
        rate = getattr(self.local, "sample_rate", self.sample_rate)
        if rate != self.sample_rate and len(audio):          # Piper is 22.05 kHz: match the speaker's 24 kHz
            n = int(len(audio) * self.sample_rate / rate)
            audio = np.interp(np.arange(n) * (rate / self.sample_rate), np.arange(len(audio)),
                              audio.astype(np.float32)).astype(np.int16)
        return audio


def _wav_pcm(data: bytes) -> np.ndarray | None:
    """16-bit PCM samples from a WAV. Groq streams it, so the header's length fields are bogus: find 'data' and
    take everything after it."""
    if data[:4] != b"RIFF":
        return None
    i = data.find(b"data", 12)
    if i < 0:
        return None
    body = data[i + 8:]
    return np.frombuffer(body[: len(body) // 2 * 2], np.int16).copy()


