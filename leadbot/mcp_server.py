"""MCP server exposing the Copper Ridge calendar.

Run it directly (`python -m leadbot.mcp_server`) or add it to any MCP client,
such as Claude Desktop, so the business owner can check and book appointments
by just asking.
"""

from __future__ import annotations

import os
from pathlib import Path

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

from . import tools
from .calendar_store import Calendar
from .facts import load_facts

ROOT = Path(__file__).resolve().parent.parent
calendar = Calendar(os.environ.get("LEADBOT_CALENDAR", ROOT / "data" / "calendar.json"))
facts = load_facts(os.environ.get("LEADBOT_FACTS", ROOT / "data" / "fact_sheet.yaml"))

mcp = MCPServer("copper-ridge-calendar")


@mcp.tool()
def get_open_slots(days_ahead: int = 7) -> dict:
    """List open 2-hour arrival windows for the next `days_ahead` days."""
    return tools.get_open_slots(calendar, days_ahead)


@mcp.tool()
def book_appointment(slot_start: str, name: str, contact: str, street_address: str, town: str, issue: str) -> dict:
    """Book a service visit. `slot_start` must come from get_open_slots. The booking is
    validated and read back from storage before it is confirmed."""
    return tools.book_appointment(
        calendar, facts,
        slot_start=slot_start, name=name, contact=contact,
        street_address=street_address, town=town, issue=issue,
    )


@mcp.tool()
def list_bookings() -> dict:
    """List all confirmed upcoming bookings (for the business owner)."""
    return tools.list_bookings(calendar)


if __name__ == "__main__":
    mcp.run()
