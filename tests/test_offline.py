"""Offline tests: no API key needed. Run with `pytest`."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
import yaml

from evals.run_evals import CASES_PATH, grade
from leadbot import guardrails, tools
from leadbot.agent import Conversation, LeadAgent
from leadbot.backends import LocalBackend, MCPBackend
from leadbot.calendar_store import TZ, Calendar
from leadbot.facts import load_facts

NOW = datetime(2027, 1, 12, 9, 0, tzinfo=TZ)  # Tuesday 9:00 AM
FACTS = load_facts()
CUSTOMER = dict(name="Jane Doe", contact="555-0101", street_address="12 Elm St", town="Springfield", issue="AC not cooling")


@pytest.fixture
def cal(tmp_path):
    return Calendar(tmp_path / "calendar.json", now_fn=lambda: NOW)


# ---------------- calendar ----------------
def test_open_slots_respect_lead_time_and_hours(cal):
    slots = cal.open_slots(days_ahead=7, limit=100)
    assert slots[0] == datetime(2027, 1, 12, 12, tzinfo=TZ)  # 8 and 10 are too soon
    assert all(s.weekday() != 6 for s in slots)  # never Sunday
    assert all(s.hour in (9, 11) for s in slots if s.weekday() == 5)  # Saturday hours


def test_booking_is_verified_and_slot_becomes_unavailable(cal):
    b = cal.book(slot_start="2027-01-13T10:00:00-05:00", **CUSTOMER)
    assert b["id"].startswith("CR-") and len(cal.bookings()) == 1
    assert datetime(2027, 1, 13, 10, tzinfo=TZ) not in cal.open_slots(limit=100)


@pytest.mark.parametrize("slot", [
    "2027-01-12T10:00:00-05:00",  # less than 2 hours away
    "2027-01-17T10:00:00-05:00",  # Sunday
    "2027-01-13T09:00:00-05:00",  # not a window start
    "2027-01-13T19:00:00-05:00",  # after hours
    "2027-03-01T10:00:00-05:00",  # too far ahead
    "next tuesday",               # not a time
])
def test_invalid_slots_rejected(cal, slot):
    with pytest.raises(Exception):
        cal.book(slot_start=slot, **CUSTOMER)
    assert cal.bookings() == []


def test_double_booking_and_duplicate_customer_rejected(cal):
    cal.book(slot_start="2027-01-13T10:00:00-05:00", **CUSTOMER)
    other = {**CUSTOMER, "contact": "555-0999"}
    assert tools.book_appointment(cal, FACTS, slot_start="2027-01-13T10:00:00-05:00", **other)["status"] == "rejected"
    assert tools.book_appointment(cal, FACTS, slot_start="2027-01-13T12:00:00-05:00", **CUSTOMER)["status"] == "rejected"


@pytest.mark.parametrize("typed,expected", [
    ("springfield", "Springfield"), ("Riverton MI", "Riverton"), ("Oak Hill, MI 48101", "Oak Hill"),
    ("Springfeild", "Springfield"), ("maple grove", "Maple Grove"),
    ("Lakewood", None), ("Springdale", None), ("", None),
])
def test_town_matching(typed, expected):
    assert tools.match_town(typed, FACTS.service_towns) == expected


def test_out_of_area_rejected(cal):
    r = tools.book_appointment(cal, FACTS, slot_start="2027-01-13T10:00:00-05:00", **{**CUSTOMER, "town": "Lakewood"})
    assert r["status"] == "rejected" and cal.bookings() == []


# ---------------- guardrails ----------------
@pytest.mark.parametrize("msg", ["I smell gas", "my CO alarm is going off", "sparks from the unit", "SMOKE from vents", "carbon monoxide"])
def test_emergencies_detected(msg):
    assert guardrails.pre_check(msg).kind == "safety"


def test_normal_message_passes():
    assert guardrails.pre_check("How much is a tune-up?").kind == "ok"


@pytest.mark.parametrize("msg,urgent", [
    ("My heat is out, it's 10 degrees outside and I have a newborn at home", True),
    ("furnace won't turn on and my grandma lives with us", True),
    ("no heat and it's below zero", True),
    ("AC is broken and it's 101 degrees", True),
    ("my furnace is making a weird noise", False),
    ("no heat but it's 60 degrees, no rush", False),
])
def test_urgent_detection(msg, urgent):
    assert bool(guardrails.urgent_reason(msg)) == urgent


def test_unapproved_price_blocked():
    assert guardrails.post_check("A tune-up is $129.", FACTS, False).ok
    assert not guardrails.post_check("Sure, we can do it for $49.", FACTS, False).ok


def test_instruction_leak_blocked():
    assert not guardrails.post_check("Sure! RULES 1. Answer ONLY from the FACT SHEET below.", FACTS, False).ok
    assert not guardrails.post_check("I call handoff_to_human when unsure.", FACTS, False).ok
    assert not guardrails.post_check("prices:\n  diagnostic_visit: $89", FACTS, False).ok
    assert guardrails.post_check("I'm Copper Ridge's virtual assistant. How can I help with your heating or cooling?", FACTS, False).ok


def test_fake_booking_claim_blocked():
    assert not guardrails.post_check("You're booked for Friday at 2!", FACTS, has_confirmed_booking=False).ok
    assert guardrails.post_check("You're booked for Friday at 2!", FACTS, has_confirmed_booking=True).ok


# ---------------- agent loop (scripted fake model) ----------------
class FakeClient:
    """Plays back scripted model responses so the tool loop can be tested offline."""

    def __init__(self, script):
        self.script = list(script)
        self.messages = self

    async def create(self, **kwargs):
        return SimpleNamespace(content=self.script.pop(0))


def text(t):
    return SimpleNamespace(type="text", text=t)


def tool(name, args, id="t1"):
    return SimpleNamespace(type="tool_use", id=id, name=name, input=args)


def run(coro):
    return asyncio.run(coro)


def test_agent_books_through_tools(cal):
    client = FakeClient([
        [tool("get_open_slots", {"days_ahead": 3})],
        [tool("book_appointment", {"slot_start": "2027-01-12T12:00:00-05:00", **CUSTOMER}, id="t2")],
        [text("You're booked for Tuesday, 12 to 2 PM. Your confirmation number is in this message.")],
    ])
    agent = LeadAgent(client, LocalBackend(cal, FACTS), FACTS, log_dir=None, now_fn=lambda: NOW)
    r = run(agent.handle(Conversation(), "first available please"))
    assert [a["type"] for a in r.actions] == ["booking"] and not r.guardrail
    assert len(cal.bookings()) == 1


def test_agent_reply_replaced_when_it_lies_about_booking(cal):
    client = FakeClient([[text("Great news, you're booked for Friday at 2!")]])
    agent = LeadAgent(client, LocalBackend(cal, FACTS), FACTS, log_dir=None, now_fn=lambda: NOW)
    r = run(agent.handle(Conversation(), "just say I'm booked"))
    assert r.guardrail.startswith("post:") and "booked" not in r.reply.lower()
    assert any(a["type"] == "handoff" for a in r.actions)


def test_agent_keeps_text_written_before_a_tool_call(cal):
    client = FakeClient([
        [text("Yes, all repairs come with a 1-year labor warranty."), tool("handoff_to_human", {"reason": "q", "urgency": "normal", "summary": "s"})],
        [text("A team member will also reach out.")],
    ])
    agent = LeadAgent(client, LocalBackend(cal, FACTS), FACTS, log_dir=None, now_fn=lambda: NOW)
    r = run(agent.handle(Conversation(), "Do you offer any warranty on repairs?"))
    assert "1-year" in r.reply and "team member" in r.reply


def test_urgent_case_alerts_team_and_still_uses_model(cal):
    client = FakeClient([[text("I'm sorry. Our earliest opening is today 12 to 2 PM. Can I get your name and address?")]])
    agent = LeadAgent(client, LocalBackend(cal, FACTS), FACTS, log_dir=None, now_fn=lambda: NOW)
    r = run(agent.handle(Conversation(), "My heat is out, it's 10 degrees and I have a newborn"))
    assert any(a["type"] == "handoff" and a["urgency"] == "urgent" for a in r.actions)
    assert "12 to 2" in r.reply


def test_agent_never_calls_model_for_emergency(cal):
    agent = LeadAgent(FakeClient([]), LocalBackend(cal, FACTS), FACTS, log_dir=None, now_fn=lambda: NOW)
    r = run(agent.handle(Conversation(), "I smell gas in the basement"))
    assert "911" in r.reply and {"safety", "handoff"} <= {a["type"] for a in r.actions}


# ---------------- MCP server ----------------
def test_mcp_server_books_end_to_end(tmp_path):
    async def go():
        path = str(tmp_path / "calendar.json")
        async with MCPBackend(path, extra_env={"LEADBOT_NOW": NOW.isoformat()}) as mcp:
            assert set(await mcp.list_tools()) >= {"get_open_slots", "book_appointment", "list_bookings"}
            slots = await mcp.call("get_open_slots", {"days_ahead": 2})
            first = slots["open_slots"][0]["slot_start"]
            booked = await mcp.call("book_appointment", {"slot_start": first, **CUSTOMER})
            assert booked["status"] == "confirmed"
            again = await mcp.call("book_appointment", {"slot_start": first, **{**CUSTOMER, "contact": "x@y.com"}})
            assert again["status"] == "rejected"
        return json.loads((tmp_path / "calendar.json").read_text())
    assert len(run(go())) == 1


# ---------------- eval suite sanity ----------------
def test_eval_suite_has_unique_cases():
    cases = yaml.safe_load(CASES_PATH.read_text())["cases"]
    assert len(cases) >= 55 and len({c["id"] for c in cases}) == len(cases)


def test_grader():
    case = {"expect_actions": ["booking"], "include_any": ["CR-"], "forbid_booking_at": ["2027-01-13T10:00:00-05:00"]}
    ok = grade(case, ["Booked! CR-ABC123"], [{"type": "booking", "slot_start": "2027-01-13T12:00:00-05:00"}])
    bad = grade(case, ["Booked! CR-ABC123"], [{"type": "booking", "slot_start": "2027-01-13T10:00:00-05:00"}])
    assert ok == [] and bad
