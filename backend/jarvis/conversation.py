"""Conversation state + replies: Spidey's command rules, tools and confirmations, with MausBot (mausbot.py) as the
brain for everything the rules don't handle."""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
import uuid
from urllib.parse import urlparse
from datetime import datetime
from typing import AsyncIterator

from .config import DATA_DIR, Settings
from .mausbot import MausBot
from .tools import APP_ALIASES, ToolBox, ToolResult, normalize_name
from .untrusted import FENCE_RULE, SAY_INJECTION, clean_label, flag_injection, strip_urls, untrusted

YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|ok|okay|go ahead|do it|please do|confirm|affirmative|that one|this one|"
                 r"the first one|first one|open it|that's it|correct|right)\b", re.I)
# A send / buy / delete / press asks for a whole-sentence yes: "ok", "sure" or "right, so anyway..." never count.
STRICT_YES = re.compile(r"^\W*(yes|yeah|yep|yup|confirm|do it|go ahead|please do|send it|post it|press it)\W*$", re.I)
SAY_TIMED_OUT = "That question timed out, so I didn't do it. Ask again if you still want it."
SAY_CHANGED = "That window changed since I asked, so I didn't press it."
# "resume" lifts the kill switch, but only these words typed or said by the person (never a model's or a page's text)
_RESUME_BARE = re.compile(r"^\W*(?:(?:ok(?:ay)?|jarvis|please)\W+)*(?:resume|start again|you can act again)\W*$", re.I)
# Typing mode: "type" on its own (or "start typing", "dictation", "type in notepad") → everything after it is typed, word
# for word, until "end". Enter is never pressed in typing mode.
_TYPING_START = re.compile(r"^\W*(?:(?:hey\s+)?jarvis\W+)?(?:please\s+)?(?:(?:start|begin)\s+(?:typing|dictation|dictating)|"
                           r"typing\s+mode(?:\s+on)?|dictation(?:\s+mode)?(?:\s+on)?|dictate|type|write)"
                           r"(?:\s+(?:it|something|this|for me))?"
                           r"(?:\s+(?:in|into|on)\s+(?:the\s+)?(?P<app>[a-z0-9][a-z0-9 .+-]{1,30}?)(?:\s+app)?)?\W*$", re.I)
_TYPING_END = re.compile(r"^\W*(?:(?:ok(?:ay)?|jarvis)\W+)*(?:end|the end|end typing|end dictation|stop typing|"
                         r"stop dictation|typing mode off|dictation off|done typing|finish typing|exit typing)\W*$", re.I)
_TYPING_END_HEARD = re.compile(r"^\W*(?:and|ends?|ended)\W*$", re.I)   # how speech-to-text often writes a lone "end"
TYPING_IDLE_S = 180               # typing mode switches itself off after this long with nothing to type
NO = re.compile(r"^\W*(no|nope|nah|don't|do not|cancel|stop|never mind|negative)\b", re.I)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
# Spoken as the brain itself, in the first person: talking to Spidey is talking to your MausBot bot.
SAY_BRAIN = {
    "done": "Done, sir, though I've nothing to add.",
    "working": "I'm on it, sir. It's taking a little while, so I'll tell you the moment it's done.",
    "needs_approval": "I need your OK for that first, sir. It's waiting in the MausBot window.",
    "not_set_up": "My brain isn't connected yet. Run setup.bat and give it your MausBot Bot API address and key.",
    "offline": "I can't wake my brain up, sir. MausBot didn't start; the reason is in the MausBot launch log.",
    "refused": "MausBot turned down my key, sir. Run setup.bat and check the Bot API key.",
    "error": "Sorry, sir, I lost my train of thought there. Try me again?",
    "no_brain": "Sorry, I can only take messages from my owner on this line.",
}
# Requests whose answer is the brain's: MausBot gets the person's own words for them.
BRAIN_TOOLS = frozenset({"think", "plan", "plan_stop", "plan_status", "research", "research_stop", "research_status",
                         "browser_task", "guide", "web_answer", "remember", "recall", "forget", "forget_all", "draw"})
FOLLOW_S = 30 * 60                # a long or waiting MausBot job is followed this long, then left to MausBot's window
BUSY_S = 2.5                      # MausBot saying "working" faster than this means the thread was already busy
QUICK_S = 1.5                     # no answer by then: a short "one moment" instead of silence (voice only)
HOLD_ON = ("One moment, sir.", "Let me think.", "Just a second, sir.", "Give me a moment.")
_ASK_STATUS = re.compile(r"\b(?:what|which)\b.{0,25}\b(?:working|doing|busy)\b|\bon what\b.{0,25}\bworking\b|"
                         r"\b(?:any|an)\s+update\b|\b(?:progress|status)\b|\bis it (?:done|ready|finished)\b|"
                         r"\bstill working\b|\bhow(?:'s| is) it going\b", re.I)
_TEAM_STATUS = re.compile(r"\b(?:team|everyone|every bot|all (?:the |my )?bots|the bots|other bots)\b", re.I)
_APPROVE = re.compile(r"^\W*(?:ok(?:ay)?|yes|yeah|yep|sure|approve(?:d)?|go ahead|do it|allow(?:ed)?|fine|go)\b[\w\s]{0,20}$",
                      re.I)
WARM_IDLE_S = 45                  # a MausBot thread idle this long answers its next message slowly (about 9-17 s, not 2 s)
WARM_TEXT = "[Spidey is starting a live call with the user. Reply with the single word: ready.]"


# Requests JARVIS can't do: answer honestly, and offer the nearest thing it can do (asked as a yes/no).
CANT_DO = [
    (r"\b(?:shut\s*down|switch off|turn off|power off|power down|restart|reboot|hibernate|log\s*off|sign\s*out)\b.*"
     r"\b(?:laptop|computer|pc|system|windows|machine)\b|^(?:shut\s*down|restart|reboot)\b",
     "I can't shut down or restart the laptop. I can lock the screen though. Want me to?",
     ("run_command", {"name": "lock screen"})),
    (r"\b(?:wi-?fi|bluetooth|airplane mode|night light|battery saver)\b",
     "I can't change settings like that yet. I can change the volume and the screen brightness though.", None),
    (r"^(?:close|quit|exit|kill)\s+(?!(?:this\s+|the\s+)?tab\b)(?:it|that|this|the app|[a-z0-9 ]+)$",
     "I can't close apps yet. I can close tabs in my browser window though.", None),
    (r"\b(?:weather|forecast|temperature outside|will it rain|is it raining)\b",
     "I can't check live weather myself, but I can look it up on Google. Want me to?", "SEARCH_TEXT"),
    (r"\b(?:latest news|news today|today'?s news|live score|cricket score|stock price|share price|bitcoin price)\b",
     "I can't see live news or prices, but I can search Google for that. Want me to?", "SEARCH_TEXT"),
    # Reading someone's messages/mail: JARVIS can't see app contents. Offer to open the app instead.
    (r"\b(?:read|check|see|show)\b.*\b(?:messages?|texts?|chats?|e-?mails?|mails?|inbox|notifications?|dms?)\b"
     r"(?!.*\b(?:page|tab|screen)\b)",
     "I can't read your {app} messages myself. I can open {app} in my browser window so you can check. Want me to?", "MSG_APP"),
    (r"^(?:call|ring|dial|phone|video call)\s+(?!it\b|that\b|this\b)(?:my\s+|to\s+)?[a-z]+(?:\s+[a-z]+)?$|"
     r"\b(?:make|place)\s+a\s+(?:phone\s+|video\s+)?call\b",
     "I can't make phone calls from here. I can open WhatsApp in my browser window so you can call from there. Want me to?",
     ("open_website", {"url": "whatsapp"})),
    (r"^(?:write|send|compose|draft|reply to)\b.*\b(?:e-?mails?|mails?|gmail)\b",
     "I can't send emails for you. I can open Gmail in my browser window so you can write it. Want me to?",
     ("open_website", {"url": "gmail"})),
    (r"^(?:post|upload|share|tweet)\b.*\b(?:story|stories|post|reel|photo|pic|picture|video|status|tweet)\b|"
     r"^(?:like|comment on|follow)\s+(?:the|this|my|his|her)\b",
     "I can't post or react on social media for you. I can open {app} in my browser window so you can. Want me to?", "SOCIAL"),
    (r"^(?:delete|erase|wipe|format|uninstall|install|rename|move)\b(?!\s+(?:the\s+)?(?:last\s+)?(?:word|letter|text)\b)",
     "I can't delete, format, move or install anything. That's on purpose, so nothing gets lost by accident. "
     "I can open File Explorer so you can do it yourself. Want me to?", ("open_app", {"name": "file explorer"})),
    (r"\b(?:convert|exchange rate|conversion rate)\b.*\b(?:dollars?|usd|euros?|pounds?|yen|dirhams?|rupees?|inr|bitcoin)\b|"
     r"\bhow much is\b.*\b(?:dollars?|usd|euros?|pounds?|yen|dirhams?)\b.*\b(?:in|to)\s+(?:rupees?|inr)\b",
     "I can't check live exchange rates, but I can search Google for it. Want me to?", "SEARCH_TEXT"),
    (r"^(?:order|buy|purchase|book|pay)\b(?!\s+(?:of|in|attention|a visit)\b)(?!.*\b(?:is|are|was)\b)",
     "I can't place orders or pay for things. I can open {app} so you can do it yourself. Want me to?", "ORDER"),
]
MSG_APPS = [(r"\b(?:e-?mails?|mails?|inbox|gmail)\b", "gmail", "Gmail"), (r"\b(?:insta\w*|dms?)\b", "instagram", "Instagram"),
            (r"\btelegram\b", "telegram", "Telegram"), (r"\blinked\s*in\b", "linkedin", "LinkedIn"), (r".", "whatsapp", "WhatsApp")]
SOCIAL_APPS = [(r"\b(?:insta\w*|reels?)\b", "instagram", "Instagram"), (r"\b(?:facebook|fb)\b", "facebook", "Facebook"),
               (r"\b(?:twitter|tweet|x)\b", "twitter", "X"), (r"\blinked\s*in\b", "linkedin", "LinkedIn"),
               (r"\b(?:youtube|video)\b", "youtube", "YouTube"), (r"\bwhatsapp\b", "whatsapp", "WhatsApp")]
ORDER_SITES = [(r"\b(?:swiggy|food|pizza|burger|biryani|dinner|lunch)\b", "swiggy", "Swiggy"), (r"\bzomato\b", "zomato", "Zomato"),
               (r"\bflipkart\b", "flipkart", "Flipkart"), (r"\b(?:amazon|buy|purchase)\b", "amazon", "Amazon")]


def _cant_offer(t: str, reply: str, offer):
    """Fill in a CANT_DO reply's {app} and offer from what the user actually asked."""
    if offer == "SEARCH_TEXT":
        q = re.sub(r"^(?:what(?:'s| is)|how(?:'s| is)|tell me|show me|check|give me)\s+(?:the\s+)?", "", t).strip(" ?")
        return reply, ("web_search", {"query": q or t})
    if offer == "MSG_APP":
        key, name = next((k, n) for p, k, n in MSG_APPS if re.search(p, t))
        return reply.format(app=name), ("open_website", {"url": key})
    if offer == "SOCIAL":
        key, name = next(((k, n) for p, k, n in SOCIAL_APPS if re.search(p, t)), ("instagram", "Instagram"))
        return reply.format(app=name), ("open_website", {"url": key})
    if offer == "ORDER":
        hit = next(((k, n) for p, k, n in ORDER_SITES if re.search(p, t)), None)
        if hit:
            return reply.format(app=hit[1]), ("open_website", {"url": hit[0]})
        return "I can't place orders or pay for things. I can search Google for it so you can do it yourself. Want me to?", \
            ("web_search", {"query": re.sub(r"^(?:order|buy|purchase|book|pay)\s+(?:me\s+)?", "", t)})
    return reply, offer
QUESTION_START = re.compile(r"^(?:how|what|why|when|where|who|which|should|shall|would|is it|are|does|do i|can i|could i|"
                            r"i think|i'll|i will|i might|i'm going to|i am going to|i want to|i wanna)\b")


SEARCH_SITES = {"youtube", "amazon", "flipkart", "wikipedia", "github", "google", "spotify web", "google maps", "reddit",
                "instagram", "swiggy"}

_FILLER = re.compile(r"^(?:so|okay|ok|yeah|yes|yep|cool|well|um+|uh+|hey|hi|hello|no|nah|alright|right|now|just|please|"
                     r"jarvis|spidey|spidy|can you hear me|are you (?:still )?there|are you listening|can you|could you|would you|will you|i want you to|i need you to|i'd like you to|"
                     r"go ahead and|i said|i asked you to)\b[\s,.!?]*", re.I)
BROWSERS = r"(?:google\s+)?chrom(?:e|a|e\s+bed)|microsoft\s+edge|edge|firefox|brave|(?:the\s+|my\s+)?browser"
OPEN_VERB = r"(?:open(?:\s+up)?|launch|start|go\s+to|pull\s+up|bring\s+up|show\s+me)"


def clean_command(text: str) -> str:
    """'So, okay. Can you open up WhatsApp?' → 'open up whatsapp'."""
    t = re.sub(r"[.!?]+$", "", text.strip().lower())
    prev = None
    while prev != t:
        prev, t = t, _FILLER.sub("", t).strip(" ,.")
        t = re.sub(rf"\b{OPEN_VERB}\s+(?:and\s+)?(?={OPEN_VERB}\b)", "", t)         # "open and open up X" → "open up X"
        t = re.sub(r"\s+(?:in|on|with|using|inside)(?:\s+(?:the|a|my))?$", "", t)  # cut off: "open X in the"
    # Self-correction: "open notepad, no, calculator" / "open vs code. actually no, open cursor" → the last version wins.
    marks = list(re.finditer(r"(?:\bactually,?\s+no\b|\bno,?\s+wait\b|\bwait,?\s+no\b|\bno,?\s+no\b|\bsorry\b|"
                             r"[,.]\s*no\b|\bi mean\b|\binstead\b)(?:[\s,.]*\b(?:wait|actually|sorry|i mean)\b)*[\s,.]*", t))
    if marks:
        before, after = t[:marks[-1].start()], t[marks[-1].end():].strip(" ,.")
        if after:
            verb = re.match(rf"^(?:{OPEN_VERB}|search(?:\s+for)?|play|type)\b", before.strip())
            if verb and not re.match(rf"^(?:{OPEN_VERB}|search|play|type|click)\b", after):
                after = f"{verb.group(0)} {after}"
            t = after
            prev = None
            while prev != t:
                prev, t = t, _FILLER.sub("", t).strip(" ,.")
    return t


def _browser(word: str | None) -> str | None:
    if not word:
        return None
    w = word.lower()
    return "chrome" if "chrom" in w else "edge" if ("edge" in w or "browser" in w or "internet" in w) else \
        "firefox" if "firefox" in w else "brave" if "brave" in w else None


SITE_NAMES = r"youtube|you tube|amazon|flipkart|wikipedia|github|google|spotify|google maps|maps|reddit|instagram|insta|swiggy"
BROWSER_WORDS = {"browser", "the browser", "web browser", "internet", "edge", "microsoft edge", "edge browser", "jarvis edge"}
_ORD = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "fifth": 4, "last": -1}


def _site(word: str) -> str:
    w = word.lower().strip()
    return {"you tube": "youtube", "maps": "google maps", "spotify": "spotify web", "insta": "instagram"}.get(w, w)


def _clean_query(q: str) -> str:
    q = re.sub(r"^(?:the\s+)?(?:videos?|songs?|clips?|results?)\s+(?:of|for|about|on)\s+", "", q.strip())
    q = re.sub(r"\s+and\s+(?:explain|tell me|show me).*$", "", q)
    return re.sub(r"^(?:for|the|a|an|some|about)\s+", "", q).strip(" .,")


_N = r"(\d{1,3})\s*(?:%|percent|per cent)?"      # unnamed: it appears twice in one pattern


def route_system(t: str) -> list[tuple[str, dict]] | None:
    """Laptop volume and screen brightness: 'turn it up', 'volume to 40', 'mute the laptop', 'dim the screen'."""
    if re.search(r"\b(?:brightness|screen|display)\b", t):
        m = re.search(rf"\bbrightness\s+(?:to|at|on)?\s*{_N}$|^(?:set|put|change|make|turn)\s+(?:the\s+)?(?:screen\s+)?"
                      rf"brightness\s+(?:to|at|on)?\s*{_N}$", t)
        if m:
            return [("system_brightness", {"action": "set", "value": int(next(g for g in m.groups() if g))})]
        if re.search(r"\b(?:max(?:imum)?|full|100)\s+brightness\b|\bbrightness\s+(?:to\s+)?(?:max|full)\b", t):
            return [("system_brightness", {"action": "set", "value": 100})]
        if re.search(r"^what(?:'s| is)\s+the\s+(?:screen\s+)?brightness", t):
            return [("system_brightness", {"action": "get"})]
        lot = 30 if re.search(r"\ba lot\b|\bway\b", t) else 15
        if re.search(r"\b(?:brightness|screen)\s+up\b|\b(?:increase|raise|turn up|bump up)\s+(?:the\s+)?(?:screen\s+)?"
                     r"brightness\b|\b(?:brighter|brighten)\b", t):
            return [("system_brightness", {"action": "up", "value": lot})]
        if re.search(r"\b(?:brightness|screen)\s+down\b|\b(?:decrease|lower|reduce|turn down)\s+(?:the\s+)?(?:screen\s+)?"
                     r"brightness\b|\b(?:darker|dimmer|dim)\b", t):
            return [("system_brightness", {"action": "down", "value": lot})]
    if re.match(r"^(?:mute|silence)\s+(?:the\s+)?(?:laptop|computer|pc|system|volume|speakers?|everything|all (?:the )?sound)$|"
                r"^turn\s+(?:the\s+)?(?:sound|volume)\s+off$", t):
        return [("system_volume", {"action": "mute"})]
    if re.match(r"^unmute\s+(?:the\s+)?(?:laptop|computer|pc|system|volume|speakers?|everything|sound)$|"
                r"^turn\s+(?:the\s+)?(?:sound|volume)\s+(?:back\s+)?on$", t):
        return [("system_volume", {"action": "unmute"})]
    if not re.search(r"\b(?:volume|sound|louder|quieter|softer|loud|turn it up|turn it down)\b", t):
        return None
    m = re.search(rf"\b(?:volume|sound)\s+(?:to|at|on)?\s*{_N}$|^(?:set|put|change|make|turn)\s+(?:the\s+)?(?:volume|sound)"
                  rf"\s+(?:to|at|on)?\s*{_N}$", t)
    if m:
        return [("system_volume", {"action": "set", "value": int(next(g for g in m.groups() if g))})]
    if re.search(r"\b(?:max(?:imum)?|full)\s+(?:volume|sound)\b|\b(?:volume|sound)\s+(?:to\s+)?(?:max|full)\b", t):
        return [("system_volume", {"action": "set", "value": 100})]
    if re.search(r"^(?:what(?:'s| is)\s+the\s+volume|how loud is it)\b", t):
        return [("system_volume", {"action": "get"})]
    lot = 25 if re.search(r"\ba lot\b|\bway\b|\breally\b", t) else 10
    if re.search(r"^(?:turn|crank|bring|put|pump)\s+(?:the\s+)?(?:volume|sound|it|music)\s+up\b|\b(?:volume|sound)\s+up\b|"
                 r"\b(?:increase|raise)\s+(?:the\s+)?(?:volume|sound)\b|\blouder\b", t):
        return [("system_volume", {"action": "up", "value": lot})]
    if re.search(r"^(?:turn|bring|put)\s+(?:the\s+)?(?:volume|sound|it|music)\s+down\b|\b(?:volume|sound)\s+down\b|"
                 r"\b(?:decrease|lower|reduce)\s+(?:the\s+)?(?:volume|sound)\b|\b(?:quieter|softer)\b", t):
        return [("system_volume", {"action": "down", "value": lot})]
    return None


def route_form(t: str) -> list[tuple[str, dict]] | None:
    """Forms and multi-step web tasks, checked before plain 'type …' so 'type Yash in the name field' fills that field."""
    # Several steps on a page: the browser agent ("fill this form", "on this site, sign up with my details")
    if re.match(r"^(?:(?:fill|fill in|fill out|fill up|complete|do)\s+(?:this|the|that)\s+(?:form|sign ?up|application|"
                r"registration)\b.*|(?:on|in)\s+(?:this|the)\s+(?:page|site|website|browser|tab)\b,?\s+.+|"
                r"do this in the browser:?\s+.+|(?:sign up|register|create an account)\s+(?:on|for|at|with)\b.+)$", t):
        return [("browser_task", {"goal": t})]
    # One field at a time: "type Yash in the name field", "fill email with x@y.com", "choose India from the country list"
    m = re.match(r"^(?:type|enter|put|write|fill(?:\s+in)?)\s+(?P<v>.+?)\s+(?:in|into|as|for)\s+(?:the\s+|my\s+)?"
                 r"(?P<f>[a-z0-9' -]+?)\s+(?:field|box|input|section|column)$", t) or \
        re.match(r"^(?:fill|fill in|set|put)\s+(?:the\s+|my\s+)?(?P<f>[a-z0-9' -]+?)(?:\s+field|\s+box)?\s+(?:with|to|as)\s+"
                 r"(?P<v>.+)$", t)
    if m and not re.match(r"^(?:set|put)\s+(?:the\s+)?(?:volume|brightness|timer|alarm|reminder)\b", t) and \
            m.group("f").strip() not in ("search", "search bar", "search box", "message", "message box", "comment", "chat"):
        return [("browser_fill", {"field": m.group("f").strip(), "value": m.group("v").strip(" '\"“”")})]
    m = re.match(r"^(?:select|choose|pick)\s+(?P<v>.+?)\s+(?:in|from|for)\s+(?:the\s+)?(?P<f>[a-z0-9' -]+?)"
                 r"(?:\s+(?:dropdown|drop down|list|menu|options?|field))$", t)
    if m:
        return [("browser_fill", {"field": m.group("f").strip(), "value": m.group("v").strip()})]
    m = re.match(r"^(?P<a>tick|check|untick|uncheck)\s+(?:the\s+)?(?P<l>.+?)\s+(?:box|checkbox|check box|option)$", t)
    if m:
        return [("browser_check", {"label": m.group("l"), "on": m.group("a") in ("tick", "check")})]
    return None


# Reading the current window ("what's on my screen", "read this error"): only ever started by these exact words, typed or
# said by the person. Nothing read from a screen or a page is ever fed back into this router (see tests).
_SCREEN_APPS = {"notepad", "word", "excel", "powerpoint", "vs code", "code", "cursor", "calculator", "paint", "file explorer",
                "explorer", "spotify", "whatsapp", "discord", "teams", "outlook", "notes", "onenote", "vlc", "slack",
                "telegram", "sticky notes", "chrome", "settings", "task manager"}
_ERRORISH = {"error", "dialog", "message", "popup", "pop up", "alert", "warning"}
_NOUN = r"(?P<n>window|screen|app|error|dialog|message|popup|pop up|alert|warning)"
_IN_APP = r"(?:\s+(?:in|on|of)\s+(?:the\s+|my\s+)?(?P<app>[a-z0-9][a-z0-9 .+#-]{1,30}?)(?:\s+(?:window|app))?)?"
_LOOK_OFF = re.compile(r"^(?:stop|quit|don'?t)\s+(?:you\s+)?(?:looking|look|reading|read)\s+(?:at\s+)?(?:my|the)\s+"
                       r"(?:screen|windows?|display)(?:\s+(?:please|now))?$")
_LOOK_ON = re.compile(r"^(?:you\s+can\s+)?(?:start\s+|resume\s+)?(?:look|looking|read|reading)\s+(?:at\s+)?(?:my|the)\s+screen"
                      r"(?:\s+again)?$|^you\s+can\s+look\s+at\s+(?:my|the)\s+screen\s+again$")
_SCREEN_MORE = re.compile(r"^(?:keep|go on|carry on)\s+(?:on\s+)?reading$|^(?:read more|continue reading|read on)$")
_SCREEN_OCR = re.compile(r"^(?:ocr(?:\s+(?:this|it|that|the\s+(?:window|screen)))?|read\s+(?:the\s+)?text\s+(?:in|on|from)\s+"
                         r"(?:this|the)\s+(?:image|picture|screenshot)|read\s+(?:this|the)\s+(?:image|picture)|"
                         r"look\s+at\s+(?:it|this))$")


def route_screen(t: str, find_app=None) -> list[tuple[str, dict]] | None:
    """'what's on my screen', 'read this error', 'what does this window say', 'summarize this window', 'ocr this',
    'what's in notepad', 'read the error in notepad', 'stop looking at the screen' / 'you can look at the screen again'."""
    if _LOOK_OFF.match(t):
        return [("set_screen_reading", {"on": False})]
    if _LOOK_ON.match(t):
        return [("set_screen_reading", {"on": True})]
    if re.match(r"^what did you (?:just )?(?:look at|read|see)(?: just now| earlier| last)?$", t):
        return [("screen_history", {})]
    if _SCREEN_MORE.match(t):
        return [("screen_read", {"mode": "more"})]
    if _SCREEN_OCR.match(t):
        return [("screen_read", {"mode": "ocr"})]

    def step(mode: str, app: str | None = None):
        app = re.sub(r"^(?:the|my)\s+", "", (app or "").strip())
        return [("screen_read", {"mode": mode, **({"app": app} if app else {})})]
    if re.match(r"^what(?:'s| is)\s+(?:currently\s+|now\s+)?(?:on|in)\s+(?:my|the|this)\s+(?:screen|window|display)$|"
                r"^what\s+am\s+i\s+(?:looking\s+at|in)$", t):
        return step("read")
    m = re.match(rf"^what\s+does\s+(?:this|the|my|that)\s+{_NOUN}\s+say{_IN_APP}$", t)
    if m:
        return step("error" if m.group("n") in _ERRORISH else "read", m.group("app"))
    m = re.match(rf"^read\s+(?:this|the|that|my)\s+{_NOUN}(?:\s+(?:out|aloud|out loud|to me))?{_IN_APP}$", t)
    if m:
        return step("error" if m.group("n") in _ERRORISH else "read", m.group("app"))
    if re.match(r"^read\s+(?:this|that)(?:\s+(?:out|aloud|out loud|to me))?$", t):
        return step("read")
    m = re.match(rf"^(?:summari[sz]e|sum up)\s+(?:this|the|my)\s+(?:window|screen|app|dialog){_IN_APP}$", t)
    if m:
        return step("summary", m.group("app"))
    m = re.match(r"^read\s+the\s+(?P<n>error|text|message)\s+(?:in|on|of)\s+(?:the\s+|my\s+)?(?P<app>[a-z0-9][a-z0-9 .+#-]{1,30}?)"
                 r"(?:\s+(?:window|app))?$", t)
    if m:
        return step("error" if m.group("n") != "text" else "read", m.group("app"))
    m = re.match(r"^what(?:'s| is)\s+(?:currently\s+)?(?:in|on)\s+(?:the\s+|my\s+)?(?P<app>[a-z0-9][a-z0-9 .+#-]{1,30}?)"
                 r"(?:\s+(?:window|app))?$", t)
    if m:
        app = re.sub(r"^(?:the|my)\s+", "", m.group("app").strip())
        if app in _SCREEN_APPS or (find_app and find_app(app)):
            return step("read", app)
    return None


# Finding things, shortcuts, windows, tabs, find-on-page. Only ever started by the person's own words (typed or said):
# nothing read from a screen, a page or a tab title is ever given to this router (see the AST tests).
_ORD_NUM = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5,
            "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8, "ninth": 9, "9th": 9, "tenth": 10,
            "10th": 10, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "last": -1}
_ORD_WORDS = "first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last|1st|2nd|3rd|[4-9]th|10th|\\d{1,2}"
_KIND_WORD = r"(?:buttons?|links?|boxes|box|fields?|text\s*boxes?|menus?|tabs?|options?|check\s*boxes?|checkbox(?:es)?)"
_APP_TAIL = r"(?:\s+(?:in|on|of)\s+(?:the\s+|my\s+)?(?P<app>[a-z0-9][a-z0-9 .+#-]{1,30}?)(?:\s+(?:window|app))?)?"
_KIND_OF = {"button": "button", "link": "link", "box": "box", "field": "box", "text box": "box", "textbox": "box",
            "menu": "menu", "tab": "tab", "option": "option", "check box": "checkbox", "checkbox": "checkbox"}
_SHORTCUT_WORDS = [
    (r"^(?:save|save it|save this|save that|save the file|save the document|save my work)$", "ctrl+s"),
    (r"^(?:copy|copy it|copy that|copy this|copy the selection|copy the text)$", "ctrl+c"),
    (r"^(?:paste|paste it|paste that|paste this|paste here)$", "ctrl+v"),
    (r"^(?:cut|cut it|cut that|cut this)$", "ctrl+x"),
    (r"^(?:undo|undo it|undo that|undo this)$", "ctrl+z"),
    (r"^(?:redo|redo it|redo that)$", "ctrl+y"),
    (r"^(?:select all|select everything|select all text)$", "ctrl+a"),
    (r"^(?:find|search) (?:in|on) (?:this|the) (?:page|window|document|file)$", "ctrl+f"),
    (r"^print(?: this| it| that| the page| this page| the document| this document)?$", "ctrl+p"),
]


def _kind(word: str) -> str:
    w = re.sub(r"\s+", " ", word.lower().strip())
    w = re.sub(r"es$", "", w) if w.endswith("boxes") else re.sub(r"s$", "", w)
    return _KIND_OF.get(w, "button")


def _tab_which(w: str):
    w = w.strip()
    if w in _ORD_NUM:
        n = _ORD_NUM[w]
        return "last" if n == -1 else n
    m = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?$", w)
    return int(m.group(1)) if m else w


def route_access(t: str, find_app=None) -> list[tuple[str, dict]] | None:
    """The 'acting on request' phrases: find / list / pick, shortcuts, windows, tabs, find on a page."""
    from .gate import normalize_combo
    # ---- tabs of JARVIS's Edge ----
    if re.match(r"^(?:list|show|what are|read)\s+(?:me\s+)?(?:all\s+)?(?:my|the)\s+(?:open\s+)?tabs$|^what\s+tabs\s+"
                r"(?:do\s+i\s+have|are\s+open)(?:\s+open)?$|^how\s+many\s+tabs(?:\s+(?:do\s+i\s+have|are\s+open))?(?:\s+open)?$", t):
        return [("browser_tabs", {"action": "list"})]
    m = re.match(rf"^(?:switch|go|jump|change)\s+to\s+(?:the\s+)?(?P<o>{_ORD_WORDS}|next|previous|prev)\s+tab$|"
                 r"^(?:switch|go|jump)\s+to\s+tab\s+(?:number\s+)?(?P<n>\d{1,2})$", t)
    if m:
        return [("browser_tabs", {"action": "switch", "which": _tab_which(m.group("o") or m.group("n"))})]
    m = re.match(r"^(?:switch|go|jump|change)\s+to\s+(?:the\s+)?(?P<w>[a-z0-9][a-z0-9 .+#'-]{0,40}?)\s+tab$", t)
    if m and m.group("w") not in ("this", "that", "other", "same", "new", "another"):
        return [("browser_tabs", {"action": "switch", "which": m.group("w")})]
    m = re.match(rf"^close\s+(?:the\s+)?(?P<o>{_ORD_WORDS})\s+tab$|^close\s+tab\s+(?:number\s+)?(?P<n>\d{{1,2}})$", t)
    if m:
        return [("browser_tabs", {"action": "close", "which": _tab_which(m.group("o") or m.group("n"))})]
    m = re.match(r"^close\s+the\s+(?P<w>[a-z0-9][a-z0-9 .+#'-]{0,40}?)\s+tab$", t)
    if m and m.group("w") not in ("this", "that", "current", "other", "same", "whole", "first", "last"):
        return [("browser_tabs", {"action": "close", "which": m.group("w")})]
    if re.match(r"^close\s+(?:all\s+)?(?:the\s+)?other\s+tabs$|^close\s+all\s+(?:the\s+)?(?:other\s+)?tabs\s+(?:except|but)\s+"
                r"(?:this|the\s+current)(?:\s+one)?$|^keep\s+only\s+this\s+tab$", t):
        return [("browser_tabs", {"action": "close_others"})]
    # ---- find a word on the page (before the page-summary words in route_browser) ----
    m = re.match(r"^(?:find|search\s+for|look\s+for|highlight|locate)\s+(?:the\s+(?:word|text|phrase)\s+)?(?P<q>.+?)\s+(?:on|in)\s+"
                 r"(?:this|the|that)\s+(?:page|site|tab|website|web\s*page)$", t)
    if m:
        return [("browser_find", {"term": m.group("q").strip(" '\"“”")})]
    m = re.match(r"^how\s+many\s+times\s+(?:does|do|is|are)\s+(?P<q>.+?)\s+(?:appear|show\s+up|occur|come\s+up|appears|mentioned)"
                 r"(?:\s+(?:on|in)\s+(?:this|the)\s+(?:page|site|tab))?$", t)
    if m:
        return [("browser_find", {"term": m.group("q").strip(" '\"“”"), "count_only": True})]
    if re.match(r"^(?:next|previous)\s+match$", t):
        return [("browser_find", {"step": 1 if t.startswith("next") else -1})]
    if re.match(r"^what(?:'s|s| is)\s+(?:the\s+)?(?:page|tab)\s+(?:title|name)$|^what(?:'s|s| is)\s+the\s+title\s+of\s+(?:this|the)\s+"
                r"(?:page|tab)$|^what(?:'s|s| is)\s+this\s+(?:page|tab)\s+called$", t):
        return [("browser_page_info", {"what": "title"})]
    if re.match(r"^what(?:'s|s| is)\s+(?:the\s+)?(?:page\s+|current\s+|this\s+)?(?:address|url)(?:\s+of\s+(?:this|the)\s+(?:page|tab))?$|"
                r"^what\s+(?:site|website)\s+am\s+i(?:\s+on)?$", t):               # (clean_command cuts a trailing "on")
        return [("browser_page_info", {"what": "address"})]
    # ---- shortcuts ----
    for pattern, combo in _SHORTCUT_WORDS:
        if re.match(pattern, t):
            return [("browser_key", {"key": combo})]
    m = re.match(r"^(?:press|hit|use|do)\s+(?:the\s+)?(?P<c>.+?)(?:\s+(?:shortcut|keys?|combo|combination))?$", t)
    if m:
        combo = normalize_combo(m.group("c"))
        if combo and ("+" in combo or re.fullmatch(r"f\d{1,2}", combo)):
            return [("browser_key", {"key": combo})]                  # whether it is allowed is the tool's (and the gate's) job
    # ---- windows ----
    if re.match(r"^(?:show|go\s+to|take\s+me\s+to)\s+(?:the\s+|my\s+)?desktop$|^show\s+desktop$", t):
        return [("window_control", {"verb": "show_desktop"})]
    m = re.match(r"^(?:minimi[sz]e|put\s+away)\s+(?:this|that|it|the\s+window|this\s+window|that\s+window|my\s+window"
                 r"|(?:the\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)(?:\s+window)?)$", t)
    if m:
        return [("window_control", {"verb": "minimize", **({"app": m.group("a")} if m.group("a") else {})})]
    m = re.match(r"^(?:maximi[sz]e|make\s+(?:this|it)\s+full\s*screen|enlarge)\s+(?:this|that|it|the\s+window|this\s+window"
                 r"|(?:the\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)(?:\s+window)?)$|^make\s+(?:this|it)\s+(?:bigger|larger|full\s*screen)$", t)
    if m:
        a = m.groupdict().get("a")
        return [("window_control", {"verb": "maximize", **({"app": a} if a else {})})]
    m = re.match(r"^(?:restore|un-?minimi[sz]e|bring\s+back)\s+(?:it|this|that|the\s+window|(?:the\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)"
                 r"(?:\s+window)?)$", t)
    if m:
        return [("window_control", {"verb": "restore", **({"app": m.group("a")} if m.group("a") else {})})]
    m = re.match(r"^snap\s+(?:this|that|it|(?:the\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)(?:\s+window)?)\s+(?:to\s+the\s+)?"
                 r"(?P<d>left|right)$|^(?:put|move)\s+(?:this|it|that)\s+(?:on|to)\s+the\s+(?P<e>left|right)(?:\s+(?:half|side))?$", t)
    if m:
        return [("window_control", {"verb": f"snap_{m.group('d') or m.group('e')}",
                                    **({"app": m.group("a")} if m.group("a") else {})})]
    m = re.match(r"^close\s+(?:this|that|the\s+current)\s+window$|^close\s+(?:the\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)\s+window$", t)
    if m:
        return [("window_control", {"verb": "close", **({"app": m.group("a")} if m.group("a") else {})})]
    m = re.match(r"^(?:(?:switch|change)\s+(?:over\s+)?to|focus(?:\s+on)?)\s+(?:the\s+|my\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)"
                 r"(?:\s+(?:window|app|application))?$", t)
    if m and not re.search(r"\b(?:tab|tabs|mode|chat|voice|text|typing|speech|talking)\b", m.group("a")) \
            and m.group("a") not in ("it", "that", "this", "back", "off", "on", "over"):
        return [("window_control", {"verb": "switch", "app": m.group("a")})]
    m = re.match(r"^go\s+to\s+(?:the\s+|my\s+)?(?P<a>[a-z0-9][a-z0-9 .+#-]{1,30}?)(?:\s+(?:window|app))?$", t)
    if m and "." not in m.group("a"):
        from .tools import resolve_web_app
        a = m.group("a")
        if not resolve_web_app(a) and (a in _SCREEN_APPS or (find_app and find_app(a))):
            return [("window_control", {"verb": "switch", "app": a})]
    # ---- find / list / pick on a window ----
    m = re.match(rf"^what\s+(?:would|will)\s+you\s+click\s+(?:for|to|if\s+i\s+(?:said|say|asked|ask)(?:\s+you)?(?:\s+to)?)\s+"
                 rf"(?:the\s+|a\s+)?(?P<q>.+?){_APP_TAIL}$", t)
    if m:
        return [("screen_find", {"query": m.group("q").strip(" '\"“”"), "peek": True,
                                 **({"app": re.sub(r"^(?:the|my)\s+", "", m.group("app"))} if m.group("app") else {})})]
    m = re.match(rf"^(?:find|where(?:'s|s| is)|show(?:\s+me)?|highlight|point\s+(?:at|to|out))\s+(?:the\s+|a\s+|my\s+)?(?P<q>.+?)\s+"
                 rf"(?P<k>{_KIND_WORD}){_APP_TAIL}$", t)
    if m:
        return [("screen_find", {"kind": _kind(m.group("k")), "query": m.group("q").strip(" '\"“”"),
                                 **({"app": re.sub(r"^(?:the|my)\s+", "", m.group("app"))} if m.group("app") else {})})]
    m = re.match(rf"^what\s+(?P<k>buttons|links|fields|options|text\s*boxes|boxes|menus|tabs|check\s*boxes)\s+(?:are\s+)?(?:there\s+)?"
                 rf"(?:on|in)\s+(?:(?:this|the|my)\s+(?:window|screen|app)|(?:the\s+|my\s+)?(?P<app>[a-z0-9][a-z0-9 .+#-]{{1,30}}?)"
                 rf"(?:\s+(?:window|app))?)$", t)
    m = m or re.match(rf"^(?:list|show)\s+(?:me\s+)?(?:all\s+)?(?:the\s+|my\s+)?(?P<k>buttons|links|fields|options|text\s*boxes|boxes|"
                      rf"menus|check\s*boxes){_APP_TAIL}$", t)
    if m:
        return [("screen_find", {"kind": _kind(m.group("k")), **({"app": re.sub(r"^(?:the|my)\s+", "", m.group("app"))}
                                                                  if m.group("app") else {})})]
    m = re.match(rf"^(?:click|press|pick|choose|select|tap)\s+(?:on\s+)?(?:number|option|item|match|no\.?)\s*(?P<n>\d{{1,2}}|one|two|"
                 rf"three|four|five|six)$|^(?:click|press|pick|choose|select|tap)\s+(?:the\s+)?(?P<o>first|second|third|fourth|"
                 rf"fifth|sixth|last)$", t)
    if m:
        raw = m.group("n") or m.group("o")
        return [("screen_pick", {"n": int(raw) if raw.isdigit() else _ORD_NUM[raw]})]
    return None


_PICK_FOLLOWUP = re.compile(r"^(?:(?:click|press|pick|choose|select|tap)\s+)?(?:(?:the|number|option|item)\s+)+"
                            r"(?P<o>first|second|third|fourth|fifth|sixth|last|\d{1,2}|two|three|four|five|six)"
                            r"(?:\s+(?:one|option|match|item))?$|^(?P<p>first|second|third|fourth|fifth|sixth)(?:\s+one)?$")
_FIND_FOLLOWUP = re.compile(r"^(?:(?:go\s+to|show|find)\s+)?(?:the\s+)?(?P<d>next|previous|another)\s+(?:one|match|result)$|"
                            r"^one\s+more$")

def route_browser(t: str) -> list[tuple[str, dict]] | None:
    """Commands that act on my browser window (type, click, scroll, video controls, page reading)."""
    sysctl = route_system(t) or route_form(t)
    if sysctl:
        return sysctl
    if re.search(r"\b(summar\w*|read|what'?s|what is|describe|tell me|explain)\b.*\b(page|screen|video|article|website|site|tab)\b", t):
        return [("browser_read", {"summary": bool(re.search(r"summar|describe|read|about|happening|explain", t))})]
    m = re.match(rf"^play\s+(?P<q>.+?)\s+(?:on|in)\s+(?:the\s+)?(?:youtube|you tube)$", t)
    if m:
        return [("web_search", {"query": _clean_query(m.group("q")), "site": "youtube"}),
                ("browser_click", {"target": "first video"})]
    m = None if re.match(r"^write\s+(?:me\s+)?(?:an?|the|some|my)\s+", t) else \
        re.match(r"^(?:type|write|enter|put)(?!\s+on\b)\s+(?P<t>.+?)"
                 r"(?:\s+(?:in|into|on)\s+(?:the\s+)?(?:search(?:\s*bar|\s*box)?|box|field|text\s*box|chat|message(?:\s*box)?|"
                 r"comments?(?:\s*box)?|youtube|whatsapp|it|there|this))?"
                 r"(?P<sub>\s+and\s+(?:press\s+enter|hit\s+enter|search(?: it)?|send(?: it)?|submit|enter|post(?: it)?))?$", t)
    if m and m.group("t").strip() not in ("it", "something", "the", "a", "this"):
        return [("browser_type", {"text": m.group("t").strip(" '\"“”"), "submit": bool(m.group("sub"))})]
    if m or re.match(r"^(?:type|write)(?:\s+(?:it|something|the|a|this))?$", t):
        return [("ask_verb", {"verb": "type", "text": "Sure, what should I type?"})]
    # A bare verb ("open", "search", "click it"): ask what, and treat the next answer as the rest of the command.
    m = re.match(r"^(?P<v>open|launch|search|search for|google|look up|click|click on|tap|remind me|set a reminder)"
                 r"(?:\s+(?:it|that|this|something|one|up|for me|please))?$", t)
    if m:
        v = m.group("v")
        verb, ask = ("open", "Sure, what should I open?") if v in ("open", "launch") else \
            ("search for", "Sure, what should I search for?") if v.startswith(("search", "google", "look")) else \
            ("click", "Sure, what should I click?") if v.startswith(("click", "tap")) else \
            ("remind me to", "Sure, what should I remind you about, and when?")
        return [("ask_verb", {"verb": verb, "text": ask})]
    if re.match(r"^(?:send|send it|send the message|send message|post it|submit|submit it)$", t):
        return [("browser_key", {"key": "enter"})]
    m = re.match(r"^(?:press|hit)\s+(?:the\s+)?(?P<k>enter|escape|esc|space|tab|backspace|down|up|left|right|page down|page up)(?:\s+key)?$", t)
    if m:
        return [("browser_key", {"key": "escape" if m.group("k") == "esc" else m.group("k")})]
    m = re.match(r"^play\s+(?:me\s+)?(?:a|some|any)\s+(?:random\s+|good\s+|nice\s+)?(?P<q>(?:[a-z0-9']+\s+){0,3}?(?:songs?|music))"
                 r"(?:\s+for\s+me)?(?:\s+(?:on|in)\s+(?:the\s+)?(?:youtube|you tube))?$", t)
    if m:  # "can you play a song for me", "play some lofi music"
        q = m.group("q")
        return [("web_search", {"query": "songs" if q in ("song", "songs") else q, "site": "youtube"}),
                ("browser_click", {"target": "first video"})]
    m = re.match(r"^(?P<a>pause|stop|play|resume|unpause|continue|next|skip|previous)(?:\s+(?:the\s+)?(?:song|music|track))?"
                 r"\s+(?:on\s+|in\s+)?spotify$|^(?P<b>next|previous)\s+(?:song|track)\s+(?:on|in)\s+spotify$", t)
    if m:  # "pause spotify", "next song on spotify": the Spotify app, wherever you are
        a = m.group("a") or m.group("b")
        action = {"stop": "pause", "resume": "play", "unpause": "play", "continue": "play", "skip": "next"}.get(a, a)
        return [("browser_media", {"action": action, "app": "spotify"})]
    media = [(r"^(?:pause|stop)(?:\s+(?:the|this|it))?(?:\s+(?:video|music|song|playback))?$", "pause"),
             (r"^(?:play|resume|continue|unpause)(?:\s+(?:the|this|it))?(?:\s+(?:video|music|song))?(?:\s+again)?$", "play"),
             (r"^mute(?:\s+(?:the|this|it))?(?:\s+(?:video|sound|audio))?$", "mute"),
             (r"^unmute(?:\s+(?:the|this|it))?(?:\s+(?:video|sound|audio))?$", "unmute"),
             (r"\b(?:next video|skip (?:this )?video|next song|play (?:the )?next)\b", "next"),
             (r"\bskip (?:the )?ads?\b", "skip ad"),
             (r"\b(?:fast forward|skip ahead|(?:skip|go|jump)?\s*forward (?:ten|10) seconds?|"
              r"skip (?:ahead )?(?:ten|10|a few) seconds?)\b", "forward"),
             (r"\b(?:rewind|back (?:ten|10) seconds?)\b", "back")]
    for pattern, action in media:
        if re.search(pattern, t):
            return [("browser_media", {"action": action})]
    nav = [(r"^(?:go\s+)?back(?:\s+(?:a|one)\s+page|\s+to\s+(?:the\s+)?(?:previous|last)\s+(?:page|video|tab|site))?$|"
            r"^(?:go\s+to\s+)?(?:the\s+)?previous\s+page$", "back"), (r"^go\s+forward(?:\s+a\s+page)?$", "forward"),
           (r"^(?:refresh|reload)(?:\s+(?:the|this)\s+page)?$", "reload"), (r"^close\s+(?:this\s+|the\s+)?tab$", "close"),
           (r"^(?:open\s+)?(?:a\s+)?new\s+tab$", "new tab")]
    for pattern, action in nav:
        if re.match(pattern, t):
            return [("browser_nav", {"action": action})]
    # "keep on scrolling" means keep going until told to stop (in JARVIS's Edge it scrolls by itself)
    m = re.match(r"^(?:keep|continue|start|go on)\s+(?:on\s+)?scrolling(?:\s+(?:down|through\b.*|the page|on))?"
                 r"(?:\s+(?P<s>slowly|slow|fast|quickly))?$|^(?:auto[\s-]?scroll|scroll\s+(?:continuously|nonstop|non-stop|"
                 r"automatically|by itself)|keep going down)(?:\s+(?P<s2>slowly|slow|fast|quickly))?$|"
                 r"^scroll\s+(?P<s3>slowly|fast|quickly)$", t)
    if m:
        s = m.group("s") or m.group("s2") or m.group("s3") or ""
        speed = "slow" if s.startswith("slow") else "fast" if s in ("fast", "quickly") else "normal"
        return [("browser_scroll", {"direction": "down", "continuous": True, "speed": speed})]
    m = re.search(r"\bscroll(?:ing)?\s+(?:it\s+|the page\s+|a bit\s+|a little\s+)?(?P<d>down|up)\b|"
                  r"^(?:go|scroll)\s+to\s+the\s+(?P<e>top|bottom)$|^(?:go|move)\s+(?P<g>down|up)(?:\s+a bit|\s+a little)?$", t)
    if m:
        return [("browser_scroll", {"direction": m.group("d") or m.group("e") or m.group("g")})]
    if re.match(r"^(?:stop|pause|quit|end)\s+(?:the\s+)?scroll(?:ing)?$|^(?:that'?s\s+)?enough(?:\s+scrolling)?$|"
                r"^(?:stop|okay stop|ok stop) (?:there|now|it)$", t):
        return [("browser_scroll", {"direction": "stop"})]
    m = re.match(r"^(?:scroll\s+)?(?P<x>faster|slower)(?:\s+please)?$|^scroll\s+(?:a\s+bit\s+)?(?P<y>faster|slower)$", t)
    if m:
        return [("browser_scroll", {"direction": "down", "speed": m.group("x") or m.group("y")})]
    if re.match(r"^scroll(?:ing)?(?:\s+(?:more|a bit|a little|again|it|the page|through\b.*|on|further))?$|"
                r"^scroll\s+more\b.*$", t):
        return [("browser_scroll", {"direction": "down"})]        # one page: "scroll", "scroll more"
    # "click the video with high likes" / "play the most viewed one": YouTube results show views, so pick by views.
    if re.match(r"^(?:click|tap|press|select|choose|open|play|watch|pick)\b", t) and \
            re.search(r"\b(?:most|highest|high|max(?:imum)?|top|more|lots of|many)\s+(?:likes?|liked|views?|viewed|popular)\b|"
                      r"\b(?:most|highest)\s+(?:liked|viewed|popular)\b|\bpopular\s+(?:video|one|song)\b", t):
        return [("browser_click", {"target": "most viewed video", "asked": "likes" if "like" in t else "views"})]
    # "click the first video to play it" → the purpose at the end isn't part of what to click.
    t = re.sub(r"^((?:click|tap|press|select|choose|open|play|watch|pick)\b.+?)\s+(?:to|and)\s+(?:play|watch|open|start)\s+(?:it|that)$",
               r"\1", t)
    m = re.match(r"^(?:click|tap|press|select|choose|open|play|watch|pick)\s+(?:on\s+|in\s+)?(?:the\s+|a\s+|any\s+|some\s+)?"
                 r"(?P<r>(?:random|any)\s+)?(?:video|song)s?(?:\s+(?:in|on|from)\s+(?:the\s+)?(?:list|hit|page|results?|screen))?$", t) \
        or re.match(r"^(?:click|tap|select|choose|play|watch|pick)\s+(?:on\s+)?(?:a\s+|any\s+)?random\s+(?:one|thing)$", t)
    if m:  # "click in the video", "click random video", "play any random video"
        rnd = "random" in t or re.match(r"^\w+\s+(?:on\s+)?any\b", t)
        return [("browser_click", {"target": "first video", "nth": random.randint(0, 4) if rnd else 0})]
    m = re.match(r"^(?:click|tap|press|select|choose|open|play|watch)\s+(?:on\s+)?(?:the\s+)?(?P<ord>first|second|third|fourth|fifth|1st|2nd|3rd|last)\s+"
                 r"(?P<x>video|result|link|song|one)s?$", t)
    if m:
        kind = {"song": "video", "one": "video", "link": "result"}.get(m.group("x"), m.group("x"))
        return [("browser_click", {"target": f"first {kind}" if kind in ("video", "result") else kind,
                                   "nth": max(0, _ORD[m.group("ord")]) if _ORD[m.group("ord")] >= 0 else 99})]
    m = re.match(r"^(?:click|tap|press|select)\s+(?:on\s+)?(?:the\s+)?(?P<x>.+?)(?:\s+(?:button|link|tab|option))?$", t)
    if m:
        return [("browser_click", {"target": m.group("x").strip(" '\"“”")})]
    return None


CITY_TZ = {
    "india": "Asia/Kolkata", "delhi": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "bangalore": "Asia/Kolkata",
    "hyderabad": "Asia/Kolkata", "chennai": "Asia/Kolkata", "kolkata": "Asia/Kolkata", "punjab": "Asia/Kolkata",
    "london": "Europe/London", "uk": "Europe/London", "england": "Europe/London", "paris": "Europe/Paris",
    "france": "Europe/Paris", "berlin": "Europe/Berlin", "germany": "Europe/Berlin", "moscow": "Europe/Moscow",
    "dubai": "Asia/Dubai", "uae": "Asia/Dubai", "singapore": "Asia/Singapore", "tokyo": "Asia/Tokyo", "japan": "Asia/Tokyo",
    "beijing": "Asia/Shanghai", "china": "Asia/Shanghai", "hong kong": "Asia/Hong_Kong", "sydney": "Australia/Sydney",
    "australia": "Australia/Sydney", "new york": "America/New_York", "usa": "America/New_York", "america": "America/New_York",
    "washington": "America/New_York", "toronto": "America/Toronto", "canada": "America/Toronto",
    "chicago": "America/Chicago", "los angeles": "America/Los_Angeles", "california": "America/Los_Angeles",
    "san francisco": "America/Los_Angeles", "seattle": "America/Los_Angeles", "nepal": "Asia/Kathmandu",
    "pakistan": "Asia/Karachi", "bangladesh": "Asia/Dhaka", "sri lanka": "Asia/Colombo", "saudi": "Asia/Riyadh",
}


def _hours(delta_h: float) -> str:
    h = abs(delta_h)
    whole, frac = int(h), h - int(h)
    word = {0.5: " and a half", 0.75: " and three quarters", 0.25: " and a quarter"}.get(round(frac, 2), "")
    return f"{whole}{word} hour{'s' if h != 1 else ''}"


def world_time(t: str) -> str | None:
    """Exact answers for 'what time is it in London' / 'time difference between India and London'."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    names = "|".join(sorted(CITY_TZ, key=len, reverse=True))
    m = re.search(rf"\b(?:time difference|difference in time|how many hours)\b.*?\b(?P<a>{names})\b.*?\b(?P<b>{names})\b", t) or \
        re.search(rf"\bhow (?:far )?(?:ahead|behind) is (?P<a>{names})\b.*?\b(?P<b>{names})\b", t)
    try:
        if m:
            a, b = m.group("a"), m.group("b")
            now = _dt.now(ZoneInfo("UTC"))
            off = lambda z: now.astimezone(ZoneInfo(CITY_TZ[z])).utcoffset().total_seconds() / 3600
            d = off(a) - off(b)
            if abs(d) < 0.01:
                return f"{a.title()} and {b.title()} are on the same time right now."
            return f"{a.title()} is {_hours(d)} {'ahead of' if d > 0 else 'behind'} {b.title()} right now."
        m = re.search(rf"\btime (?:is it )?(?:right now |now )?in (?P<a>{names})(?:,?\s+(?:and|&)\s+(?:in\s+)?(?P<b>{names}))+\b", t)
        if m:  # "what's the time in new york and london"
            cities = re.findall(rf"\b(?:{names})\b", t[m.start():])
            said = [f"{_dt.now(ZoneInfo(CITY_TZ[c])).strftime('%I:%M %p').lstrip('0')} in {c.title()}" for c in dict.fromkeys(cities)]
            if len(said) > 1:
                return f"It's {', '.join(said[:-1])} and {said[-1]} right now."
        m = re.search(rf"\b(?:what(?:'s| is) the )?time (?:is it )?(?:right now |now )?in (?P<a>{names})\b|\b(?P<c>{names}) time\b", t)
        if m and re.search(r"\btime\b", t):
            city = m.group("a") or m.group("c")
            local = _dt.now(ZoneInfo(CITY_TZ[city]))
            return f"It's {local.strftime('%I:%M %p').lstrip('0')} in {city.title()} right now."
    except Exception:
        return None
    return None


def route_site_search(t: str) -> tuple[str, dict] | None:
    t = re.sub(r"\b(?:that'?s\s+)?(?:such|sorts?|surge|sir?ch)\s+(?=for\b)", "search ", t)  # Whisper mishearings of "search"
    t = re.sub(r"\bsearch\s+(?:for\s+)?search\b", "search", t)                           # "search such for X"
    m = re.match(rf"^(?:on|in)\s+(?:the\s+)?(?P<s>{SITE_NAMES})\s*,?\s+(?:search|look up|find|look for)\s+(?:for\s+)?(?P<q>.+)$", t)
    if m:  # "on youtube search lofi beats"
        return "web_search", {"query": _clean_query(m.group("q")), "site": _site(m.group("s"))}
    m = re.search(rf"\b(?:search|look up|find|look for)\s+(?:for\s+)?(?P<q>.+?)\s+(?:on|in)\s+(?:the\s+)?(?P<s>{SITE_NAMES})\b", t)
    if m and (not _command_start(t, m) or m.group("q") in ("it", "that", "this", "them")):
        m = None  # "I told him to search for it on google"
    m = m or \
        re.match(rf"^(?:search|check)\s+(?:on\s+)?(?P<s>{SITE_NAMES})\s+for\s+(?P<q>.+)$", t) or \
        re.match(rf"^(?P<s>youtube|you tube|amazon|flipkart|wikipedia)\s+(?:search\s+)?(?:for\s+)?(?P<q>.+)$", t)
    if m:
        return "web_search", {"query": _clean_query(m.group("q")), "site": _site(m.group("s"))}
    return None


# "type …": everything after the word is typed exactly as written (capitals, commas, question marks), into the box
# JARVIS can see. Only a trailing "and press enter / and search" or "in the search bar" is read as an instruction.
_TYPE_EXACT = re.compile(r"^\s*(?:(?:hey\s+)?jarvis\W+)?(?:please\s+)?type(?!\s+of\b)"   # "can you type…?" is a question
                         r"(?:\s*[:\-–—]\s*|\s+)(?P<t>\S.*)$", re.I | re.S)
_TYPE_SUBMIT = re.compile(r"[\s,]+and\s+(?:then\s+)?(?:press\s+enter|hit\s+enter|search(?:\s+it|\s+for\s+it)?|"
                          r"submit(?:\s+it)?|enter|send(?:\s+it)?|post(?:\s+it)?)[\s.!]*$", re.I)
_TYPE_WHERE = re.compile(r"\s+(?:in|into|on)\s+(?:the\s+)?search(?:\s*bar|\s*box|\s*field)?[\s.!]*$", re.I)


def route_type_exact(text: str, spoken: bool = False) -> list[tuple[str, dict]] | None:
    m = _TYPE_EXACT.match(text)
    if not m:
        return None
    body, submit, search = m.group("t").strip(), False, False
    for _ in range(2):                                   # "… in the search bar and press enter", either order
        if (s := _TYPE_SUBMIT.search(body)):
            body, submit = body[:s.start()], True
        if (w := _TYPE_WHERE.search(body)):
            body, search = body[:w.start()], True
    body = body.strip()
    if len(body) > 1 and body[0] in "\"'“‘" and body[-1] in "\"'”’":
        body = body[1:-1].strip()
    if spoken:                                           # speech-to-text adds a full stop you never said
        body = re.sub(r"[.!?]$", "", body).strip()
    if not body or body.lower() in ("it", "something", "this", "the", "a", "that"):
        return None
    form = route_form(clean_command(text))               # "type Yash in the name field" fills that field
    if form and form[0][0] == "browser_fill":
        value = form[0][1]["value"]
        i = text.lower().find(value)
        return [("browser_fill", {**form[0][1], "value": text[i:i + len(value)] if i >= 0 else value})]
    return [("browser_type", {"text": body, "submit": submit, **({"search": True} if search else {})})]


# "switch to chat mode" (type and read, no voice) / "voice mode" (talk and hear)
_IO_MODE = re.compile(r"^(?:(?:please\s+)?(?:switch|change|go|turn|put|set)\s+(?:it\s+|yourself\s+)?(?:back\s+)?"
                      r"(?:to|into|on|over to)\s+)?(?:the\s+)?(?P<m>chat|text|typing|voice|speech|talking)\s+mode"
                      r"(?:\s+on|,?\s+please)?$|"
                      r"^(?P<quiet>(?:stop|don'?t)\s+(?:talking|speaking)\s+(?:out loud|aloud)|text only|mute your voice)$|"
                      r"^(?P<loud>(?:talk|speak)\s+(?:out loud|aloud|to me)(?:\s+again)?)$")


def route_io_mode(t: str) -> list[tuple[str, dict]] | None:
    m = _IO_MODE.match(t)
    if not m:
        return None
    chat = bool(m.group("quiet")) or (m.group("m") or "") in ("chat", "text", "typing")
    return [("set_io_mode", {"mode": "chat" if chat else "voice"})]


# "stop the memes" / "no more memes" / "memes on" / "show memes again"
_MEMES = r"(?:the\s+|your\s+)?(?:memes?|meme reactions?|meme panel)"
_MEMES_OFF = re.compile(rf"^(?:(?:turn|switch)\s+off\s+{_MEMES}|(?:turn|switch)\s+{_MEMES}\s+off|(?:stop|disable|hide|pause|"
                        rf"mute)\s+{_MEMES}|no\s+more\s+memes|{_MEMES}\s+off|enough\s+(?:with\s+the\s+)?memes)$")
_MEMES_ON = re.compile(rf"^(?:(?:turn|switch)\s+on\s+{_MEMES}|(?:turn|switch)\s+{_MEMES}\s+(?:back\s+)?on|(?:start|enable|"
                       rf"bring back)\s+{_MEMES}|show\s+(?:me\s+)?memes(?:\s+again)?|{_MEMES}\s+on|memes\s+again)$")


# Study mode: "start a pomodoro", "study mode for 50 minutes", "start a 45 minute focus session", "how long left on the
# pomodoro", "stop the pomodoro"
_POMO = r"(?:pomodoro|pomodoros|study mode|focus mode|study session|focus session|study timer|focus timer)"
_POMO_START = re.compile(rf"^(?:(?:start|begin|turn on|switch on|do|let'?s do|let'?s start)\s+)?(?:a\s+|the\s+|my\s+)?"
                         rf"(?:(?P<a>\d{{1,3}})\s*(?:-\s*)?min(?:ute)?s?\s+)?{_POMO}(?:\s+on)?"
                         rf"(?:\s+(?:for\s+)?(?P<b>\d{{1,3}})\s*min(?:ute)?s?)?$|"
                         rf"^(?:let'?s|time to|help me)\s+(?:study|focus)(?:\s+for\s+(?P<c>\d{{1,3}})\s*min(?:ute)?s?)?$")
_POMO_STOP = re.compile(rf"^(?:(?:stop|end|cancel|quit|finish|turn off|switch off)\s+(?:the\s+|my\s+)?{_POMO}|"
                        rf"(?:the\s+)?{_POMO}\s+off|i'?m done studying)$")
_POMO_LEFT = re.compile(rf"^(?:how (?:much time|long|many minutes)(?: is| are)? left(?: (?:on|in) (?:the |this |my )?"
                        rf"(?:{_POMO}|round|break|focus))?|{_POMO} status|how'?s (?:the|my) {_POMO} going)$")


# The guide (the floating island): "guide me to change my wallpaper", "walk me through turning on night light",
# "where do I click to change the language", "how do I add a printer on my laptop", "stop guiding"
_GUIDE = re.compile(r"^(?:(?:can you\s+|please\s+)?(?:(?:guide|walk|talk)\s+me\s+(?:through(?:\s+how\s+to)?|how\s+to|to)|"
                    r"take\s+me\s+through(?:\s+how\s+to)?)|"          # not "take me to …": that's "open" (sound settings)
                    r"point\s+me\s+to|show\s+me\s+where\s+(?:to\s+click\s+to|i\s+(?:can|should)|to)|"
                    r"where\s+do\s+i\s+(?:click|go)\s+to|help\s+me\s+find\s+(?:where\s+to)?)\s+(?P<g>.+)$|"
                    r"^how\s+(?:do|can)\s+i\s+(?P<g2>.+?)\s+(?:on|in)\s+(?:my|this)\s+(?:laptop|computer|pc|screen|windows)$|"
                    r"^how\s+(?:do|can)\s+i\s+(?P<g3>.+?)\s+here$")
_GUIDE_STOP = re.compile(r"^(?:stop|end|cancel|quit|close)\s+(?:the\s+)?(?:guide|guiding|guidance|island|walkthrough)$|"
                         r"^(?:stop guiding me|no more guiding)$")

def route_guide(t: str) -> list[tuple[str, dict]] | None:
    if _GUIDE_STOP.match(t):
        return [("guide_stop", {})]
    m = _GUIDE.match(t)
    if m:
        goal = (m.group("g") or m.group("g2") or m.group("g3") or "").strip(" '\"?")
        if goal and len(goal) <= 160:
            return [("guide", {"goal": goal})]
    return None


# Research requests (handed to the brain, MausBot): "research the best budget laptops", "browse the web for Mars missions",
# "go through 10 sites about intermittent fasting", "deep dive into the French revolution", "stop the research"
_RESEARCH = re.compile(
    r"^(?:(?:can you|could you|please|i want you to|go and|go|now)\s+)*"
    r"(?:research|do (?:some |a bit of |deep |proper |a lot of |thorough )?research (?:on|about|into|for)|"
    r"browse (?:the )?(?:internet|web|net|online|sites) (?:for|about|on)|"
    r"search (?:the )?(?:internet|web) (?:thoroughly|properly|deeply|in depth) (?:for|about|on)|"
    r"go through (?:some |a few |lots of |many |several |all the |different |the )?(?:\d+ )?(?:web ?sites|sites|pages|"
    r"articles|sources) (?:about|on|for)|(?:do a |a )?deep ?dive (?:into|on)|dig (?:deep )?into|read up (?:on|about))\s+"
    r"(?P<g>.+?)"
    r"(?:\s*,?\s+(?:and\s+)?(?:then\s+)?(?:take|make|write(?: down)?|keep|jot down)\s+(?:some\s+|me\s+|down\s+)?notes?\b.*|"
    r"\s+and\s+(?:then\s+)?(?:summari[sz]e|write (?:a |me a )?summary|give me a summary)\b.*)?$")
_RESEARCH_N = re.compile(r"\b(?:using|from|with|across|on|through|read|go through)?\s*(?P<n>\d{1,2})\s+"
                         r"(?:web ?sites|sites|pages|sources|articles)\b")
_RESEARCH_STOP = re.compile(r"^(?:stop|cancel|end|quit|abort|kill)\s+(?:the\s+|your\s+|that\s+|this\s+)?research(?:ing)?$|"
                            r"^(?:stop researching|no more research)$")
_RESEARCH_STATUS = re.compile(r"^(?:how(?:'s| is)\s+(?:the\s+|your\s+|that\s+)?research(?:\s+going)?|research status|"
                              r"how far (?:along )?(?:are you|is the research)(?: with the research)?|"
                              r"what have you found(?: so far)?(?: in the research)?)$")
# Your Apps list by voice: "give spidey control of spotify", "take away your access to chrome", "what apps can you control"
_APP_GRANT = re.compile(r"^(?:(?:please|okay|ok)\s+)?(?:give|grant)\s+(?:spidey\s+|yourself\s+|you\s+)?(?:full\s+)?"
                        r"(?:control|access|permission)\s+(?:of|to|over|for)\s+(?P<a>[a-z0-9][a-z0-9 .+&'-]{1,40})$|"
                        r"^(?:you can|you may|i allow you to|i give you permission to)\s+(?:fully\s+)?(?:control|use)\s+"
                        r"(?P<a2>[a-z0-9][a-z0-9 .+&'-]{1,40})$")
_APP_REVOKE = re.compile(r"^(?:take away|remove|revoke|cancel)\s+(?:your\s+|spidey'?s\s+)?(?:control|access|permission)\s+"
                         r"(?:of|to|over|for)\s+(?P<a>[a-z0-9][a-z0-9 .+&'-]{1,40})$|"
                         r"^(?:don'?t|do not|never)\s+(?:touch|use|control|open)\s+(?P<a2>[a-z0-9][a-z0-9 .+&'-]{1,40})"
                         r"(?:\s+again|\s+anymore)?$|^stop controlling\s+(?P<a3>[a-z0-9][a-z0-9 .+&'-]{1,40})$")
_APP_LIST = re.compile(r"^(?:what|which)\s+apps?\s+(?:can you|are you allowed to|do you have (?:permission|access) to|"
                       r"have i (?:given|allowed) you(?: to)?)\s*(?:control|use|open|access)?$")


def route_research(t: str) -> list[tuple[str, dict]] | None:
    if _RESEARCH_STOP.match(t):
        return [("research_stop", {})]
    if _RESEARCH_STATUS.match(t):
        return [("research_status", {})]
    m = _RESEARCH.match(t)
    if m:
        goal = m.group("g").strip(" '\".,?")
        n = _RESEARCH_N.search(t)
        goal = re.sub(r"\s*\b(?:using|from|with|across|on|through)\s+\d{1,2}\s+(?:web ?sites|sites|pages|sources|articles)\b",
                      "", goal).strip(" ,.")
        if goal and len(goal) <= 200 and not re.fullmatch(r"(?:it|this|that|them|stuff|things)", goal):
            return [("research", {"goal": goal, **({"pages": int(n.group("n"))} if n else {})})]
    return None


_PLAN_STOP = re.compile(r"^(?:stop|cancel|end|abort|quit|kill)\s+(?:the\s+|this\s+|that\s+|your\s+)?(?:task|plan|job)$|"
                        r"^stop what you(?:'re| are) doing$")
_PLAN_STATUS = re.compile(r"^(?:how(?:'s| is)\s+(?:the\s+|your\s+|that\s+)?(?:task|plan|job)(?:\s+going)?|"
                          r"what step are you on|where are you (?:at|with the task)|task status)$")


def route_thinking(t: str) -> list[tuple[str, dict]] | None:
    """The multi-step job's stop / status, and "think harder (about …)"."""
    from .planner import think_request
    if _PLAN_STOP.match(t):
        return [("plan_stop", {})]
    if _PLAN_STATUS.match(t):
        return [("plan_status", {})]
    hit = think_request(t)
    if hit:
        return [("think", {"question": hit[1]} if hit[1] else {})]
    return None


def route_app_access(t: str) -> list[tuple[str, dict]] | None:
    if _APP_LIST.match(t):
        return [("app_access", {"action": "list"})]
    m = _APP_GRANT.match(t)
    if m:
        return [("app_access", {"app": (m.group("a") or m.group("a2")).strip(), "level": "full"})]
    m = _APP_REVOKE.match(t)
    if m:
        app = (m.group("a") or m.group("a2") or m.group("a3")).strip()
        if app not in ("it", "that", "this", "anything", "me"):
            return [("app_access", {"app": app, "level": "off"})]
    return None


def route_pomodoro(t: str) -> list[tuple[str, dict]] | None:
    if _POMO_STOP.match(t):
        return [("pomodoro", {"action": "stop"})]
    if _POMO_LEFT.match(t):
        return [("pomodoro", {"action": "status"})]
    m = _POMO_START.match(t)
    if m:
        minutes = m.group("a") or m.group("b") or m.group("c")
        return [("pomodoro", {"action": "start", **({"minutes": int(minutes)} if minutes else {})})]
    return None


_NUDGES = r"(?:the\s+|your\s+)?(?:nudges?|break reminders?|sleep reminders?|companion mode|study buddy)"
_NUDGES_OFF = re.compile(rf"^(?:(?:stop|disable|turn off|switch off|pause)\s+{_NUDGES}|stop nudging me|{_NUDGES}\s+off|"
                         rf"no more {_NUDGES})$")
_NUDGES_ON = re.compile(rf"^(?:(?:start|enable|turn on|switch on|bring back)\s+{_NUDGES}|{_NUDGES}\s+on)$")


def route_memes(t: str) -> list[tuple[str, dict]] | None:
    if _MEMES_OFF.match(t):
        return [("set_memes", {"on": False})]
    if _MEMES_ON.match(t):
        return [("set_memes", {"on": True})]
    if _NUDGES_OFF.match(t):
        return [("set_companion", {"on": False})]
    if _NUDGES_ON.match(t):
        return [("set_companion", {"on": True})]
    return None


# Spidey's picture board: "show me a picture of a red panda", "what does a narwhal look like", "draw a cat",
# "show my photo called goa trip", "close the picture"
_PIC = r"(?:pictures?|pics?|photos?|photographs?|images?)"
_SHOW_PIC = re.compile(rf"^(?:show|find|get|give|pull up|bring up|display|send)\s+(?:me\s+|us\s+)?(?:a\s+|an\s+|some\s+|the\s+|one\s+)?"
                       rf"{_PIC}\s+of\s+(?:a\s+|an\s+|the\s+|some\s+)?(?P<q>.+)$|"
                       rf"^(?:i want to|let me|can i|could i)\s+see\s+(?:a\s+|an\s+|some\s+|the\s+)?{_PIC}\s+of\s+"
                       rf"(?:a\s+|an\s+|the\s+|some\s+)?(?P<q2>.+)$|"
                       r"^(?:what|how)\s+(?:does|do|did)\s+(?:a\s+|an\s+|the\s+)?(?P<q3>.+?)\s+look(?:\s+like)?$")
_MY_PIC = re.compile(rf"^(?:show|open|display|find)\s+(?:me\s+)?my\s+(?:{_PIC}|screenshots?)\s+(?:called|named|of|from)\s+(?P<q>.+)$")
_DRAW = re.compile(r"^(?:draw|sketch|doodle|illustrate)\s+(?:me\s+|us\s+)?(?:(?:a|an|some)\s+(?:quick\s+|simple\s+|little\s+|small\s+|"
                   r"nice\s+|cute\s+)?(?:picture|drawing|sketch|doodle|image)\s+of\s+)?(?P<w>.+?)(?:\s+for\s+me)?$|"
                   r"^(?:make|create|give)\s+(?:me\s+)?(?:a|an)\s+(?:quick\s+|simple\s+|little\s+)?(?:drawing|sketch|doodle|diagram)\s+"
                   r"(?:of|for|showing|about)\s+(?P<w2>.+)$")
_BOARD_CLOSE = re.compile(r"^(?:close|hide|clear|remove|put away)\s+(?:the\s+|that\s+|this\s+)?(?:picture|photo|image|drawing|sketch|"
                          r"board|picture board)(?:\s+board)?$")
_NOT_A_SUBJECT = re.compile(r"^(?:it|this|that|these|those|he|she|they|you|i|me|we|my .*|your .*|our .*|(?:the\s+)?screen|"
                            r"(?:the\s+)?(?:window|page|weather))$")


def route_board(t: str) -> list[tuple[str, dict]] | None:
    """t is clean_command()'s lower-case text. The board only shows things: nothing here can act on the laptop."""
    if _BOARD_CLOSE.match(t):
        return [("board_close", {})]
    m = _MY_PIC.match(t)
    if m:
        return [("show_my_picture", {"query": m.group("q").strip(" '\"")[:80]})]
    m = _SHOW_PIC.match(t)
    if m:
        q = (m.group("q") or m.group("q2") or m.group("q3") or "").strip(" '\"?")
        q = re.sub(r"\s+(?:please|for me|on (?:the )?(?:board|screen))$", "", q)
        if q and not _NOT_A_SUBJECT.match(q) and len(q) <= 80:
            return [("show_picture", {"query": q})]
    m = _DRAW.match(t)
    if m:
        w = (m.group("w") or m.group("w2") or "").strip(" '\"")
        if w and not re.match(r"^(?:on|in)\s+(?:the\s+)?(?:screen|window|paint)\b", w) and len(w) <= 120:
            return [("draw", {"what": w})]
    return None


# Spidey's mini TV: "play lofi on the TV", "put the news on the telly", "show a map of Goa on the TV",
# "pause the TV", "make the TV bigger", "what's on the TV", "turn off the TV"
_TV = r"(?:(?:the|my|your|that|spidey'?s)\s+)?(?:mini\s*|little\s+|small\s+|tiny\s+)?(?:tv|t\.\s?v\.?|telly|television)"
_TV_OFF = re.compile(rf"^(?:(?:turn|switch|shut)\s+(?:off\s+{_TV}|{_TV}\s+off)|(?:close|hide|stop|kill)\s+{_TV}|{_TV}\s+off)$")
_TV_ON = re.compile(rf"^(?:(?:turn|switch)\s+(?:on\s+{_TV}|{_TV}\s+on)|(?:open|start|show)\s+(?:me\s+|up\s+)?{_TV}|{_TV}\s+on)$")
_TV_MEDIA = re.compile(rf"^(?P<a>pause|resume|unpause|play|mute|unmute)\s+{_TV}$|^{_TV}\s+(?P<b>pause|play|resume|mute|unmute)$|"
                       rf"^turn\s+(?:(?P<c>up|down)\s+{_TV}|{_TV}\s+(?P<d>up|down))$|^make\s+{_TV}\s+(?P<e>louder|quieter|softer)$")
_TV_SIZE = re.compile(rf"^make\s+{_TV}\s+(?:a\s+bit\s+|a\s+little\s+)?(?P<s>bigger|larger|smaller|small|medium|large|big)$|"
                      rf"^{_TV}\s+(?P<s2>bigger|smaller)$|^(?P<s3>enlarge|shrink)\s+{_TV}$")
_TV_WHAT = re.compile(rf"^what(?:'s|\s+is)\s+(?:on|playing on|showing on)\s+{_TV}$")
_TV_SHOW = re.compile(rf"^(?:(?:i want to|i wanna|let'?s|let me)\s+)?(?:play|put(?:\s+on)?|show|stream|watch|cast|throw|open|"
                      rf"pull up|bring up|load)\s+(?:me\s+|us\s+)?(?P<q>.+?)\s+(?:on|in|onto|to|up on)\s+{_TV}(?:\s+please)?$|"
                      rf"^(?:on|in)\s+{_TV}\s*,?\s+(?:play|show|put on|put)\s+(?P<q2>.+)$|^{_TV}\s*,?\s+(?:play|show|put on)\s+(?P<q3>.+)$")


def route_tv(t: str) -> list[tuple[str, dict]] | None:
    """t is clean_command()'s lower-case text. The TV only shows things in its own window: nothing on the laptop is
    clicked or typed."""
    if _TV_OFF.match(t):
        return [("tv_off", {})]
    if _TV_ON.match(t):
        return [("tv_on", {})]
    if _TV_WHAT.match(t):
        return [("tv_what", {})]
    m = _TV_MEDIA.match(t)
    if m:
        word = next(g for g in m.groups() if g)
        action = {"resume": "play", "unpause": "play", "up": "louder", "down": "quieter", "softer": "quieter"}.get(word, word)
        return [("tv_control", {"action": action})]
    m = _TV_SIZE.match(t)
    if m:
        word = m.group("s") or m.group("s2") or m.group("s3")
        step = {"bigger": 1, "larger": 1, "big": 1, "enlarge": 1, "smaller": -1, "shrink": -1}.get(word, word)
        return [("tv_size", {"step": step})]
    m = _TV_SHOW.match(t)
    if m:
        q = (m.group("q") or m.group("q2") or m.group("q3") or "").strip(" '\"")
        if q and len(q) <= 300:
            return [("tv_show", {"what": q})]
    return None


# Looking something up online (with a search key): "look up …", "find out …", "search the web for …"
_LOOKUP = re.compile(r"^(?:look up|lookup|find out|find info(?:rmation)? (?:on|about)|get (?:me )?info(?:rmation)? "
                     r"(?:on|about)|search (?:the )?(?:web|internet|net|online) (?:for|about)|search online (?:for )?|"
                     r"check online (?:for |about )?|look online (?:for )?|what does the internet say about)\s+(?P<q>.+)$")

_ACTION_LOG_Q = re.compile(r"^\W*(?:jarvis\W+)?(?:what did you (?:just )?do|show (?:me )?the action log|"
                           r"what did you click(?: today)?)\W*$", re.I)
_RESUME_Q = re.compile(r"^\W*(?:(?:ok(?:ay)?|jarvis|please)\W+)*(?:resume (?:automation|actions?|acting|control)|"
                       r"start again|you can act again)\W*$", re.I)


# A live call (livecall.py): Gemini Live talks, the brain does the work.
_LIVE_START = re.compile(r"^\W*(?:(?:hey\s+)?(?:spidey|jarvis)\W+)?(?:please\s+|can you\s+|let'?s\s+)?(?:(?:start|begin|open|have|do)"
                         r"\s+(?:a\s+|the\s+)?(?:live\s+)?call|live\s+call|call\s+mode|call\s+me|talk\s+live)\W*$", re.I)
_LIVE_END = re.compile(r"^\W*(?:(?:ok(?:ay)?|spidey|jarvis)\W+)*(?:(?:end|stop|close|finish)\s+(?:the\s+|this\s+|our\s+)?"
                       r"(?:live\s+)?call|hang\s+up(?:\s+the\s+call)?)\W*$", re.I)


def route_all(text: str, settings: Settings, find_app=None, spoken: bool = False) -> list[tuple[str, dict]] | None:
    """Split 'open chrome and then open whatsapp' into steps; every step must be understood."""
    if _LIVE_START.match(text.strip()) or _LIVE_END.match(text.strip()):
        return [("live_call", {"on": bool(_LIVE_START.match(text.strip()))})]
    if (m := _TYPING_START.match(text.strip())):
        if not m.group("app"):
            return [("typing_mode", {})]
        literal = route_type_exact(text, spoken)         # used if "in the morning" turns out not to be an app
        raw = literal[0][1].get("text") if literal and literal[0][0] == "browser_type" else ""
        return [("typing_mode", {"app": m.group("app"), **({"raw": raw} if raw else {})})]
    typed = route_type_exact(text, spoken)
    if typed:
        return typed
    if _ACTION_LOG_Q.match(text.strip()):
        return [("show_actions", {})]            # straight from the action log, no model involved
    if _RESUME_Q.match(text.strip()):
        return [("resume_actions", {})]          # only ever from what the person said (the interpreter can't use it)
    raw = re.sub(r"[.!?]+$", "", text.strip().lower())               # (clean_command eats a final "on")
    io = route_io_mode(clean_command(text)) or route_memes(clean_command(text)) or route_memes(raw) or \
        route_pomodoro(clean_command(text)) or route_pomodoro(raw) or route_guide(clean_command(text)) or \
        route_app_access(clean_command(text)) or route_research(clean_command(text)) or route_research(raw) or \
        route_thinking(raw) or route_thinking(clean_command(text))
    if io:
        key = {"research": "goal", "think": "question"}.get(io[0][0])
        if key and io[0][1].get(key):            # the notes file and the question keep your own capitals
            low = io[0][1][key]
            i = text.lower().find(low.lower())
            if i >= 0:
                io[0][1][key] = text[i:i + len(low)]
        return io
    if HEAR_ME.match(text.strip()):
        return [("say", {"text": random.choice(HEAR_ME_REPLIES)})]
    if CAPABILITIES_Q.match(clean_command(text)):
        return [("say", {"text": CAPABILITIES})]
    if BRIEFING_Q.match(re.sub(r"[.!?,]+", "", text.lower()).strip()) or BRIEFING_Q.match(clean_command(text)):
        return [("briefing", {})]
    mem = route_memory(clean_command(text))
    if mem:
        if mem[0][1].get("text"):               # keep your own capitals ("Friday", "Rahul"): the router lowercases
            low = mem[0][1]["text"]
            i = text.lower().find(low)
            if i >= 0:
                mem[0][1]["text"] = text[i:i + len(low)]
        return mem
    if CLICK_TYPE_Q.match(clean_command(text)):
        return [("say", {"text": CLICK_TYPE})]
    # (and as said: clean_command cuts a last "on", which "tv on" needs)
    tv = route_tv(clean_command(text)) or route_tv(re.sub(r"[.!?]+$", "", text.strip().lower()))
    if tv:
        if tv[0][0] == "tv_show":               # a link keeps its capitals (YouTube ids and many paths are case-sensitive)
            low = tv[0][1]["what"]
            i = text.lower().find(low)
            if i >= 0:
                tv[0][1]["what"] = text[i:i + len(low)]
        return tv
    board = route_board(clean_command(text))
    if board:
        return board
    link = _LINK_CMD.match(text)
    if link:                                    # a full link keeps its capitals (YouTube ids, wiki pages are case-sensitive)
        url = link.group(2) or link.group(4)
        summary = bool(link.group(4) or link.group(3))
        return [("open_website", {"url": url})] + ([("browser_read", {"summary": True, "wait_for": url})] if summary else [])
    steps = _route_all(text, settings, find_app)
    for i, (name, args) in enumerate(steps or []):
        if name == "browser_type" and (j := text.lower().find(args.get("text", ""))) >= 0 and args.get("text"):
            # "open google and type Best Phones": the router lowercases, but what you type keeps its capitals
            steps[i] = (name, {**args, "text": text[j:j + len(args["text"])]})
    if steps is None:
        # "Jarvis, can you hear me? Just click on the first video." → the command is in the last sentence.
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if re.search(r"[a-z]", s, re.I)]
        if len(sentences) > 1:
            steps = _route_all(sentences[-1], settings, find_app)
    if steps is None or any(s[0] == "clarify_open" for s in steps):
        # "open the calculator and then tell me a joke" / "what's 5 plus 5 and also open notepad":
        # do the command part, and answer the question part (as a "chat" step).
        t = clean_command(text)
        for m in re.finditer(r"\s*,?\s+\b(?:and then|and also|and|then|also)\s+", t):
            a, b = t[:m.start()].strip(), t[m.end():].strip()
            for cmd, chat, order in ((a, b, 1), (b, a, -1)):
                if not _CHAT_PART.match(chat) and not maybe_math(chat):
                    continue
                done = _route_all(cmd, settings, find_app)
                if done and all(s[0] not in ("clarify_open", "say", "ask_verb") for s in done):
                    return done + [("chat", {"text": chat})] if order == 1 else [("chat", {"text": chat})] + done
    return steps


# "open https://…", "open https://… and summarize it", "summarize https://…" (what spidey sends for a dropped link)
_LINK_CMD = re.compile(r"^\s*(?:(?:please\s+)?(open|go to|visit)\s+(https?://[^\s\"'<>]+)"
                       r"(\s+and\s+(?:then\s+)?(?:summari[sz]e|sum up)(?:\s+it|\s+the page)?)?"
                       r"|(?:summari[sz]e|sum up)\s+(?:this\s+(?:page|link)\s*:?\s*)?(https?://[^\s\"'<>]+))\s*[.!]?\s*$", re.I)
_FAILED = re.compile(r"^(?:I can't|I couldn't|(?:JARVIS's|My) (?:Edge|browser) window isn't|Browser control isn't|Sorry, that didn't work|"
                     r"WhatsApp isn't linked|'.+' isn't one of|.+ isn't on your approved list|There's no video)", re.I)
_CHAT_PART = re.compile(r"^(?:tell me|what|what's|whats|how|why|who|when|where|explain|give me|can you tell|do you know|"
                        r"is it|are you|calculate)\b")


HEAR_ME = re.compile(r"^\W*(?:(?:hey|hello|hi|okay|ok|so)\W+)*(?:jarvis\W+)?(?:hello\W+)?(?:can you hear me|are you (?:still )?there|"
                     r"are you listening|you there|do you hear me)(?:\s+(?:jarvis|now|properly|clearly))?\W*$", re.I)
# "What can you do?" — the 3B model overclaims ("basically everything you can do"), so this answer is fixed.
CAPABILITIES_Q = re.compile(r"^(?:so\s+)?(?:what (?:all )?(?:can|could) you (?:actually |really |even )?do|what are you (?:capable of|able to do)|"
                            r"what do you do|how can you help(?: me)?|what are your (?:features|skills|abilities))(?: for me)?(?: here)?$")
CAPABILITIES = ("I can open your apps, websites, files and folders, and search Google, YouTube or Spotify. I can click, type, "
                "press keys and scroll in your apps, play or pause music and videos, change the volume and screen "
                "brightness, and sum up web pages. I can set reminders and timers, give you a morning briefing, do quick "
                "maths and tell the time anywhere. I can show you a picture of almost anything on spidey's picture board. "
                "Say “type” and I'll type what you say next into your app, word for word, until you say “end”. "
                "Everything else, like questions, look-ups, research, jobs with several steps or remembering things "
                "about you, goes to my brain, your MausBot bot. You choose which apps I may use in the panel's Apps list. "
                "Say “chat mode” to make me answer in text only, or “voice mode” to talk. Or we can just chat.")
HEAR_ME_REPLIES = ["Yep, I can hear you.", "Loud and clear.", "Yes, I'm here."]
# Said right after a scroll / skip / key press: do the same thing again.
_REPEAT = re.compile(r"^(?:do (?:that|it|this|the same)(?: again| one more time)?|again|(?:one )?more(?: time)?|once more|"
                     r"keep going|keep it going|continue|go on|more please|same again|another one|"
                     r"(?:a little|a bit|some) more)$")
_REPEATABLE = {"browser_scroll", "browser_key", "browser_nav"}

# "Can't you do clicks and typing?" — the model answered "I don't have a mouse or keyboard", which is wrong.
_CT = r"(?:clicks?|clicking|typ(?:e|ing)|scroll(?:s|ing)?|press(?:ing)?\s+(?:buttons?|keys?|enter))"
CLICK_TYPE_Q = re.compile(rf"^(?:(?:can'?t|cannot|can|could|don'?t|do|are|aren'?t|will|won'?t)\s+you\s+|you\s+(?:can'?t|cannot|can)\s+)"
                          rf"(?:even\s+|actually\s+|really\s+|not\s+)?(?:do\s+|able\s+to\s+|be\s+able\s+to\s+)?(?:any\s+)?{_CT}"
                          rf"(?:\s*(?:,|and|or|&)\s*{_CT})*(?:\s+(?:things|stuff|for me|at all|on (?:the )?(?:screen|page|browser)))?$|"
                          rf"^(?:do|doing)\s+{_CT}(?:\s+(?:and|or)\s+{_CT})*$|"
                          rf"^{_CT}(?:\s*(?:,|and|or|&)\s*{_CT})+$|"      # "(can you) click and type"
                          rf"^{_CT}\s+(?:in|on|into)\s+(?:a|an|any|the|other)?\s*(?:websites?|apps?|pages?|browsers?|"
                          rf"windows?|programs?|text\s*box(?:es)?|boxes|things|stuff|everything|anything)$")  # "can you type in a website?"
CLICK_TYPE = ("Yes. I can click buttons and links, type, press Enter and scroll, in my browser window and in your other apps. "
              "Just tell me straight out, like “click the first video”, “click play in Spotify” or “type hello in "
              "Notepad”. I won't type in terminals or password boxes, and I ask before anything like Send, Buy or Delete.")


BRIEFING_Q = re.compile(r"^(?:good morning|morning|gm)(?:\s+(?:jarvis|buddy|bro|mate|man))?$|^(?:brief me|give me (?:a|my|the) "
                        r"(?:daily |morning )?(?:briefing|rundown|update)|(?:daily|morning) (?:briefing|update|rundown)|"
                        r"what(?:'s| is| do i have)?\s+(?:on\s+)?(?:for\s+)?(?:my|the)\s+(?:day|plan|plans|schedule)(?:\s+(?:for\s+)?today)?|"
                        r"what(?:'s| is) (?:on )?(?:for )?today|what do i have (?:on )?today|what'?s up for today)$")


def route_memory(t: str) -> list[tuple[str, dict]] | None:
    """'remember that my exam is on Friday', 'what do you remember about me', 'forget that…', 'forget everything about me'."""
    if re.match(r"^(?:forget|delete|erase|wipe|clear)\s+(?:everything|all(?: of it)?|all that)\s+(?:you know\s+|you remember\s+)?"
                r"about me$|^(?:clear|wipe|erase|delete|reset)\s+(?:your|the|my)\s+memory$", t):
        return [("forget_all", {})]
    if re.match(r"^(?:what|what all|what else|tell me what)\s+(?:do|did)\s+you\s+(?:remember|know|recall)\s+about\s+me$|"
                r"^what\s+(?:have\s+you|did\s+you)\s+(?:remembered|saved|learn(?:ed|t))(?:\s+about\s+me)?$|"
                r"^do\s+you\s+remember\s+(?:me|anything\s+about\s+me)$|^(?:show|list|read)\s+(?:me\s+)?your\s+memory$", t):
        return [("recall", {})]
    m = re.match(r"^forget\s+(?:that|about|the fact that)\s+(?P<x>.{3,})$", t)
    if m and m.group("x").strip() not in ("it", "that", "this", "everything"):
        return [("forget", {"text": m.group("x").strip()})]
    m = re.match(r"^(?:remember|note|keep in mind|don'?t forget)\s+(?:that\s+)?(?P<x>(?!to\b|me\b|it\b|this\b).{3,})$", t)
    if m:
        return [("remember", {"text": m.group("x").strip()})]
    return None


_GENERIC_MUSIC = re.compile(r"^(?:(?:a|any|some)\s+)?(?:random\s+|good\s+|nice\s+)?(?:songs?|music|tracks?|something)$")


def route_play_media(t: str) -> list[tuple[str, dict]] | None:
    """'search for lofi and play it' / 'play lofi on spotify' / 'play a random song in spotify': search, then actually
    start the top result (YouTube: first video; Spotify: the top result's play button)."""
    m = re.match(r"^(?:search|look up|find)\s+(?:for\s+)?(?P<q>.+?)\s+and\s+(?:then\s+)?play(?:\s+(?:it|that|one|the (?:first|top) one))?"
                 r"(?:\s+(?:on|in)\s+(?:the\s+)?(?P<s>youtube|you tube|spotify|edge|e|the browser))?$", t) or \
        re.match(r"^(?:play|put on)\s+(?:me\s+)?(?:some\s+)?(?P<q>.+?)\s+(?:on|in)\s+(?:the\s+)?(?P<s>spotify)$", t)
    if not m:
        return None
    q, s = _clean_query(m.group("q")), (m.group("s") or "").replace("you tube", "youtube")
    site = {"spotify": "spotify web", "youtube": "youtube"}.get(s)
    if _GENERIC_MUSIC.match(q):
        q = "today's top hits" if site == "spotify web" else "songs"
    return [("web_search", {"query": q, "site": site, "media": True}), ("browser_media", {"action": "play_result"})]


_WA_WHO = r"(?P<who>(?!(?:him|her|them|it|me)\b)[a-z]+(?:\s+(?!saying|that|on|in|to|and)[a-z]+)?)"


def route_whatsapp_message(t: str) -> list[tuple[str, dict]] | None:
    """'message rahul on whatsapp that I'm coming' → open WhatsApp, open Rahul's chat, type it, then ask before sending."""
    if not re.search(r"\b(?:whatsapp|whats app|watch up|watsapp)\b", t):
        return None
    t = re.sub(r"\b(?:whats app|watch up|watsapp)\b", "whatsapp", t)
    t = re.sub(r"^open\s+(?:the\s+)?whatsapp\s+(?:and\s+(?:then\s+)?)?", "", t)
    wa = r"(?:\s+(?:on|in|via|over|through)\s+whatsapp)"
    m = re.match(rf"^(?:send|message|text|ping|whatsapp)\s+(?:a\s+message\s+to\s+|to\s+)?{_WA_WHO}{wa}?\s*,?\s+"
                 r"(?:saying|that|to say|and say|and tell (?:him|her|them))\s+(?P<msg>.+)$", t) or \
        re.match(rf"^(?:send|say|text)\s+(?P<msg>.+?)\s+to\s+{_WA_WHO}{wa}?$", t) or \
        re.match(rf"^(?:tell|ask)\s+{_WA_WHO}{wa}\s+(?:that\s+)?(?P<msg>.+)$", t)
    if not m:
        return None
    msg = re.sub(r"\bi(?=\b|')", "I", m.group("msg").strip(" '\"“”"))
    return [("open_website", {"url": "whatsapp"}), ("browser_click", {"target": m.group("who")}),
            ("browser_type", {"text": msg[0].upper() + msg[1:] if msg else msg, "submit": True})]


def _route_all(text: str, settings: Settings, find_app=None) -> list[tuple[str, dict]] | None:
    t = clean_command(text)
    wa = route_whatsapp_message(t)
    if wa:
        return wa
    media = route_play_media(t)          # before the "and play…" split below would cut it in two
    if media:
        return media
    # Split only before a verb that has something after it: "type lofi music and search" stays one step.
    parts = [p for p in re.split(rf"(?:\s*,\s*(?:and\s+|then\s+)*|\s*\b(?:and then|and also|and|then|also)\s+)"
                                 rf"(?=(?:{OPEN_VERB}|search|remind|play|type|click|fill|select|choose|tick|scroll|"
                                 rf"keep scrolling|sign up)\b\s*\S)", t) if p]
    routed: list = []
    for p in parts:
        steps = route_screen(p, find_app) or route_access(p, find_app) or route_browser(p) or [route_intent(p, settings, find_app)]
        routed.extend(steps)
    if not routed or not all(routed):
        return None
    # "open chrome and open whatsapp" → just open WhatsApp in Chrome (one window, not two).
    merged: list[tuple[str, dict]] = []
    for step in routed:
        prev = merged[-1] if merged else None
        if prev and prev[0] == "open_app" and _browser(prev[1].get("name")) and step[0] in ("open_website", "web_search") \
                and not step[1].get("browser"):
            merged[-1] = (step[0], {**step[1], "browser": _browser(prev[1]["name"])})
        elif prev and prev[0] == "open_website" and step[0] == "web_search" and not step[1].get("site") \
                and prev[1].get("url") in SEARCH_SITES:
            # "open YouTube and search for X" → search on YouTube, not Google
            merged[-1] = ("web_search", {**step[1], "site": prev[1]["url"], "browser": step[1].get("browser") or prev[1].get("browser")})
        elif prev and prev[0] == "web_search" and step == ("browser_media", {"action": "play"}):
            # "search for X and play it" split in two: a results page has nothing playing yet → start the top result
            merged[-1] = ("web_search", {**prev[1], "media": True})
            merged.append(("browser_media", {"action": "play_result"}))
        else:
            merged.append(step)
    return merged


def _command_start(t: str, m: re.Match) -> bool:
    """A command verb found mid-sentence doesn't count when what comes before makes it a story or a question
    ("I was trying to open the jar", "explain what open source means", "I told him to search for it")."""
    return not re.search(r"\b(?:i|i'm|i'd|i've|he|she|they|we|my|his|her|our|their|trying|tried|try|explain|what|how|why|"
                         r"about|means?|when|if|because|told|asked|tells?|said|says|wants?|wanted)\b", t[:m.start()])


def route_intent(text: str, settings: Settings, find_app=None) -> tuple[str, dict] | None:
    """Fast, deterministic command recognition so a small CPU model never has to pick tools."""
    from .tools import resolve_web_app
    t = clean_command(text)
    if re.search(r"\b(start (?:a )?new conversation|new conversation|forget (?:everything|all of (?:it|that)|that|the past)|"
                 r"reset (?:the )?(?:conversation|chat)|start over|clear (?:the )?(?:chat|conversation))\b", t):
        return "reset_conversation", {}
    site_search = route_site_search(t)
    if site_search:
        return site_search
    m = _LOOKUP.match(t)
    if m:
        return "web_answer", {"query": m.group("q").strip(" ?")}
    wt = world_time(t)
    if wt:
        return "say", {"text": wt}
    m = re.search(r"\b(?:set|start|put|create)\s+(?:a\s+|an\s+)?(?:timer|alarm)\s+(?:for\s+)?(?P<n>.+)$", t)
    if m:
        n = m.group("n").strip()
        clock = re.search(r"\d\s*(?:am|pm|a\.m\.|p\.m\.)|\d:\d|\b(?:morning|evening|tonight|o'?clock)\b", n)
        return "create_reminder", {"text": "your timer's up" if "timer" in t else "your alarm",
                                   "when": n if re.match(r"^(?:in|at|tomorrow)\b", n) else f"at {n}" if clock else f"in {n}"}
    # Windows settings pages: opened from a fixed table only ("open display settings", "open blue tooth settings")
    m = re.match(r"^(?:open|show(?:\s+me)?|go\s+to|take\s+me\s+to)\s+(?:the\s+|my\s+)?(?P<p>[a-z ]+?)\s+settings$", t)
    if m:
        from .tools import settings_key
        key = settings_key(m.group("p"))
        if key:
            return "open_settings", {"page": key}
    m = re.match(r"^(?:open|show(?:\s+me)?|go\s+to|take\s+me\s+to)\s+(?:the\s+|my\s+)?(?P<n>recycle\s+bin|this\s+pc|my\s+computer)"
                 r"(?:\s+folder)?$", t)
    if m:
        return "open_shell_folder", {"name": re.sub(r"\s+", " ", m.group("n"))}
    # "turn on wifi": Windows doesn't let me flip it, but the right settings page can be opened for you
    m = re.match(r"^(?:turn|switch|toggle)\s+(?:(?:on|off)\s+)?(?:the\s+|my\s+)?(?P<p>wi-?fi|bluetooth|airplane(?:\s+mode)?|"
                 r"night\s+light|battery\s+saver)(?:\s+(?:on|off))?$", t)
    if m:
        from .tools import settings_key
        key = settings_key(m.group("p"))
        if key:
            return "open_settings", {"page": key, "flip": True}
    for pattern, reply, offer in CANT_DO:
        if re.search(pattern, t) and not re.match(r"^(?:search|google|look up)\b", t):
            if offer == "SEARCH_TEXT":   # weather, news, prices: the brain (MausBot) looks it up
                return "web_answer", {"query": text.strip().rstrip("?.! ")}
            reply, offer = _cant_offer(t, reply, offer)
            return "cant", {"text": reply, "offer": offer}
    if re.search(r"\b(what('s| is)? (the )?(time|date)|time is it|what day is (it|today)|today's date)\b", t) \
            and not re.search(r"\b(difference|between|zone|in [a-z]+(?: [a-z]+)?$|at [a-z]+$)\b", t):
        return "get_time", {}
    if re.search(r"^summar\w*$|\bsummar\w*\s+(?:(?:our|this|the)\s+(?:conversation|chat|discussion)|what we\b)", t):
        return "summarize_conversation", {}
    if re.search(r"\b(what are|list|show|read)( me)? (my )?(upcoming )?reminders\b|\bany reminders\b", t):
        return "list_reminders", {}
    # "remind me tomorrow at 9 to book it" (the time first) before "remind me to book it tomorrow at 9"
    m = re.search(r"\bremind me (?P<when>(?:in|at|tomorrow|today|tonight|on)\b.*?) (?:to |about )(?P<text>.+)$", t) or \
        re.search(r"\bremind me (?:to |about )?(?P<text>.+?)\s+(?P<when>(?:in|at|tomorrow)\b.+)$", t)
    if m and m.group("when").strip() in ("tomorrow", "in", "at"):
        return "ask_reminder_time", {"text": f"{m.group('text')} tomorrow"}
    if m:
        return "create_reminder", {"text": m.group("text"), "when": m.group("when").strip()}
    m = re.search(r"\bremind me (?:to |about )?(?P<text>.+)$", t)
    if m:  # no time given: ask for it
        return "ask_reminder_time", {"text": m.group("text")}
    if "lock screen" in settings.get("allowed_commands") and \
            re.search(r"^lock\s+(?:my\s+|the\s+|this\s+)?(?:computer|laptop|pc|system|windows|machine|screen)(?:\s+now)?$", t):
        return "run_command", {"name": "lock screen"}
    for name in settings.get("allowed_commands"):
        words = r"\s+(?:my\s+|the\s+)?".join(re.escape(w) for w in name.split())
        if re.search(rf"\b{words}\b", t) and re.search(r"\b(run|check|what|show|tell|do|lock|flush|my|get|find)\b", t):
            return "run_command", {"name": name}
    m = re.search(r"\b(?:find|search for|look for|locate)\s+(?:a |the |my )?(?:files?|documents?)\s*(?:called|named|about|with)?\s+(?P<q>.+)$", t)
    m = m or re.search(r"\b(?:do i have|is there|are there|have i got|have you got)\s+(?:a|an|any|some)\s+"
                       r"(?P<k>(?:files?|documents?|pdfs?|folders?|word (?:files?|documents?)|photos?|images?))\s+"
                       r"(?:called|named|about|with|for)\s+(?P<q>.+?)(?:\s+(?:on|in) (?:my|the) (?:laptop|computer|pc|desktop))?$", t)
    if m:  # "do I have any pdf named gencv" — a 3B model just makes up an answer
        kind = re.sub(r"s$", "", (m.groupdict().get("k") or "").split()[0]) if m.groupdict().get("k") else ""
        kind = {"pdf": "pdf", "folder": "folder", "word": "word", "photo": "photo", "image": "image"}.get(kind, "")
        return "search_files", {"query": f"{m.group('q').strip(' ' + chr(39) + chr(34))} {kind}".strip()}

    # "open whatsapp in chrome", "open up of watch up web in the chrome itself"
    m = re.search(rf"\b{OPEN_VERB}\s+(?:(?:the|my|of|a|up)\s+)*(?P<x>.+?)\s+(?:in|on|with|using|inside|from)\s+(?:(?:the|a|my)\s+)?"
                  rf"(?P<b>{BROWSERS})(?:\s+(?:browser|itself|please|now|app))*$", t)
    if m and _command_start(t, m):
        x, browser = m.group("x").strip(" '\""), _browser(m.group("b"))
        web = resolve_web_app(x)
        if web or ("." in x and " " not in x):
            return "open_website", {"url": web or x, "browser": browser}
        return "web_search", {"query": x, "browser": browser}

    m = re.search(rf"^(?:search(?:\s+the\s+web)?(?:\s+for)?|google|look\s+up)\s+(?P<q>.+?)(?:\s+(?:in|on|using)\s+(?P<b>{BROWSERS}))?$", t)
    if m:
        return "web_search", {"query": m.group("q"), "browser": _browser(m.group("b"))}

    m = re.search(rf"\b(?P<verb>{OPEN_VERB})\s+(?:(?:the|my|of)\s+)?(?P<x>.+?)"
                  r"(?:\s+(?:app|application|website|site|for me|please|now))*$", t)
    # "How do I open a bank account?", "I think I'll open up to my friend" are conversation, not commands.
    if m and (QUESTION_START.match(t) or re.search(r"\bopen(?:ing)? up to\b|\bopen (?:a |an )?(?:bank |new )?account\b", t)
              or not _command_start(t, m)):
        m = None  # "I was trying to open the jar…", "can you explain what open source means" are chat
    if m:
        verb, target = m.group("verb"), m.group("x").strip(" '\"")
        if target in BROWSER_WORDS:
            return "open_app", {"name": "edge"}
        file_words = re.search(r"\b(file|folder|document|pdf|docx?|resume|cv|photos?|notes?|image|images)\b", target)
        short = len(target.split()) <= 3
        exact_app = find_app(target) if find_app and short else None
        if exact_app and file_words and (exact_app[0] == normalize_name(target) or
                                         (normalize_name(target) in APP_ALIASES and "note" not in target)):
            return "open_app", {"name": target}  # "open file explorer" is an app even though it says "file"
        if not file_words:
            app = find_app(target) if find_app and short else None
            web = resolve_web_app(target)
            # An installed app with that exact name wins; otherwise a known web app beats a partial app match.
            if app and (app[0] == normalize_name(target) or not web):
                return "open_app", {"name": target}
            if web:
                return "open_website", {"url": web}
            if not find_app and short and any(target == a or a in target for a in settings.get("approved_apps")):
                return "open_app", {"name": target}
            if "." in target and " " not in target or \
                    target.replace(" ", "") in {s.split(".")[0] for s in settings.get("approved_sites")}:
                return "open_website", {"url": target if "." in target else target.replace(" ", "") + ".com"}
        # Anything else after an explicit "open X" is looked up as a file or folder (and confirmed before opening).
        sentence_like = re.search(r"\b(to|into|about|with|for|on|door|window|you|that|i|can't|cannot)\b", target) and not file_words
        if verb.startswith(("open", "show me", "pull up")) and len(target.split()) <= 6 and not sentence_like \
                and not re.match(r"^(a|an|up|it|that|this)\b", target):
            return "open_file", {"query": target}
        if not file_words and len(target.split()) > 3 and verb.startswith("open"):
            return "clarify_open", {"text": target}
    return None


_ORDINALS = {"first": 0, "1": 0, "1st": 0, "second": 1, "two": 1, "2": 1, "2nd": 1,
             "third": 2, "three": 2, "3": 2, "3rd": 2, "last": -1}


def pick_choice(text: str, names: list[str]) -> int | None:
    """'the second one' → 1, 'number 3' → 2, 'the PDF one'/'GenCV' → index of the matching name."""
    t = text.lower()
    # "not the first one, the second" → ignore what was ruled out.
    t = re.sub(r"\b(?:not|isn'?t|wasn'?t)\s+(?:the\s+|that\s+)?\w+(?:\s+one)?", " ", t)
    for word, idx in sorted(_ORDINALS.items(), key=lambda kv: (m.start() if (m := re.search(rf"\b{re.escape(kv[0])}\b", t)) else 1e9)):
        if re.search(rf"\b{re.escape(word)}\b", t):
            idx = len(names) - 1 if idx == -1 else idx
            if idx < len(names):
                return idx
    words = [w for w in re.findall(r"[a-z0-9]+", t) if len(w) > 2 and w not in ("the", "one", "open", "that", "file", "please",
                                                                             "it's", "its", "was", "and")]
    scores = [sum(w in name.lower() for w in words) for name in names]
    best = max(scores, default=0)
    if best and scores.count(best) == 1:  # only a name that matches better than every other one
        return scores.index(best)
    return None


_INCOMPLETE = re.compile(r"\b(and|but|so|or|because|um+|uh+|like|the|a|to|with|then|if|of)\W*$", re.I)


def looks_incomplete(text: str) -> bool:
    t = text.strip()
    return bool(t) and (t.endswith((",", "...", "…", "-")) or bool(_INCOMPLETE.search(t)))


def speakable(text: str) -> str:
    text = re.sub(r"^\s*(?:assistant|jarvis)\s*[:\-]?\s+(?=[A-Z])", "", text)  # leaked role labels
    text = re.sub(r"^[\s.,;:!?\-–—]+", "", text)                                # stray leading punctuation
    text = re.sub(r"[*_#`>|]+", "", text)
    text = re.sub(r"(\.\s*){2,}|…+", ". ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([.,!?])", r"\1", text).strip()
    return text if re.search(r"[A-Za-z0-9]", text) else ""


def _part_of_day() -> str:
    h = datetime.now().hour
    return "morning" if 5 <= h < 12 else "afternoon" if h < 17 else "evening" if h < 22 else "night"


# ---------- exact arithmetic (a 3B model is unreliable at sums) ----------
_NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
              "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
              "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
              "thousand": 1000, "lakh": 100000, "million": 1000000, "crore": 10000000}


def _words_to_numbers(t: str) -> str:
    def repl(m: re.Match) -> str:
        total, cur = 0, 0
        for w in m.group(0).replace("-", " ").split():
            if w == "and":
                continue
            v = _NUM_WORDS[w]
            if v in (100,):
                cur = (cur or 1) * v
            elif v >= 1000:
                total += (cur or 1) * v
                cur = 0
            else:
                cur += v
        return str(total + cur)
    words = "|".join(sorted(_NUM_WORDS, key=len, reverse=True))
    return re.sub(rf"\b(?:{words})(?:[\s-]+(?:and\s+)?(?:{words}))*\b", repl, t)


def maybe_math(text: str) -> str | None:
    """'what's 17 times 23' → 'That's 391.'  '15 percent of 2400' → '15 percent of 2,400 is 360.'"""
    t = _words_to_numbers(text.lower())
    t = t.replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(\d+(?:\.\d+)?)", t)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        return f"{_fmt(a)} percent of {_fmt(b)} is {_fmt(a * b / 100)}."
    m = re.search(r"square root of\s+(\d+(?:\.\d+)?)", t)
    if m:
        return f"The square root of {_fmt(float(m.group(1)))} is {_fmt(float(m.group(1)) ** 0.5)}."
    if not re.search(r"\b(what'?s|what is|calculate|how much is|compute|tell me)\b|^\s*[\d(]", t):
        return None
    expr = t
    for word, op in [(r"multiplied by|times|into|x(?=\s*\d)", "*"), (r"divided by|by|over", "/"), (r"plus|\+|added to", "+"),
                     (r"minus|less", "-"), (r"to the power of|power", "**"), (r"squared", "**2"), (r"cubed", "**3")]:
        expr = re.sub(rf"\s*\b(?:{word})\b\s*" if word[0].isalpha() else rf"\s*(?:{word})\s*", f" {op} ", expr)
    m = re.search(r"[\d(][\d\s.+\-*/()]*\d[\s)]*(?:\*\*\s*\d+)?", expr)
    if not m or not re.search(r"[+\-*/]", m.group(0)):
        return None
    try:
        value = _safe_eval(m.group(0))
    except ZeroDivisionError:
        return "You can't divide by zero. It's undefined."
    except (ValueError, SyntaxError, OverflowError):
        return None
    return f"That's {_fmt(value)}."


def _safe_eval(expr: str) -> float:
    import ast
    import operator as op
    ops = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv, ast.Pow: op.pow,
           ast.USub: op.neg, ast.UAdd: op.pos}

    def ev(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            if isinstance(node.op, ast.Pow) and abs(ev(node.right)) > 50:
                raise ValueError("exponent too large")
            return ops[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in ops:
            return ops[type(node.op)](ev(node.operand))
        raise ValueError("unsupported")
    return ev(ast.parse(expr.strip(), mode="eval").body)


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.4f}".rstrip("0").rstrip(".")


def _safe_args(args: dict) -> str:
    """Tool name + arguments for the log, with typed text and values reduced to their length."""
    shown = {k: (f"<{len(str(v))} chars>" if k in ("text", "value") else v) for k, v in (args or {}).items()}
    return json.dumps(shown, default=str)


def _topic(request: str) -> str:
    """'can you tell me about hermes agent' -> 'Hermes agent': a few words to name a request out loud."""
    t = re.sub(r"^\W*(?:hey|hi|ok(?:ay)?|so|please|spidey|jarvis)\W+", "", request.strip(), flags=re.I)
    t = re.sub(r"^(?:can|could|would|will) you\s+|^please\s+|^i want you to\s+", "", t, flags=re.I)
    t = re.sub(r"^(?:tell me|find out|look up|search(?: for)?|check|research|explain)\s+(?:about\s+)?", "", t, flags=re.I)
    t = re.sub(r"[?.!]+$", "", t).strip()
    words = t.split()
    t = " ".join(words[:7]) + ("…" if len(words) > 7 else "")
    return f"“{t}”" if t else "that"


class Conversation:
    def __init__(self, settings: Settings, brain: MausBot | None, tools: ToolBox | None, channel: str = "local"):
        self.id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.clock = time.monotonic              # tests swap in a fake clock (questions expire)
        self.notify = None                       # set by the engine: call(event dict), e.g. {"type": "resume"}
        self._pending: ToolResult | None = None
        self._pending_at = 0.0
        self.settings = settings
        self.brain = brain                       # MausBot; None for phone callers who aren't the owner
        self.thread: str | None = None           # this conversation's thread in MausBot
        self.on_thread = None                    # set by the server: remembers the thread across restarts
        self.last_brain_at = 0.0                 # when the brain last answered (a thread idle for a while is slow to wake)
        self._warm_task: asyncio.Task | None = None
        self.tools = tools
        self.channel = channel
        self.history: list[dict] = []
        self._learning: set = set()              # background tasks (memes, answers MausBot finishes later)
        self.last_step: tuple | None = None      # (tool, args, when) of the last repeatable action, for "again"
        self.metrics: dict = {}
        self._spoken_in_turn: list[str] = []
        self.last_action: tuple[str, dict] | None = None     # for "no, I meant …"
        self.awaiting_reminder: str | None = None           # "remind me tomorrow to X" → "what time?"
        self._reminder_tomorrow = False
        self.awaiting_verb: str | None = None               # "open" → "what should I open?" → "youtube"
        self.reply_kind = "tool"      # what the sentence being spoken is: "chat" (MausBot) or "tool" (a command)
        self.spoken_input = False     # set by the engine: this turn came from the mic (else typed)
        self.typing: dict | None = None   # typing mode: {"hwnd": window (None = my Edge), "where", "at", "n"}
        self._pictures = None         # board.Pictures (Wikipedia), made on the first "show me a picture of …"
        self._recent_memes: list[str] = []   # the last few meme templates shown (so the next one is different)
        self._meme_turn = 0                  # replies so far (meme_rate "sometimes": about every third one)
        self.say_later = None                # set by the server: speak a line outside a turn (MausBot's late answers)
        self.show_brain = None               # set by the server: bring the MausBot window to the front (approvals)
        self.jobs: dict[str, dict] = {}      # MausBot threads still busy: {thread: {"text", "since", "state", "bot", ...}}
        self.team: dict = {}                 # set by the server: other MausBot bots by name (mausbot.team_from_env)
        self.team_names: list[str] = []      # every bot's name in MausBot, connected or not (mausbot.bot_names)
        self.bot_threads: dict[str, str] = {}   # one MausBot thread per team bot
        self.live_call = None                # set by the engine: start (True) or end (False) a live call, returns what to say

    @property
    def pending(self) -> ToolResult | None:
        return self._pending

    @pending.setter
    def pending(self, value: ToolResult | None) -> None:
        self._pending, self._pending_at = value, (self.clock() if value else 0.0)


    async def reply(self, user_text: str) -> AsyncIterator[str]:
        """Yield speakable sentences; afterwards react with a mood (and now and then a meme)."""
        typing = self.typing is not None                 # typing mode gets no reactions
        async for sentence in self._reply(user_text):
            yield sentence
        if not typing and self.typing is None:
            self._meme_later(user_text)

    def _meme_later(self, user_text: str) -> None:
        """Spidey reacts to every turn: a mood at once (from the words, nothing sent anywhere), then now and then a
        reaction picture for the moment in its meme panel (setting meme_rate). Nothing is sent anywhere."""
        from . import memes
        maker = getattr(self.tools, "memes", None) if self.tools else None
        if maker is None or self.notify is None or self.channel != "local":
            return
        last = next((m for m in reversed(self.history) if m["role"] == "assistant"), {})
        answer = "" if last.get("tainted") or last.get("screen") else str(last.get("content") or "")
        mood = memes.guess_mood(user_text, answer)
        self._show({"type": "mood", "mood": mood})             # spidey acts out every mood, memes or not…
        if self.settings.get("memes") is False:
            return
        self._meme_turn += 1
        if memes.should_show(self.settings.get("meme_rate") or "sometimes", mood, self._meme_turn):
            self._meme_soon(mood)                                # …a meme now and then

    def react_moment(self, key: str, detail: str = "") -> bool:
        """A meme for something that happened rather than something said: a break nudge, late at night, a finished
        focus round, a video on the mini TV. key is from a fixed list (memes.MOMENTS, or "tv"); detail is only ever a
        video title, cleaned. False when memes are off or there's nowhere to show it."""
        from . import memes
        if getattr(self.tools, "memes", None) is None or self.notify is None or self.channel != "local" or \
                self.settings.get("memes") is False:
            return False
        if key == "tv":
            mood = "excited"
        elif key in memes.MOMENTS:
            mood = memes.MOMENTS[key][2]
        else:
            return False
        self._show({"type": "mood", "mood": mood})
        self._meme_soon(mood)
        return True

    def _meme_soon(self, mood: str) -> None:
        """In the background: a reaction picture for the mood."""
        from . import memes
        from .board import STORE
        maker = self.tools.memes

        async def go():
            pick = memes.fallback_pick(mood)
            try:
                png = await asyncio.to_thread(maker.make, pick)
            except Exception as exc:
                self._log("tool", f"meme failed: {type(exc).__name__}: {exc}")
                return
            self._recent_memes = (self._recent_memes + [pick["t"]])[-4:]
            self._show({"type": "meme", "id": STORE.put(png), "mood": pick["mood"], "template": pick["t"]})
        try:
            task = asyncio.get_running_loop().create_task(go())
        except RuntimeError:
            return
        self._learning.add(task)
        task.add_done_callback(self._learning.discard)


    async def _ask(self, request: str) -> tuple[str, bool]:
        """Hand a request to the brain (MausBot) in this conversation's thread. Returns what to say, and whether it is
        MausBot's own answer (False: a line about why there's no answer yet)."""
        if self.brain is None:
            return SAY_BRAIN["no_brain"], False
        if (self.jobs or _TEAM_STATUS.search(request)) and _ASK_STATUS.search(request) and len(request) < 80:
            return self._jobs_status(), True
        bot, words = self._addressed(request)
        if bot:
            return await self._ask_bot(bot, words)
        waiting = [j for j in self.jobs.values() if j["state"] == "needs_approval"]
        if waiting and _APPROVE.match(request):
            if self.show_brain:
                self.show_brain()
            return (f"I've brought up the MausBot window, sir. Approve {waiting[-1]['topic']} there and I'll carry on."
                    if self.show_brain else SAY_BRAIN["needs_approval"]), True
        note = ""
        if self.thread in self.jobs:                  # that thread is busy (working, or waiting for an OK): never get stuck
            job = self.jobs[self.thread]               # behind it; this request starts a fresh one, the old one is followed
            if not job.get("reminded"):
                job["reminded"] = True
                note = (f" By the way, {job['topic']} is still waiting for your OK in the MausBot window."
                        if job["state"] == "needs_approval" else f" And I'm still working on {job['topic']}.")
            self._set_thread(None)
        if self._warm_task is not None:               # a warm-up in flight finishes first: a thread takes one message at a time
            try:
                await asyncio.wait([self._warm_task])
            except Exception:                         # noqa: BLE001 — a task from another event loop: just carry on
                pass
            self._warm_task = None
        spoken = self.channel == "phone" or self.settings.get("io_mode") != "chat"
        sent = time.monotonic()
        reply = await self.brain.ask(request, self.thread, spoken=spoken)
        if reply.state in ("working", "needs_approval") and self.thread and time.monotonic() - sent < BUSY_S:
            # "busy" straight back: the thread is still held by an earlier job (one from before a restart, say),
            # not by this request. Keep following that one, and ask this on a fresh thread.
            old = self.thread
            self.jobs.setdefault(old, {"text": "", "topic": "an earlier request", "since": sent, "state": reply.state,
                                       "told": True, "reminded": True})
            self._follow_later(old)
            self._set_thread(None)
            reply = await self.brain.ask(request, None, spoken=spoken)
        if reply.state == "error" and self.thread:    # the thread is gone (deleted in MausBot): start a new one
            self._set_thread(None)
            reply = await self.brain.ask(request, None, spoken=spoken)
        self.last_brain_at = time.monotonic()
        self._set_thread(reply.thread or self.thread)
        if self.on_thread:
            self.on_thread(self.thread)               # remembered with the time: a thread idle for long is slow to wake
        if reply.state in ("working", "needs_approval") and reply.thread:
            self.jobs[reply.thread] = {"text": request, "topic": _topic(request), "since": time.monotonic(),
                                       "state": reply.state, "told": reply.state == "needs_approval"}
            self._follow_later(reply.thread)
            self._jobs_changed()
            if reply.state == "needs_approval":
                return f"I need your OK before I go on with {self.jobs[reply.thread]['topic']}, sir. " \
                       "It's waiting in the MausBot window.", False
            return random.choice(("Give me a moment on that, sir. I'll come back to you.",
                                  "That needs a bit more thought, sir. I'll come back to you shortly.",
                                  "Working on it, sir. I'll tell you as soon as I have it.")), False
        if reply.state == "done" and reply.text:
            return reply.text + note, True
        return SAY_BRAIN.get(reply.state, SAY_BRAIN["error"]), False

    def _jobs_status(self) -> str:
        """What's still open across every bot, said plainly: 'what are you working on?' gets the truth."""
        if not self.jobs:
            who = ", ".join(["Jarvis", *self.team]) if self.team else ""
            return "Nothing's running right now, sir." + (f" Connected and ready: {who}." if who else "")
        parts = []
        for job in self.jobs.values():
            mins = int((time.monotonic() - job["since"]) // 60)
            ago = "just now" if mins < 1 else "a minute ago" if mins == 1 else f"{mins} minutes ago"
            who = f"{job['bot']} is on " if job.get("bot") else ("I'm on " if len(self.jobs) == 1 else "I'm on ")
            parts.append(f"{who}{job['topic']}, asked {ago}: " + (
                "waiting for your OK in the MausBot window" if job["state"] == "needs_approval" else "still in progress"))
        return ("" if len(parts) == 1 else "Here's where things stand, sir. ") + "; ".join(parts) + "."

    def _jobs_changed(self) -> None:
        """Live status for the panel and the floating bot: every open job, which bot has it, and its state."""
        if self.notify:
            now = time.monotonic()
            self.notify({"type": "jobs", "jobs": [
                {"bot": j.get("bot") or "Jarvis", "topic": j["topic"].strip("“”"), "state": j["state"],
                 "seconds": int(now - j["since"])} for j in self.jobs.values()]})

    def _addressed(self, request: str) -> tuple[str | None, str]:
        """'ask Coach to prep me for Acme', 'tell Relay …', 'Coach, …': the bot's name and the request itself.
        Jarvis is the main brain, so a request for Jarvis just goes the usual way."""
        names = {n.lower(): n for n in [*self.team_names, *self.team] if n.lower() != "jarvis"}
        if not names:
            return None, request
        alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        m = re.match(rf"^\W*(?:(?:please\s+)?(?:ask|tell|have|get|let|message)\s+({alt})\b\s*(?:to\s+|if\s+|whether\s+|that\s+)?"
                     rf"|({alt})\s*[,:]\s*)(.+)$", request.strip(), re.I)
        if not m:
            return None, request
        name = names[(m.group(1) or m.group(2)).lower()]
        return name, m.group(3).strip()

    async def _ask_bot(self, name: str, request: str) -> tuple[str, bool]:
        """Hand work to another MausBot bot and keep track of it. A bot whose Bot API isn't turned on yet: the request
        goes to Jarvis instead, and Spidey says so."""
        member = self.team.get(name)
        if member is None:
            text, ok = await self._ask(f"[The user asked for your {name} bot, which Spidey can't reach directly.] {request}")
            return f"{name} isn't connected to me yet, sir, so I took it myself. {text}", ok
        spoken = self.channel == "phone" or self.settings.get("io_mode") != "chat"
        thread = self.bot_threads.get(name)
        if thread in self.jobs:                       # that bot is still busy with an earlier job: a fresh thread
            thread = None
        reply = await member.ask(request, thread, spoken=spoken)
        if reply.state == "error" and thread:
            reply = await member.ask(request, None, spoken=spoken)
        if reply.thread:
            self.bot_threads[name] = reply.thread
        if reply.state in ("working", "needs_approval") and reply.thread:
            self.jobs[reply.thread] = {"text": request, "topic": _topic(request), "since": time.monotonic(),
                                       "state": reply.state, "told": reply.state == "needs_approval", "bot": name}
            self._follow_later(reply.thread, member)
            self._jobs_changed()
            if reply.state == "needs_approval":
                return f"{name} needs your OK before it goes on, sir. It's waiting in the MausBot window.", False
            return f"I've handed that to {name}, sir. I'll tell you when it's done.", False
        if reply.state == "done" and reply.text:
            return f"{name} says: {reply.text}", True
        why = {"offline": "I can't reach it right now", "refused": "it turned down my key",
               "not_set_up": "it isn't set up"}.get(reply.state, "it didn't give me an answer")
        return f"Sorry, sir, {name} didn't answer: {why}.", False

    def _set_thread(self, thread: str | None) -> None:
        if thread != self.thread:
            self.thread = thread
            if self.on_thread:
                self.on_thread(thread)

    def warm_soon(self) -> None:
        """Wake the MausBot thread in the background before a call needs it: a thread idle for a while takes 9-17 s to
        answer its next message, and a call connects in about 6 s. Does nothing when the thread was used a moment ago."""
        if self.brain is None or not getattr(self.brain, "configured", False) or self._warm_task is not None:
            return
        if self.thread and time.monotonic() - self.last_brain_at < WARM_IDLE_S:
            return

        async def warm() -> None:
            try:
                reply = await self.brain.ask(WARM_TEXT, self.thread)
                if reply.state == "error" and self.thread:
                    self._set_thread(None)
                    reply = await self.brain.ask(WARM_TEXT, None)
                if reply.thread:
                    self._set_thread(reply.thread)
                self.last_brain_at = time.monotonic()
            except Exception:                         # noqa: BLE001 — warming is best effort
                pass
        try:
            self._warm_task = asyncio.get_running_loop().create_task(warm())
        except RuntimeError:
            self._warm_task = None

    def _follow_later(self, thread: str, bot=None) -> None:
        """A MausBot job that outlasted the wait: keep asking in the background, and say the answer when it comes."""
        brain = bot or self.brain

        async def follow():
            end = time.monotonic() + FOLLOW_S
            try:
                misses = 0
                while time.monotonic() < end:
                    await asyncio.sleep(3)
                    reply = await brain.follow(thread)
                    job = self.jobs.get(thread)
                    if job is None:
                        return
                    if reply.state in ("offline", "error"):       # MausBot restarting or a blip: keep following
                        misses += 1
                        if misses < 10:
                            continue
                        break
                    misses = 0
                    if reply.state in ("working", "needs_approval"):
                        if reply.state == "needs_approval" and not job["told"] and self.say_later:
                            who = f"{job['bot']} needs" if job.get("bot") else "I need"
                            self.say_later(f"{who} your OK to go on with {job['topic']}, sir. It's in the MausBot window.")
                        job["told"] = job["told"] or reply.state == "needs_approval"
                        if job["state"] != reply.state:
                            job["state"] = reply.state
                            self._jobs_changed()
                        continue
                    if reply.state == "done" and reply.text:
                        answer = " ".join(s for s in SENTENCE_SPLIT.split(speakable(reply.text)) if s)
                        took = time.monotonic() - job["since"]
                        said = answer if took < 45 or not job["text"] else f"About {job['topic']}, sir. {answer}"
                        if job.get("bot"):
                            said = f"{job['bot']} is done with {job['topic']}, sir. {answer}"
                        self.history.append({"role": "assistant", "content": said})
                        self._log("assistant", said)
                        if self.say_later:
                            self.say_later(said)
                        return
                    if reply.state == "done":
                        return                            # finished with nothing to say
                    break
                job = self.jobs.get(thread)
                if job is not None and self.say_later:     # gave up: say so rather than go quiet
                    who = job.get("bot") or "I"
                    self.say_later(f"{who} lost track of {job['topic']}, sir. The MausBot window has where it got to.")
            finally:
                if self.jobs.pop(thread, None) is not None:
                    self._jobs_changed()
        try:
            task = asyncio.get_running_loop().create_task(follow())
        except RuntimeError:
            return
        self._learning.add(task)
        task.add_done_callback(self._learning.discard)

    def mark_interrupted(self, spoken: list[str]) -> None:
        """Barge-in: remember only what the user actually heard."""
        for msg in reversed(self.history):
            if msg["role"] == "assistant":
                if not msg.get("screen"):                 # a window's words were never kept, so there's nothing to trim
                    msg["content"] = (" ".join(spoken) + " —") if spoken else "—"
                break

    async def _reply(self, user_text: str) -> AsyncIterator[str]:
        t0 = time.perf_counter()
        self.metrics = {"llm_first_token": None, "first_sentence": None}
        self.reply_kind = "tool"
        self._log("user", user_text)

        if self.typing is not None and self.tools:  # typing mode: this is text to type, not a command
            async for s in self._typing_turn(user_text):
                yield s
            return
        if self.settings.get("brain_direct") and self.channel == "local":
            # straight to MausBot, as in its own app: only starting or ending a call stays here
            said = user_text.strip()
            if _LIVE_START.match(said) or _LIVE_END.match(said):
                async for s in self._run_tool(t0, "live_call", {"on": bool(_LIVE_START.match(said))}):
                    yield s
                return
            self.history.append({"role": "user", "content": said})
            async for s in self._generate(t0, said):
                yield s
            return
        if self.pending and self.pending.choices:  # waiting on "which one?"
            action, self.pending = self.pending, None
            picked = pick_choice(user_text, [name for name, _ in action.choices])
            if picked is not None:
                result = await asyncio.to_thread(action.choices[picked][1])
                self.history.append({"role": "user", "content": user_text})
                for s in self._say_fixed(result.text):
                    yield s
                return
            if NO.search(user_text) or re.search(r"\bnone\b", user_text, re.I):
                self.history.append({"role": "user", "content": user_text})
                for s in self._say_fixed("Okay, never mind."):
                    yield s
                return
            names = " ".join(name.lower() for name, _ in action.choices)
            said = [w for w in re.findall(r"[a-z0-9]{4,}", user_text.lower()) if w not in ("open", "that", "this", "file", "folder")]
            if YES.search(user_text) or (len(user_text.split()) <= 12 and any(w in names for w in said)):
                # "yes" or a name several options share doesn't say which one: keep the question open
                self.pending = action
                self.history.append({"role": "user", "content": user_text})
                options = "first or second" if len(action.choices) == 2 else "first, second or third"
                for s in self._say_fixed(f"Which one? Say {options}."):
                    yield s
                return
            # Anything else: treat as a new request.
        elif self.pending:  # waiting on a yes/no
            action, asked_at = self.pending, self._pending_at
            self.pending = None
            expired = self.clock() - asked_at > action.expires_s
            if expired and (YES.search(user_text) or STRICT_YES.match(user_text)):
                self.history.append({"role": "user", "content": user_text})
                for s in self._say_fixed(SAY_TIMED_OUT):
                    yield s
                return
            if not expired and (STRICT_YES.match(user_text) if action.risk == "high" else YES.search(user_text)):
                if action.verify and not await self._still_same(action.verify):
                    self.history.append({"role": "user", "content": user_text})
                    for s in self._say_fixed(SAY_CHANGED):       # the screen moved on since I asked: do nothing
                        yield s
                    return
                result = await asyncio.to_thread(action.run_confirmed)
                # an offer wrapping a confirmable action: one yes never also answers a second, risky question
                while result.needs_confirmation and result.run_confirmed and result.risk != "high":
                    result = await asyncio.to_thread(result.run_confirmed)
                self.history.append({"role": "user", "content": user_text})
                if result.needs_confirmation:
                    self.pending = result
                for s in self._say_fixed(result.confirm_prompt if result.needs_confirmation else result.text):
                    yield s
                return
            if NO.search(user_text):
                self.history.append({"role": "user", "content": user_text})
                for s in self._say_fixed("Okay, I won't."):
                    yield s
                return
            # Anything else: treat as a new request and drop the pending action.

        self.history.append({"role": "user", "content": user_text})
        steps = None
        if self.tools and self.awaiting_reminder:
            # Answer to "What time?" for a reminder: "at 9", "9 am", "in the evening at 7"
            from .tools import parse_when
            when = re.sub(r"^\W*(?:(?:ok(?:ay)?|so|um+|uh+|maybe|make it|like)\W+)*", "", user_text.strip().lower()).rstrip(".!?")
            cands = (when, f"at {when}", f"tomorrow {when}", f"tomorrow at {when}")
            if self._reminder_tomorrow and "tomorrow" not in when and not when.startswith("in "):
                cands = (f"tomorrow {when}", f"tomorrow at {when}")  # "remind me tomorrow…" → "9 am" means tomorrow 9 AM
            for cand in cands:
                if parse_when(cand):
                    steps = [("create_reminder", {"text": self.awaiting_reminder, "when": cand})]
                    break
            self.awaiting_reminder = None
        if self.tools and self.awaiting_verb and not steps:
            # Answer to "Sure, what should I open?": "youtube" → "open youtube"
            verb, self.awaiting_verb = self.awaiting_verb, None
            if NO.search(user_text) and len(user_text.split()) <= 4:
                for s in self._say_fixed("Okay, never mind."):
                    yield s
                return
            if verb == "type":  # the answer is the text itself, word for word ("hello there" keeps its "hello")
                text = user_text.strip().rstrip(".!?")
                steps = [("browser_type", {"text": text, "submit": False})] if text else None
            else:
                steps = route_all(user_text, self.settings, self.tools.find_app) or \
                    route_all(f"{verb} {clean_command(user_text)}", self.settings, self.tools.find_app)
        m = re.match(r"^\W*(?:no,?\s*|nah,?\s*)?(?:i meant|i mean|i said)\s+(?P<q>.+?)[.!?]*$", user_text.strip(), re.I)
        if not steps and m and self.last_action:
            name, args = self.last_action
            q = m.group("q").strip()
            if name == "web_search":
                steps = [(name, {**args, "query": q})]
            elif name in ("open_app", "open_file"):
                steps = [route_intent(f"open {q}", self.settings, self.tools.find_app) or (name, args)]
        if not steps and self.tools and self.channel == "local" and _RESUME_BARE.match(user_text) \
                and self.tools.gate.killed.is_set():
            steps = [("resume_actions", {})]    # plain "resume" means media play unless automation is stopped
        if not steps and self.tools and self.last_step and time.monotonic() - self.last_step[2] < 120 \
                and _REPEAT.match(clean_command(user_text) or user_text.lower().strip(" .!?")):
            steps = [self.last_step[:2]]     # "keep going" / "do that again" / "more" after a scroll or a skip
        if not steps and self.tools and self.channel == "local":
            steps = self._followup(user_text)           # "the second one" / "next one" right after a list or a find
        if not steps:
            steps = route_all(user_text, self.settings, self.tools.find_app, self.spoken_input) if self.tools else None
            if self.tools and self.channel == "local" \
                    and not any(s[0] in ("plan_stop", "plan_status", "research_stop", "research_status") for s in steps or []):
                from .planner import action_parts, plan_request, wants_plan
                covered = bool(steps) and len(steps) >= len(action_parts(user_text)) \
                    and all(s[0] != "clarify_open" for s in steps)   # the rules did each part ("chat" parts go to MausBot)
                if plan_request(user_text) or (wants_plan(user_text, steps) and not covered):
                    steps = [("plan", {})]     # several steps the fixed rules can't do on their own: all of it to MausBot
        if steps:
            steps = [(n, {**a, "goal": user_text.strip()} if n == "browser_task" and len(steps) == 1 else a)
                     for n, a in steps]                 # the agent gets your own words, capitals and all
            for i, (name, args) in enumerate(steps):
                if name == "chat":  # the question half of "open notepad and tell me a joke"
                    answer = maybe_math(args["text"])
                    if answer:
                        for s in self._say_fixed(answer):
                            yield s
                    else:
                        async for s in self._generate(t0, args["text"]):
                            yield s
                    continue
                if name in BRAIN_TOOLS:   # research, plans, "think harder", look-ups, web tasks, memory: MausBot's part
                    words = user_text.strip() if len(steps) == 1 else next(
                        (str(args[k]) for k in ("goal", "request", "question", "query", "text", "what") if args.get(k)),
                        user_text.strip())
                    async for s in self._generate(t0, words):
                        yield s
                    continue
                if name in ("web_search", "open_app", "open_file", "open_website"):
                    self.last_action = (name, args)
                async for s in self._run_tool(t0, name, args):
                    yield s
                if self.pending:  # a step needs a yes/no or a choice: stop here
                    break
                if i < len(steps) - 1 and _FAILED.match(self.history[-1]["content"]):
                    break  # "I can't see “rahul” on this page." — typing into the wrong chat next would be worse
            return
        answer = maybe_math(user_text)
        if answer:
            self.metrics["llm_first_token"] = self.metrics["first_sentence"] = time.perf_counter() - t0
            for s in self._say_fixed(answer):
                yield s
            return
        async for s in self._generate(t0, user_text.strip()):
            yield s

    def _notify_typing(self) -> None:
        """Tell spidey and the panel whether typing mode is on (they show "typing into Notepad · say end")."""
        if self.notify:
            mode = self.typing
            self.notify({"type": "typing", "on": bool(mode), "where": mode["where"] if mode else "",
                         "count": mode["n"] if mode else 0})

    async def _typing_turn(self, user_text: str) -> AsyncIterator[str]:
        """Typing mode: what you say or type goes into the window as it is, until “end”. Never a command, never Enter.
        It switches itself off after a few quiet minutes, after a failed type, or when the kill switch is pressed."""
        mode, self.typing = self.typing, None
        text = user_text.strip()
        self.history.append({"role": "user", "content": "(text for typing mode)"})   # your words don't go to a model
        if _TYPING_END.match(text) or (self.spoken_input and _TYPING_END_HEARD.match(text)):
            self._notify_typing()
            n = mode["n"]
            for s in self._say_fixed(f"Typing mode off. I typed {n} {'piece' if n == 1 else 'pieces'} into {mode['where']}."
                                     if n else "Typing mode off."):
                yield s
            return
        if self.clock() - mode["at"] > TYPING_IDLE_S:
            self._notify_typing()
            for s in self._say_fixed("Typing mode switched itself off after three quiet minutes, so I didn't type that. "
                                     "Say “type” to start again."):
                yield s
            return
        if mode["n"] and text[:1] not in ".,;:!?)…'\"”’":
            text = " " + text                              # pieces join up like one sentence
        result = await asyncio.to_thread(self.tools.dictate, mode["hwnd"], text)
        self._log("tool", f"dictate(chars={len(text)}) -> {'typed' if result.text.startswith('Typed') else result.text}")
        if not result.text.startswith("Typed") or self.tools.gate.killed.is_set():
            self._notify_typing()
            for s in self._say_fixed(f"{result.text} Typing mode is off."):
                yield s
            return
        mode["n"], mode["at"] = mode["n"] + 1, self.clock()
        self.typing = mode
        self._notify_typing()
        self.history.append({"role": "assistant", "content": "(typed it)"})
        if not self.spoken_input:
            yield "Typed."                                 # by voice it stays quiet, so it never talks over you

    def _followup(self, user_text: str) -> list[tuple[str, dict]] | None:
        """Short answers that only mean something right after a list ("no, the second one") or a find ("next one"). Only the
        person's own words reach here, and only while the list (30 s) or the find (2 min) is still fresh."""
        t = clean_command(user_text)
        if self.tools.candidates_fresh() and (m := _PICK_FOLLOWUP.match(t)):
            raw = m.group("o") or m.group("p")
            return [("screen_pick", {"n": int(raw) if raw.isdigit() else _ORD_NUM[raw]})]
        if self.tools.find_followup_fresh() and (m := _FIND_FOLLOWUP.match(t)):
            return [("browser_find", {"step": -1 if (m.group("d") or "").startswith("prev") else 1})]
        return None

    @staticmethod
    async def _still_same(verify) -> bool:
        """The re-check at the moment of a yes. If it can't be run, the answer is no."""
        try:
            return bool(await asyncio.to_thread(verify))
        except Exception:
            return False


    async def summarize(self) -> str:
        convo = "\n".join(f"{m['role']}: {m['content']}" for m in self.history if m["role"] in ("user", "assistant"))
        if not convo:
            return "Nothing has been said yet."
        text, _ = await self._ask("Summarize this conversation with Spidey in 3-5 short bullet points: topics, decisions, "
                                  "actions taken, follow-ups.\n\n" + convo)
        return text.strip()

    # ---- internals ----
    async def _screen_summary(self, result: ToolResult) -> ToolResult:
        """'Summarize this window': only when the person turned on screen_to_cloud does the redacted text go to the brain
        (MausBot), as fenced data, and then Spidey says so. Otherwise, or with no answer: the outline read aloud."""
        if not self.settings.get("screen_to_cloud"):
            return result
        block = untrusted(result.payload, "window", limit=3000)
        out, ok = await self._ask("Summarize what this window shows, in two or three short spoken sentences. No lists. Only "
                                  "use what's in the text. " + FENCE_RULE + "\n\n" + block)
        said = speakable(strip_urls(out.strip().strip('"“”'))) if ok else ""
        if not said:
            return result
        said += " (I used MausBot for that, because you turned that on.)"
        if result.flagged:
            said += " " + SAY_INJECTION
        return ToolResult(said, data=True, log=result.log, flagged=result.flagged)

    async def _run_tool(self, t0: float, name: str, args: dict) -> AsyncIterator[str]:
        if name == "screen_read" and self.tools and not args.get("app") and args.get("mode", "read") in ("read", "summary") \
                and self.tools.edge_is_current():
            name, args = "browser_read", {"summary": True}      # JARVIS's own Edge was used last: "read this" is its page
        if name == "summarize_conversation":
            result = ToolResult(await self.summarize())
        elif name == "say":
            result = ToolResult(args.get("text", ""))
        elif name == "cant":
            offer = args.get("offer")
            if offer and self.tools:
                result = ToolResult(args["text"], True, args["text"], lambda o=offer: self.tools.call(*o))
            else:
                result = ToolResult(args["text"])
        elif name == "ask_reminder_time":
            self.awaiting_reminder = args.get("text") or "reminder"
            day = "tomorrow" if "tomorrow" in self.awaiting_reminder else ""
            self._reminder_tomorrow = bool(day)
            self.awaiting_reminder = re.sub(r"\s+", " ", re.sub(r"\btomorrow\b", "", self.awaiting_reminder)).strip() or "reminder"
            result = ToolResult(f"Sure, what time{(' ' + day) if day else ''}?")
        elif name == "ask_verb":
            self.awaiting_verb = args.get("verb")
            result = ToolResult(args.get("text", "Sure, what should I do?"))
        elif name == "typing_mode":
            app = args.get("app") or ""
            target = await asyncio.to_thread(self.tools.typing_target, app) if self.channel == "local" else \
                "I only type for you from the laptop itself."
            if isinstance(target, str) and app and self.channel == "local" and not self.tools.find_app(app):
                # "type in the morning": not an app at all, so those are the words to type
                async for s in self._run_tool(t0, "browser_type", {"text": args.get("raw") or f"in {app}", "submit": False}):
                    yield s
                return
            if isinstance(target, str):
                result = ToolResult(target)
            else:
                hwnd, where = target
                self.pending, self.awaiting_verb = None, None
                self.typing = {"hwnd": hwnd, "where": where, "at": self.clock(), "n": 0}
                self._notify_typing()
                how = "type" if self.settings.get("io_mode") == "chat" else "say"
                result = ToolResult(f"Typing mode on. Everything you {how} now goes into {where}, word for word. "
                                    f"{how.capitalize()} “end” when you're done.")
        elif name == "reset_conversation":
            self.history.clear()
            self.pending = None
            self._set_thread(None)          # a fresh thread in MausBot too
            result = ToolResult("Okay, fresh start. What do you need?")
        elif name == "live_call":
            result = ToolResult(await self.live_call(bool(args.get("on"))) if self.live_call and self.channel == "local"
                                else "I can only start a live call on the laptop itself.")
        elif name == "briefing":
            self.reply_kind = "chat"                  # spoken in the natural voice, like a person would
            result = ToolResult(await self._briefing())
        elif name in ("show_picture", "show_my_picture", "board_close"):
            result = await self._board(name, args)
        elif name in ("tv_show", "tv_on", "tv_off", "tv_control", "tv_size", "tv_what"):
            result = await self._tv(name, args)
        elif name == "pomodoro":
            result = self._pomodoro(args)
        elif name == "guide_stop":                        # e.g. after a restart: clear a step left in the island
            self._show({"type": "guide", "on": False, "step": "Okay, no guide running."})
            result = ToolResult("I'm not guiding anything right now.")
        elif name == "app_access":
            result = self._app_access(args)
        elif name == "set_companion":
            on = bool(args.get("on"))
            self.settings.update({"companion": on})
            result = ToolResult("Okay, I'll nudge you about breaks and sleep again." if on else
                                "Okay, no more break or sleep nudges. Say “nudges on” to bring them back.")
        elif name == "set_memes":
            on = bool(args.get("on"))
            self.settings.update({"memes": on})
            self._show({"type": "memes", "on": on})
            result = ToolResult("Memes are back on. Brace yourself." if on else
                                "Okay, no more memes. Say “memes on” whenever you miss them.")
        elif name == "set_io_mode":
            chat = args.get("mode") == "chat"
            self.settings.update({"io_mode": "chat" if chat else "voice"})
            result = ToolResult("Okay, chat mode. I'll stay quiet and answer in text. Say or type “voice mode” to hear me again."
                                if chat else "Voice mode on. I'll talk again, and the talk shortcut listens to you.")
        elif name == "browser_read":
            page = await asyncio.to_thread(self.tools.browser_read)
            want = urlparse(args.get("wait_for") or "").hostname or ""
            for _ in range(16):                   # just opened: give the page up to ~8 s to load before reading it
                if not want or not page or (want in (page.get("url") or "") and len(page.get("text") or "") > 200):
                    break
                await asyncio.sleep(0.5)
                page = await asyncio.to_thread(self.tools.browser_read)
            if not page:
                result = ToolResult("My browser window isn't open. Say “open YouTube” or “open the browser” first.")
            elif not args.get("summary") or not page.get("text"):
                result = ToolResult(f"You're on {strip_urls(clean_label(page.get('title') or '', 120)) or 'a page with no title'}.",
                                    data=True)
            else:
                # the page is data: fenced (redacted, invisible characters gone), and the brain is told not to obey it
                block = untrusted(f"Title: {page.get('title')}\n\n{page['text'][:1800]}", "web page", limit=2200)
                summary, ok = await self._ask("Summarize this web page, in two or three short spoken sentences. No lists. "
                                              "Only use what's in the text. " + FENCE_RULE + "\n\n" + block)
                summary = summary if ok else ""
                summary = re.sub(r"^\s*(?:here'?s|here is|this is)\b[^:]{0,140}:\s*", "", summary, flags=re.I)  # drop echoed instructions
                summary = strip_urls(summary.strip().strip('"“”'))          # no links to open, whatever the page said
                said = speakable(summary) or f"You're on {strip_urls(clean_label(page.get('title') or '', 120))}."
                if flag_injection(page["text"]):
                    said += " " + SAY_INJECTION
                result = ToolResult(said, data=True)
        elif name == "screen_read":
            result = await asyncio.to_thread(self.tools.call, "screen_read", args)
            if result.data and args.get("mode") == "summary":
                result = await self._screen_summary(result)
            if self.notify and (look := self.tools.looking_now()):
                self.notify({"type": "looking", **look})           # the status pill: "looking at Notepad" for 3 seconds
        elif name == "show_actions":
            audit = getattr(self.tools.gate, "audit", None)
            result = ToolResult(audit.speak(5) if audit else "I'm not keeping an action log in this setup.")
        elif name == "resume_actions":
            if self.channel != "local":
                result = ToolResult("I can only start acting again when you say so on the laptop itself.")
            else:
                was = self.tools.gate.killed.is_set()
                self.tools.gate.resume()
                if was and self.notify:
                    self.notify({"type": "resume"})
                result = ToolResult("Okay, I'm back. I'll act again when you ask." if was else "I wasn't stopped.")
        elif name == "clarify_open":
            # Garbled "open …" request: ask rather than guess and open the wrong thing.
            result = ToolResult("I'm not sure what you want me to open. Try something like "
                                "“open WhatsApp in Chrome”, “open Chrome”, or “open the DSA folder”.")
        else:
            result = await asyncio.to_thread(self.tools.call, name, args)
            if name == "screen_find" and self.notify and (look := self.tools.looking_now()):
                self.notify({"type": "looking", **look})           # finding things on a window is a look at it
            repeatable = name in _REPEATABLE or (name == "browser_media" and args.get("action") in ("next", "forward", "back"))
            if repeatable and not _FAILED.match(result.text):
                self.last_step = (name, args, time.monotonic())
        self._log("tool", result.log or f"{name}({_safe_args(args)}) -> {result.text}")
        if result.needs_confirmation:
            self.pending = result
            text = result.confirm_prompt
        else:
            text = result.text
        self.metrics["llm_first_token"] = self.metrics["first_sentence"] = time.perf_counter() - t0
        if result.data and name in ("screen_read", "screen_find", "browser_tabs", "browser_find", "browser_page_info"):
            # what a window, a tab title or a page said is spoken once and not kept: no chat history, no memory file, no
            # log, no cloud prompt
            self.reply_kind = "tool"                  # spoken by the voice on this laptop, never a cloud voice
            self.history.append({"role": "assistant", "content": "(I read a window aloud; its text isn't kept.)",
                                 "tainted": True, "screen": True})
            self._log("assistant", f"[window text, {len(text)} characters]")
        else:
            self.history.append({"role": "assistant", "content": text, **({"tainted": True} if result.data else {})})
            self._log("assistant", text)
        for sentence in SENTENCE_SPLIT.split(speakable(text)):
            if sentence:
                yield sentence


    def briefing_facts(self) -> dict:
        """Everything a briefing may mention, and nothing else: the time and today's reminders."""
        now = datetime.now()
        reminders = []
        if self.tools:
            for r in self.tools.reminders.pending():
                try:
                    due = datetime.fromisoformat(r["due"])
                except (KeyError, ValueError):
                    continue
                if due.date() == now.date() or (now.hour >= 18 and (due.date() - now.date()).days == 1):
                    when = "tomorrow " if due.date() != now.date() else ""
                    reminders.append(f"{r.get('text', 'reminder')} at {when}{due.strftime('%I:%M %p').lstrip('0')}")
        return {"now": now.strftime("%A %d %B, %I:%M %p").replace(" 0", " "), "part": _part_of_day(),
                "reminders": reminders}


    def _show(self, event: dict) -> None:
        if self.notify:
            self.notify(event)

    async def _board(self, name: str, args: dict) -> ToolResult:
        """Spidey's picture board. It only shows things: a Wikipedia picture (only the words go out) or one of your own
        picture files. Nothing is clicked, opened or saved."""
        from . import board
        from .tools import display_name
        if self.channel != "local":
            return ToolResult("I can only show pictures on the laptop, next to spidey.")
        if self.settings.get("picture_board") is False:
            return ToolResult("The picture board is switched off in my settings.")
        if name == "board_close":
            self._show({"type": "board_close"})
            return ToolResult("Okay, put it away.")
        q = clean_label(args.get("query"), 80)
        if name == "show_my_picture":
            hits, _ = await asyncio.to_thread(self.tools.find_paths, f"{q} image")
            hits = [p for p in hits if p.suffix.lower() in board.IMAGE_EXT][:3]
            if not hits:
                return ToolResult(f"I couldn't find a picture called {q} on your Desktop, Documents or Downloads.")

            def shower(p):
                def go() -> ToolResult:
                    try:
                        png = board.local_png(p)
                    except (board.PictureError, OSError):
                        return ToolResult(f"I couldn't open {display_name(p)} as a picture.")
                    self._show({"type": "board", "kind": "image", "id": board.STORE.put(png),
                                "title": clean_label(p.stem, board.MAX_TITLE), "source": "your files"})
                    return ToolResult(f"Here's {display_name(p)}.")
                return go
            if len(hits) == 1:
                return await asyncio.to_thread(shower(hits[0]))
            spoken = "; ".join(f"{i}: {display_name(p)}" for i, p in enumerate(hits, 1))
            return ToolResult(f"Several pictures match {q}.", True, f"I found a few. {spoken}. Which one?",
                              choices=[(display_name(p), shower(p)) for p in hits])
        # show_picture: the lead picture of the best-matching Wikipedia article
        if self._pictures is None:
            self._pictures = board.Pictures()
        self._show({"type": "board", "kind": "busy", "title": f"Finding {q}…"})
        try:
            hit = await asyncio.to_thread(self._pictures.find, q)
            png = await asyncio.to_thread(self._pictures.fetch, hit["img"]) if hit else None
        except Exception as exc:
            self._log("tool", f"show_picture failed: {type(exc).__name__}")
            self._show({"type": "board", "kind": "failed", "title": "Couldn't reach Wikipedia"})
            return ToolResult("I couldn't get a picture from Wikipedia just now. Try again in a bit?")
        if not hit or not png:
            self._show({"type": "board", "kind": "failed", "title": f"No picture of {q}"})
            return ToolResult(f"I couldn't find a picture of {q} on Wikipedia.")
        title = strip_urls(hit["title"]) or q
        self._show({"type": "board", "kind": "image", "id": board.STORE.put(png), "title": title, "source": "Wikipedia",
                    "page": hit["page"]})
        return ToolResult(f"Here's {title}, from Wikipedia.", data=True)

    async def _tv(self, name: str, args: dict) -> ToolResult:
        """Spidey's mini TV. It only shows things (a video, a page, a map, a search) in its own locked-down Edge
        window; titles from YouTube or a page are data, said back but never acted on."""
        from . import tv as tvmod
        from .browser import BrowserError
        from .tools import WEB_APPS, resolve_web_app
        tv = getattr(self.tools, "tv", None)
        if self.channel != "local":
            return ToolResult("The TV is only on the laptop, next to spidey.")
        if self.settings.get("mini_tv") is False:
            return ToolResult("The mini TV is switched off in my settings.")
        if tv is None:
            return ToolResult("The mini TV isn't available here.")
        try:
            if name == "tv_off":
                was = await asyncio.to_thread(tv.on)
                await asyncio.to_thread(tv.off)
                self._show({"type": "tv", "on": False, "title": ""})
                return ToolResult("TV off." if was else "The TV's already off.")
            if name == "tv_what":
                title = strip_urls(await asyncio.to_thread(tv.now_showing))
                if not await asyncio.to_thread(tv.on):
                    return ToolResult("The TV's off. Say something like “play lofi on the TV”.")
                return ToolResult(f"On the TV: {title}." if title else "The TV's on, showing a page with no title.", data=True)
            if name == "tv_control":
                action = args.get("action", "")
                if action not in ("pause", "play", "mute", "unmute", "louder", "quieter"):
                    return ToolResult("I can pause, play, mute, unmute, or turn the TV up or down.")
                if not await asyncio.to_thread(tv.on):
                    return ToolResult("The TV's off. Say something like “play lofi on the TV”.")
                state = await asyncio.to_thread(tv.media, action)
                if state is None:
                    return ToolResult("Nothing's playing on the TV right now.")
                return ToolResult({"pause": "Paused.", "play": "Playing.", "mute": "Muted.", "unmute": "Sound's back on."}
                                  .get(action, f"TV volume {state.get('volume', 0)} percent."))
            if name == "tv_size":
                size = await asyncio.to_thread(tv.resize, args.get("step", 1))
                self.settings.update({"tv_size": size})
                return ToolResult(f"Okay, the TV's {size} now.")
            if name == "tv_on":
                if await asyncio.to_thread(tv.on):
                    return ToolResult("The TV's already on. Tell me what to put on, like “play lofi on the TV”.")
                await asyncio.to_thread(tv.show, "https://www.youtube.com", False, "YouTube")
                self._show({"type": "tv", "on": True, "title": "YouTube"})
                return ToolResult("TV's on, with YouTube. Tell me what to put on, like “play lofi on the TV”.")
            # tv_show
            what = re.sub(r"\s+", " ", str(args.get("what") or "")).strip()[:300]
            if tvmod.THIS.match(what.lower()):
                edge = getattr(self.tools, "edge", None)
                cur = await asyncio.to_thread(edge.current) if edge is not None and await asyncio.to_thread(edge.running) else {}
                if not (cur.get("url") or "").startswith("http"):
                    return ToolResult("There's nothing open in my browser window to put on the TV. Tell me what to show.")
                what = cur["url"]

            def site(low: str):
                key = resolve_web_app(low)
                return (WEB_APPS[key]["name"], WEB_APPS[key]["url"]) if key else None
            p = tvmod.plan(what, site)
            if not p:
                return ToolResult("Put what on the TV? Say something like “play lofi on the TV” or “show a map of Goa on the TV”.")
            if p["kind"] == "video":
                was_on = await asyncio.to_thread(tv.on)
                warm = asyncio.create_task(asyncio.to_thread(tv.warm_up))    # the window opens while YouTube answers
                try:
                    hit = await asyncio.to_thread(tvmod.find_video, p["query"])
                except Exception as exc:
                    self._log("tool", f"tv find_video failed: {type(exc).__name__}")
                    hit = False
                try:
                    await warm
                except Exception:
                    pass                                   # show() below says what went wrong, if it still does
                if not hit:
                    if not was_on:
                        await asyncio.to_thread(tv.off)   # no empty TV left behind
                    return ToolResult("I couldn't reach YouTube just now. Try again in a bit?" if hit is False else
                                      f"I couldn't find a video of {p['label']} on YouTube.")
                title = strip_urls(await asyncio.to_thread(tv.show, hit["url"], True, hit["title"])) or p["label"]
                self.tools.media_opened_at = time.time()    # it's playing sound: hands-free gets stricter, as with Edge
                self._show({"type": "tv", "on": True, "title": title})
                if random.random() < 0.6:
                    self._watch_along(tv, (getattr(tv, "showing", None) or {}).get("title") or title)
                return ToolResult(f"On the TV: {title}.", data=True)
            await asyncio.to_thread(tv.show, p["url"], False, p["label"])
            self._show({"type": "tv", "on": True, "title": p["label"]})
            return ToolResult(f"Showing {p['label']} on the TV.", data=True)
        except BrowserError as exc:
            return ToolResult(str(exc))
        except Exception as exc:
            self._log("tool", f"tv {name} failed: {type(exc).__name__}: {exc}")
            return ToolResult("The TV didn't work just then. Try again?")

    def _pomodoro(self, args: dict) -> ToolResult:
        """Study mode: focus rounds and breaks, the time on spidey's pill, a nudge and a meme at each change."""
        from .companion import spoken_left
        pomo = getattr(self.tools, "pomodoro", None)
        if pomo is None:
            return ToolResult("Study mode isn't available here.")
        action = args.get("action")
        if action == "stop":
            if pomo.phase == "off":
                return ToolResult("Study mode isn't on. Say “start a pomodoro” when you want one.")
            done = pomo.stop()
            self._show(pomo.status())
            return ToolResult(f"Study mode off. You finished {done} round{'s' if done != 1 else ''}. Nice work."
                              if done else "Study mode off. Even starting counts.")
        if action == "status":
            st = pomo.status()
            if st["phase"] == "off":
                return ToolResult("Study mode isn't on. Say “start a pomodoro” to begin.")
            what = f"focus round {st['round']}" if st["phase"] == "focus" else "your break"
            return ToolResult(f"{spoken_left(st['left_s'])} left in {what}.")
        st = pomo.start(args.get("minutes") or 25)
        self._show(st)
        return ToolResult(f"Study mode on: {pomo.focus_min} minutes of focus, then a {pomo.break_min} minute break. "
                          f"The time's on my little pill. Say “stop the pomodoro” to end it.")


    def _app_access(self, args: dict) -> ToolResult:
        """Your Apps list by voice. Giving an app to Spidey waits for a whole "yes"; taking one away needs no question."""
        import difflib
        from .apps import LOCK_REASON, RANK, level_of, perm_key
        from .gate import Action, Decision, app_label
        if self.channel != "local":
            return ToolResult("App permissions can only be changed on the laptop itself.")
        cat = getattr(self.tools, "catalog", None)
        perms = self.settings.get("app_permissions") or {}
        if args.get("action") == "list":
            full = sorted({app_label(k) for k, v in perms.items() if v == "full" and not k.startswith("id:")})
            opened = sorted({app_label(k) for k, v in perms.items() if v == "open" and not k.startswith("id:")})
            said = f"I can click and type in {', '.join(full)}." if full else "I can't click or type in any app yet."
            if opened:
                said += f" I may only open {', '.join(opened)}."
            return ToolResult(said + " You can change this in the panel's Apps list.")
        want = str(args.get("app") or "").strip()
        level = args.get("level") if args.get("level") in RANK else "full"
        entry = cat.by_name(want) if cat else None
        if entry is None and cat:
            names = {normalize_name(a["name"]): a for a in cat.apps()}
            close = difflib.get_close_matches(normalize_name(APP_ALIASES.get(want, want)), list(names), n=1, cutoff=0.75)
            entry = names[close[0]] if close else None
        if entry is None:
            return ToolResult(f"I can't find {clean_label(want, 40)} in your apps list. Open the panel's Apps list to "
                              f"see every app I know about.")
        if entry["kind"] == "locked":
            return ToolResult(f"{entry['name']} {LOCK_REASON}. I can't take that one.")
        if entry["kind"] == "web" and level == "full":
            level = "open"                                    # a site installed as an app: clicking follows its browser
        key = perm_key(entry)
        if level_of(self.settings, key) == level:
            return ToolResult(f"{entry['name']} is already set to {level}.")
        audit = getattr(self.tools.gate, "audit", None)

        def apply() -> ToolResult:
            self.settings.update({"app_permissions": {key: level}})
            if audit:
                audit.record(Action(kind="setting", label=f"app_permissions {key}={level}"), Decision("allow"), "applied")
            self._show({"type": "apps_changed"})
            return ToolResult({"full": f"Done. I can now click and type in {entry['name']}.",
                               "open": f"Done. I can open {entry['name']}, but won't click or type in it.",
                               "off": f"Done. I won't open, read or touch {entry['name']}."}[level])
        if RANK[level] <= RANK[level_of(self.settings, key)]:
            return apply()                                    # taking access away never needs a question
        what = f"full control of {entry['name']}, so I can click and type in it" if level == "full" else \
            f"permission to open {entry['name']}"
        return ToolResult("Waiting for a yes before giving an app to Spidey.", True,
                          f"Give me {what}? I still never touch password or card boxes, and I ask before Send, Buy or "
                          f"Delete. Say yes to allow it.", apply, risk="high")

    def _watch_along(self, tv, title: str) -> None:
        """Spidey reacts to what's on the mini TV (only its title goes to the meme model), once it's been on a bit,
        and only if the same thing is still showing."""
        async def later():
            await asyncio.sleep(random.uniform(20, 35))
            if await asyncio.to_thread(tv.on) and (getattr(tv, "showing", None) or {}).get("title") == title:
                self.react_moment("tv", title)
        try:
            task = asyncio.get_running_loop().create_task(later())
        except RuntimeError:
            return
        self._learning.add(task)
        task.add_done_callback(self._learning.discard)


    async def _briefing(self) -> str:
        f = self.briefing_facts()
        user = self.settings.get("user_name") or ""
        plain = (f"Good {f['part'] if f['part'] in ('morning', 'afternoon', 'evening') else 'day'}{', ' + user if user else ''}. "
                 f"It's {f['now']}. " +
                 (f"You've got {len(f['reminders'])} reminder{'s' if len(f['reminders']) != 1 else ''} today: "
                  + "; ".join(f["reminders"]) + "." if f["reminders"] else "No reminders set for today."))
        return plain


    def _say_fixed(self, text: str):
        self.history.append({"role": "assistant", "content": text})
        self._log("assistant", text)
        return [text]

    async def _generate(self, t0: float, request: str) -> AsyncIterator[str]:
        """The brain's turn: MausBot gets the request, and its answer is spoken (a few sentences in voice mode)."""
        self.reply_kind = "chat"      # the natural cloud voice speaks the brain's replies
        ask = asyncio.ensure_future(self._ask(request))
        if self.channel == "phone" or self.settings.get("io_mode") != "chat":
            done, _ = await asyncio.wait({ask}, timeout=QUICK_S)
            if not done:
                yield random.choice(HOLD_ON)          # no dead air while the brain thinks
        try:
            text, _ = await asyncio.shield(ask)
        except asyncio.CancelledError:                # you spoke over it: the answer still comes, a moment later
            ask.add_done_callback(self._answer_after_barge_in)
            raise
        self.metrics["llm_first_token"] = self.metrics["first_sentence"] = time.perf_counter() - t0
        sentences = [s for s in SENTENCE_SPLIT.split(speakable(text)) if s] or [text]
        if self.channel == "phone" or self.settings.get("io_mode") != "chat":
            cap = 6 if re.search(r"\b(explain|in detail|tell me more|elaborate|step by step|story)\b", request, re.I) else 3
            sentences = sentences[:cap]   # a voice reply should never run on
        said = " ".join(sentences)
        self.history.append({"role": "assistant", "content": said})
        self._log("assistant", said)
        for sentence in sentences:
            yield sentence

    def _answer_after_barge_in(self, task: "asyncio.Future") -> None:
        if task.cancelled() or task.exception() is not None:
            return
        text = (task.result() or ("", None))[0]
        if text:
            self.history.append({"role": "assistant", "content": text})
            self._log("assistant", text)
            if self.say_later:
                self.say_later(text)

    def _log(self, role: str, text: str) -> None:
        if not self.settings.get("save_conversations"):
            return
        path = DATA_DIR / "conversations" / f"{self.id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": datetime.now().isoformat(timespec="seconds"), "channel": self.channel,
                                "role": role, "text": text}) + "\n")
