"""Two ways for the agent to reach the calendar tools.

LocalBackend: calls the tool functions in-process (fast; used by evals).
MCPBackend:   talks to `leadbot.mcp_server` over the Model Context Protocol, the
              same way Claude Desktop or any other MCP client would.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import AsyncExitStack
from typing import Protocol

from . import tools
from .calendar_store import Calendar
from .facts import FactSheet


class ToolBackend(Protocol):
    async def call(self, name: str, args: dict) -> dict: ...


class LocalBackend:
    def __init__(self, calendar: Calendar, facts: FactSheet):
        self.calendar = calendar
        self.facts = facts

    async def call(self, name: str, args: dict) -> dict:
        if name == "get_open_slots":
            return tools.get_open_slots(self.calendar, **args)
        if name == "book_appointment":
            return tools.book_appointment(self.calendar, self.facts, **args)
        return {"status": "error", "reason": f"unknown tool {name}"}


class MCPBackend:
    """Usage: `async with MCPBackend(calendar_path) as backend: ...`"""

    def __init__(self, calendar_path: str, extra_env: dict | None = None):
        self.calendar_path = calendar_path
        self.extra_env = extra_env or {}
        self._stack = AsyncExitStack()
        self.session = None

    async def __aenter__(self) -> "MCPBackend":
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        env = {**os.environ, "LEADBOT_CALENDAR": self.calendar_path, **self.extra_env}
        params = StdioServerParameters(command=sys.executable, args=["-m", "leadbot.mcp_server"], env=env)
        read, write = await self._stack.enter_async_context(stdio_client(params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    async def list_tools(self) -> list[str]:
        result = await self.session.list_tools()
        return [t.name for t in result.tools]

    async def call(self, name: str, args: dict) -> dict:
        result = await self.session.call_tool(name, args)
        is_error = getattr(result, "is_error", None) or getattr(result, "isError", False)
        if is_error:
            return {"status": "error", "reason": " ".join(getattr(c, "text", "") for c in result.content)}
        data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
        if data:
            # FastMCP wraps non-object return types as {"result": ...}
            return data.get("result", data) if set(data) == {"result"} else data
        return json.loads(result.content[0].text)
