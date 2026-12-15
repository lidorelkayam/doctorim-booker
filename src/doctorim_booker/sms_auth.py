"""Checkpoint-safe SMS challenge metadata and the interrupt-only child graph."""

import re
from math import isfinite
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, Field


SmsOutcome = Literal["verified", "expired", "cancelled"]


class LoginChallenge(BaseModel):
    browser_session_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    challenge_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    expires_at: float

    def is_live(self, now: float) -> bool:
        return isfinite(self.expires_at) and now < self.expires_at


class SmsAuthState(TypedDict):
    browser_session_id: str
    expires_at: float
    outcome: NotRequired[SmsOutcome]


def sms_code(text: str) -> str | None:
    candidate = text.strip()
    return candidate if re.fullmatch(r"[0-9]+", candidate) else None


def _await_login(state: SmsAuthState) -> dict:
    reply = interrupt({
        "browser_session_id": state["browser_session_id"],
        "expires_at": state["expires_at"],
    })
    if reply == {"login_verified": True}:
        return {"outcome": "verified"}
    if reply == {"outcome": "cancelled"}:
        return {"outcome": "cancelled"}
    return {"outcome": "expired"}


def make_sms_graph():
    graph = StateGraph(SmsAuthState)
    graph.add_node("await_login", _await_login)
    graph.add_edge(START, "await_login")
    graph.add_edge("await_login", END)
    return graph.compile()
