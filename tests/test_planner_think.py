"""Which requests are jobs with several steps: those go to the brain (MausBot) whole, in the person's own words,
instead of being half done by the fixed rules."""
import pytest

from jarvis import planner
from jarvis.conversation import route_all


# ---------- when to plan ----------
@pytest.mark.parametrize("text", [
    "research cheap flights to Goa, put the best 3 in notepad and remind me tomorrow at 9 to book",
    "find the best budget laptop under 50000 and write a comparison in notepad",
    "can you check amazon.in for a 1tb ssd under 6000 and tell me the best rated one",
    "look up the weather and then set a timer for 10 minutes",
    "play big dawgs on spotify and then turn the volume to 40",
])
def test_these_get_a_plan(settings, text):
    settings.update({"shortcut_dirs": []})
    assert planner.wants_plan(text, route_all(text, settings))


@pytest.mark.parametrize("text", [
    "open notepad and type hello", "search lofi on youtube and play it", "open chrome and open whatsapp",
    "what is the capital of france", "open youtube and search for lofi beats and play the first video",
])
def test_these_dont(settings, text):
    settings.update({"shortcut_dirs": []})
    assert not planner.wants_plan(text, route_all(text, settings))


def test_explicit_plan_phrases():
    assert planner.plan_request("plan: compare iphone 16 and pixel 9 then tell me which to buy") == \
        "compare iphone 16 and pixel 9 then tell me which to buy"
    assert planner.plan_request("Can you handle this for me: book a table") == "book a table"
    assert planner.plan_request("what's the plan") is None


