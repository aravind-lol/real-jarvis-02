"""Groq cloud speech: used when it works, local fallback when it doesn't. Fake network only (httpx.MockTransport)."""

import httpx
import numpy as np

from jarvis.cloud import CloudSTT
from jarvis.interfaces import Transcript


class LocalSTT:
    def transcribe(self, pcm, hint=""):
        return Transcript("play run it up by humankind", 0.7, 1.0)


def test_cloud_stt_used_and_falls_back():
    stt = CloudSTT(LocalSTT(), "gsk_test")

    def ok(req):
        assert b"whisper-large-v3-turbo" in req.content and b"RIFF" in req.content      # a real WAV goes up
        return httpx.Response(200, json={"text": " Play Run It Up by Hanumankind.",
                                         "segments": [{"avg_logprob": -0.1, "no_speech_prob": 0.01}]})
    stt.client = httpx.Client(transport=httpx.MockTransport(ok))
    t = stt.transcribe(np.zeros(16000, np.int16))
    assert t.text == "Play Run It Up by Hanumankind." and t.confidence > 0.85 and stt.last_source == "cloud"

    def down(req):
        return httpx.Response(503)
    stt = CloudSTT(LocalSTT(), "gsk_test")
    stt.client = httpx.Client(transport=httpx.MockTransport(down))
    assert stt.transcribe(np.zeros(16000, np.int16)).text == "play run it up by humankind" and stt.last_source == "local"


