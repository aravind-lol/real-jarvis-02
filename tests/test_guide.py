"""Which requests ask for a guide ("guide me to change my wallpaper"). The request itself is handed to the brain
(MausBot); Spidey's own on-screen guide, which needed a cloud model, is gone."""

import pytest

from jarvis.conversation import route_all


# ---------- what starts it ----------
@pytest.mark.parametrize("text, goal", [
    ("guide me to change my wallpaper", "change my wallpaper"),
    ("Spidey, can you walk me through turning on night light?", "turning on night light"),
    ("where do I click to change the language", "change the language"),
    ("how do I add a printer on my laptop", "add a printer"),
    ("how can i turn off notifications here", "turn off notifications"),
    ("show me where to find bluetooth settings", "find bluetooth settings"),
])
def test_guide_routes(settings, text, goal):
    assert route_all(text, settings) == [("guide", {"goal": goal})]


@pytest.mark.parametrize("text", ["how do i make pasta", "guide", "show me a picture of a guide dog", "what's a walkthrough",
                                  "take me to sound settings"])
def test_not_a_guide(settings, text):
    assert not any(n == "guide" for n, _ in (route_all(text, settings) or []))


def test_stop_route(settings):
    assert route_all("stop guiding", settings) == [("guide_stop", {})]


def test_calling_it_by_name_still_routes(settings):
    """'Jarvis, …' was always dropped before routing; after the rename 'Spidey, …' wasn't (found 27 Oct)."""
    assert route_all("Spidey, open youtube", settings) == route_all("open youtube", settings)
    assert route_all("spidy play lofi on the tv", settings) == [("tv_show", {"what": "lofi"})]


