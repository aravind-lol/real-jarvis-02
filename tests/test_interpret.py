"""Messy speech the fixed rules still understand (the cloud interpreter that restated the rest is gone: MausBot
is the brain now)."""

from jarvis.conversation import route_all
from jarvis.tools import parse_when


def test_put_on_music_on_spotify_is_not_typing(settings):
    steps = route_all("can you put on some run it up by hanumankind on spotify", settings)
    assert steps[0] == ("web_search", {"query": "run it up by hanumankind", "site": "spotify web", "media": True})


def test_filler_in_reminder_times():
    assert parse_when("in like half an hour") and parse_when("at around 5 pm") and parse_when("in about 10 minutes")
