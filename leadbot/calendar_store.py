"""A small JSON-backed appointment calendar.

The AI never writes to the calendar directly. Every booking goes through
`Calendar.book`, which validates the slot in code and then reads the file back
to verify the booking really exists before reporting success.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")
WINDOW = timedelta(hours=2)
MIN_LEAD_TIME = timedelta(hours=2)
MAX_DAYS_AHEAD = 30

# Monday=0 ... Sunday=6 -> start hours of the 2-hour arrival windows
SCHEDULE: dict[int, list[int]] = {
    0: [8, 10, 12, 14, 16],
    1: [8, 10, 12, 14, 16],
    2: [8, 10, 12, 14, 16],
    3: [8, 10, 12, 14, 16],
    4: [8, 10, 12, 14, 16],
    5: [9, 11],
    6: [],
}


class BookingError(Exception):
    """Raised when a booking is not allowed. The message is safe to show the model."""


def now_local() -> datetime:
    override = os.environ.get("LEADBOT_NOW")
    if override:
        return parse_time(override)
    return datetime.now(TZ)


def parse_time(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise BookingError(
            f"'{value}' is not a valid time. Use a slot_start exactly as returned by get_open_slots."
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def describe(slot: datetime) -> str:
    end = slot + WINDOW
    return f"{slot:%A, %B} {slot.day}, {_hour(slot)} to {_hour(end)}"


def _hour(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


class Calendar:
    def __init__(self, path: Path | str, now_fn: Callable[[], datetime] = now_local):
        self.path = Path(path)
        self.now_fn = now_fn

    # ---- storage -------------------------------------------------------
    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, bookings: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(bookings, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def bookings(self) -> list[dict]:
        return [b for b in self._load() if b["status"] == "confirmed"]

    # ---- availability --------------------------------------------------
    def _slots_for_day(self, day: date) -> list[datetime]:
        return [datetime(day.year, day.month, day.day, h, tzinfo=TZ) for h in SCHEDULE[day.weekday()]]

    def open_slots(self, days_ahead: int = 7, limit: int = 12) -> list[datetime]:
        days_ahead = max(1, min(int(days_ahead), MAX_DAYS_AHEAD))
        now = self.now_fn()
        taken = {b["slot_start"] for b in self.bookings()}
        found: list[datetime] = []
        for offset in range(days_ahead + 1):
            for slot in self._slots_for_day(now.date() + timedelta(days=offset)):
                if slot - now >= MIN_LEAD_TIME and slot.isoformat() not in taken:
                    found.append(slot)
                    if len(found) >= limit:
                        return found
        return found

    def validate_slot(self, slot_start: str) -> datetime:
        slot = parse_time(slot_start)
        now = self.now_fn()
        if slot.minute or slot.second or slot.hour not in SCHEDULE[slot.weekday()]:
            raise BookingError(f"{slot:%A %I:%M %p} is not a bookable window. Use get_open_slots.")
        if slot - now < MIN_LEAD_TIME:
            raise BookingError("That time is in the past or less than 2 hours away. Use get_open_slots.")
        if slot - now > timedelta(days=MAX_DAYS_AHEAD):
            raise BookingError(f"Bookings can only be made up to {MAX_DAYS_AHEAD} days ahead.")
        if slot.isoformat() in {b["slot_start"] for b in self.bookings()}:
            raise BookingError("That window was just taken. Use get_open_slots to offer another time.")
        return slot

    # ---- booking -------------------------------------------------------
    def book(self, *, slot_start: str, name: str, contact: str, street_address: str, town: str, issue: str) -> dict:
        fields = {"name": name, "contact": contact, "street_address": street_address, "town": town, "issue": issue}
        missing = [k for k, v in fields.items() if not str(v or "").strip()]
        if missing:
            raise BookingError(f"Missing required details: {', '.join(missing)}. Ask the customer for them.")

        contact_key = contact.strip().lower()
        if any(b["contact"].strip().lower() == contact_key for b in self.bookings()):
            raise BookingError(
                "This customer already has an upcoming appointment. Do not book again; "
                "hand off to a human if they want to change it."
            )

        slot = self.validate_slot(slot_start)
        booking = {
            "id": "CR-" + secrets.token_hex(3).upper(),
            "status": "confirmed",
            "slot_start": slot.isoformat(),
            "window": describe(slot),
            **{k: str(v).strip() for k, v in fields.items()},
            "created_at": self.now_fn().isoformat(),
        }
        all_bookings = self._load()
        all_bookings.append(booking)
        self._save(all_bookings)

        # Read back from disk: only report success if the booking really exists.
        if not any(b["id"] == booking["id"] and b["slot_start"] == booking["slot_start"] for b in self._load()):
            raise BookingError("The booking could not be verified. Hand off to a human.")
        return booking
