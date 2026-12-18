"""Website chat for the demo: `uvicorn leadbot.web:app --reload`, then open http://localhost:8000"""

from __future__ import annotations

import html
from pathlib import Path

from anthropic import AsyncAnthropic
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from .agent import Conversation, LeadAgent
from .backends import LocalBackend
from .calendar_store import Calendar
from .facts import load_facts

ROOT = Path(__file__).resolve().parent.parent
facts = load_facts()
calendar = Calendar(ROOT / "data" / "calendar.json")
agent = LeadAgent(AsyncAnthropic(), LocalBackend(calendar, facts), facts, log_dir=ROOT / "logs")
conversations: dict[str, Conversation] = {}

app = FastAPI(title=facts.business_name)


class ChatIn(BaseModel):
    conversation_id: str | None = None
    message: str


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.post("/chat")
async def chat(body: ChatIn):
    text = body.message.strip()
    if not text or len(text) > 2000:
        raise HTTPException(400, "Message must be 1-2000 characters.")
    convo = conversations.get(body.conversation_id or "")
    if convo is None:
        convo = Conversation()
        conversations[convo.id] = convo
    result = await agent.handle(convo, text)
    return {"conversation_id": convo.id, "reply": result.reply, "actions": result.actions}


@app.get("/api/bookings")
def bookings_json():
    return calendar.bookings()


@app.get("/bookings", response_class=HTMLResponse)
def bookings_page():
    """Owner view for the demo: shows bookings really landed in the calendar."""
    rows = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(b[k]))}</td>" for k in
                         ("window", "name", "contact", "street_address", "town", "issue", "id")) + "</tr>"
        for b in sorted(calendar.bookings(), key=lambda b: b["slot_start"])
    ) or '<tr><td colspan="7" class="empty">No bookings yet.</td></tr>'
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Bookings</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body {{ font-family: system-ui, sans-serif; background:#f6f4f1; color:#1f2328; margin:0; }}
 header {{ background:#1f2328; color:#fff; padding:18px 24px; }} h1 {{ margin:0; font-size:20px; }}
 main {{ padding:24px; overflow-x:auto; }}
 table {{ border-collapse:collapse; width:100%; background:#fff; border-radius:12px; overflow:hidden; box-shadow:0 1px 3px rgba(0,0,0,.08); }}
 th, td {{ text-align:left; padding:12px 14px; border-bottom:1px solid #eee; font-size:14px; }}
 th {{ background:#b4622d; color:#fff; font-weight:600; }} .empty {{ color:#6b7280; text-align:center; }}
</style></head><body>
<header><h1>{html.escape(facts.business_name)} · Upcoming appointments</h1></header>
<main><table><tr><th>Arrival window</th><th>Customer</th><th>Contact</th><th>Address</th><th>Town</th><th>Issue</th><th>Confirmation</th></tr>
{rows}</table></main></body></html>"""
