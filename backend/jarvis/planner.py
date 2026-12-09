"""Which requests go to the brain (MausBot) whole: a job with several steps, and "think harder".

A request like "research cheap flights to Goa, put the best 3 in Notepad and remind me tomorrow at 9 to book" has more
parts than Spidey's fixed command rules can do on their own, so it is handed to MausBot as it was said, instead of
being half done by the rules. "Think harder (about …)" goes to MausBot too.
"""
from __future__ import annotations

import re


# ---------- when to plan ----------
_PLAN_EXPLICIT = re.compile(
    r"^(?:(?:can you|could you|please|spidey)\s+)*(?:plan(?:\s+and\s+do)?|make a plan(?:\s+(?:and|to)\s+(?:do|handle))?"
    r"(?:\s+(?:for|to))?|do (?:all )?(?:this|these|the following)(?:\s+(?:steps|things))?(?: for me)?|"
    r"handle (?:this|all this)(?: for me)?|take care of (?:this|all this)(?: for me)?|step by step|multi[- ]?step|"
    r"(?:i need you to|i want you to) do (?:this|these|several things|a few things))\s*[:,-]?\s+(?P<g>.{6,})$", re.I)
_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|;\s*|\.\s+|\b(?:and then|then|after that|afterwards|and also|"
                    r"also|finally|and)\b)\s*", re.I)
_VERB = re.compile(r"^(?:please\s+|also\s+|then\s+)?(?:open|launch|start|search|find|look(?:\s+up|\s+for)?|research|"
                   r"compare|check|read|browse|go through|write|note|jot|save|put|add|list|make|create|draft|plan|"
                   r"remind|set|play|show|draw|tell|give|send|book|order|fill|summari[sz]e|sum up|work out|figure out|"
                   r"calculate|pick|choose|recommend|get|download|type|copy|turn|switch|pause|resume|skip|mute|"
                   r"increase|decrease|lower|raise|close|minimi[sz]e|maximi[sz]e|go to|visit|watch|listen)\b", re.I)
_HEAVY = re.compile(r"\b(?:research|compare|comparison|cheapest|best|top \d+|reviews?|notes?|notepad|write (?:it|them|"
                    r"that|down|up)|make a list|summari[sz]e|sum (?:it|them) up|recommend|figure out|work out|plan|"
                    r"put (?:it|them|that|the)\b|save (?:it|them|that)|draft)\b", re.I)


def plan_request(text: str) -> str | None:
    """'plan: …' / 'do these for me: …' / 'handle this for me: …' → the request, else None."""
    m = _PLAN_EXPLICIT.match(text.strip())
    return m.group("g").strip() if m else None


_POLITE = re.compile(r"^(?:(?:hey\s+)?spidey\W*|can you\s+|could you\s+|would you\s+|please\s+|i want you to\s+|"
                     r"i need you to\s+|go and\s+|now\s+)+", re.I)
_SEQUENCE = re.compile(r"\b(?:and then|then|after that|afterwards|finally|once (?:that'?s|you'?re) done)\b", re.I)


def action_parts(text: str) -> list[str]:
    """The parts of a request that each ask for an action ('research X', 'put the best 3 in notepad')."""
    parts = [_POLITE.sub("", p.strip(" ,.")) for p in _SPLIT.split(text.strip()) if p and p.strip(" ,.")]
    return [p for p in parts if _VERB.match(p)]


def wants_plan(text: str, steps: list | None) -> bool:
    """A request with several actions the fixed rules can't cover on their own (they understood fewer parts than it
    has), with at least one part that needs thinking (research, compare, write it down, find the best…) or spelled
    out as a sequence ("… and then …")."""
    parts = action_parts(text)
    if len(parts) < 2 or len(text.split()) < 7:
        return False
    if steps and len(steps) >= len(parts) and not any(s[0] in ("clarify_open", "chat") for s in steps):
        return False
    return bool(_HEAVY.search(text) or _SEQUENCE.search(text)) or not steps


_THINK_EXPLICIT = re.compile(
    r"^(?:(?:okay|ok|spidey|please|now)\s*,?\s+)*(?:think (?:hard(?:er)?|carefully|deeply|properly|it through|"
    r"step by step)|really think|use your big brain|deep think|think mode)\s*(?:about|on|for)?\s*(?:this|it|that)?"
    r"\s*[:,-]?\s*(?P<q>.*)$", re.I)

def think_request(text: str) -> tuple[bool, str] | None:
    """'think harder' (→ (True, '')) / 'think hard about X' (→ (True, 'X')) / None."""
    m = _THINK_EXPLICIT.match(text.strip())
    if not m:
        return None
    return True, m.group("q").strip(" ?.") if m.group("q") else ""



