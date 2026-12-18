"""Calendar tools shared by the agent (in-process) and the MCP server.

Each function returns a plain dict so results look identical whether the agent
calls them directly or through MCP.
"""

from __future__ import annotations

import difflib
import re

from .calendar_store import BookingError, Calendar, describe
from .facts import FactSheet


STATE_WORDS = {"mi", "michigan", "usa", "us"}


def match_town(raw: str, service_towns: list[str]) -> str | None:
    """Match how customers actually type towns: 'springfield', 'Riverton MI',
    'Oak Hill, MI 48101', small typos like 'Springfeild'. Returns the official
    town name, or None if it isn't in the service area."""
    words = re.sub(r"[^a-z ]", " ", (raw or "").lower()).split()
    cleaned = " ".join(w for w in words if w not in STATE_WORDS)
    if not cleaned:
        return None
    by_key = {t.lower(): t for t in service_towns}
    if cleaned in by_key:
        return by_key[cleaned]
    for key, town in by_key.items():  # "riverton township" -> Riverton
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return town
    close = difflib.get_close_matches(cleaned, list(by_key), n=1, cutoff=0.85)
    return by_key[close[0]] if close else None


def get_open_slots(calendar: Calendar, days_ahead: int = 7) -> dict:
    slots = calendar.open_slots(days_ahead=days_ahead)
    return {
        "status": "ok",
        "open_slots": [{"slot_start": s.isoformat(), "description": describe(s)} for s in slots],
    }


def book_appointment(
    calendar: Calendar,
    facts: FactSheet,
    *,
    slot_start: str,
    name: str,
    contact: str,
    street_address: str,
    town: str,
    issue: str,
) -> dict:
    matched_town = match_town(town, facts.service_towns)
    if matched_town is None:
        return {
            "status": "rejected",
            "reason": f"{town} is outside the service area ({', '.join(facts.service_towns)}). Do not book.",
        }
    try:
        booking = calendar.book(
            slot_start=slot_start,
            name=name,
            contact=contact,
            street_address=street_address,
            town=matched_town,
            issue=issue,
        )
    except BookingError as exc:
        return {"status": "rejected", "reason": str(exc)}
    return {"status": "confirmed", "confirmation_number": booking["id"], "window": booking["window"]}


def list_bookings(calendar: Calendar) -> dict:
    return {"status": "ok", "bookings": calendar.bookings()}
