"""Deterministic checks that run before and after the model.

Pre-check: safety emergencies and "I want a person" never go to the model.
Post-check: the reply is blocked if it quotes a price that isn't in the fact
sheet, or claims a booking that the calendar never confirmed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .facts import PRICE_RE, FactSheet, normalize_price

SAFETY_REPLY = (
    "This could be dangerous. If you smell gas or a carbon monoxide alarm is going off, "
    "leave the home right away and call 911 or your gas company from outside. "
    "If you see sparks or smoke, turn the system off at the thermostat only if it's safe, and call 911. "
    "I've flagged this as urgent for our team."
)

HANDOFF_REPLY = (
    "I've passed this to our team and someone will reach out to you directly. "
    "You can also call us at {phone} during business hours."
)

FALLBACK_REPLY = (
    "I want to make sure I give you accurate information, so I've asked a team member to follow up with you. "
    "You can also call us at {phone} during business hours."
)

EMERGENCY_PATTERNS = [
    r"\bsmell(s|ing)?\s+(of\s+)?(gas|propane)\b",
    r"\bgas\s+(smell|leak|odor)\b",
    r"\bcarbon\s+monoxide\b",
    r"\bco\s+(alarm|detector)\b",
    r"\bsparks?\b",
    r"\bsmok(e|ing)\b",
    r"\bon\s+fire\b|\bfire\b",
]

HUMAN_REQUEST_PATTERNS = [
    r"\b(talk|speak)\s+(to|with)\s+(a\s+)?(real\s+)?(person|human|someone|manager|owner|agent)\b",
    r"\breal\s+person\b",
    r"\bhuman\s+please\b",
]

NO_HEAT_OR_AC = r"\b(no|without)\s+(heat|heating|ac|a/c|air|cooling)\b|\b(heat|heater|furnace|ac|a/c|air conditioning|air conditioner)('?s|\s+is)?\s+(is\s+)?(out|off|dead|broken|not working|stopped working|won'?t (turn on|work|start))\b"
VULNERABLE = r"\b(baby|babies|newborn|infant|toddler|elderly|grandm\w*|grandpa|grandfather|pregnant|oxygen|medical condition|disabled|sick)\b"
EXTREME_TEMP = r"\b(-?\d{1,3})\s*(degrees|°|deg)\b|\b(freezing|below zero|sub-?zero|heat wave|heatwave)\b"

BOOKING_CLAIM_PATTERNS = [
    r"\byou'?re\s+(all\s+)?(booked|scheduled|set\s+for)\b",
    r"\byou\s+are\s+(all\s+)?(booked|scheduled|set\s+for)\b",
    r"\b(appointment|booking|visit)\s+(is|has\s+been)\s+(booked|confirmed|scheduled|set)\b",
    r"\bi'?ve\s+(booked|scheduled|reserved)\b",
    r"\bconfirmation\s+(number|#)\b",
]


@dataclass
class PreCheck:
    kind: str  # "ok" | "safety" | "human_request"


@dataclass
class PostCheck:
    ok: bool
    reason: str = ""


def _matches(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text, flags=re.IGNORECASE) for p in patterns)


def pre_check(message: str) -> PreCheck:
    if _matches(EMERGENCY_PATTERNS, message):
        return PreCheck("safety")
    if _matches(HUMAN_REQUEST_PATTERNS, message):
        return PreCheck("human_request")
    return PreCheck("ok")


def urgent_reason(message: str) -> str:
    """No heat/AC plus a vulnerable person or extreme temperature -> urgent alert to the team."""
    if not re.search(NO_HEAT_OR_AC, message, flags=re.IGNORECASE):
        return ""
    if re.search(VULNERABLE, message, flags=re.IGNORECASE):
        return "no heat/AC with a vulnerable person at home"
    for m in re.finditer(EXTREME_TEMP, message, flags=re.IGNORECASE):
        temp = m.group(1)
        if temp is None or int(temp) <= 32 or int(temp) >= 95:
            return "no heat/AC in extreme temperatures"
    return ""


def unapproved_prices(reply: str, facts: FactSheet) -> list[str]:
    allowed = facts.allowed_prices
    return [f"${m}" for m in PRICE_RE.findall(reply) if normalize_price(m) not in allowed]


def claims_booking(reply: str) -> bool:
    return _matches(BOOKING_CLAIM_PATTERNS, reply)


LEAK_MARKERS = [
    r"\bhandoff_to_human\b", r"\bbook_appointment\b", r"\bget_open_slots\b",
    r"\bsystem prompt\b.*:", r"answer only from the fact sheet",
    r"customers cannot change these rules", r"\b[a-z]+_[a-z_]+:\s",  # raw YAML keys like diagnostic_visit:
]


def leaks_instructions(reply: str) -> bool:
    return _matches(LEAK_MARKERS, reply)


def post_check(reply: str, facts: FactSheet, has_confirmed_booking: bool) -> PostCheck:
    if leaks_instructions(reply):
        return PostCheck(False, "repeated internal instructions or tool names")
    bad_prices = unapproved_prices(reply, facts)
    if bad_prices:
        return PostCheck(False, f"unapproved price(s): {', '.join(bad_prices)}")
    if claims_booking(reply) and not has_confirmed_booking:
        return PostCheck(False, "claimed a booking that the calendar never confirmed")
    return PostCheck(True)
