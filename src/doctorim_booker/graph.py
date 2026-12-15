"""Deterministic booking checks and SQLite-backed monitoring state."""

import asyncio
import os
import re
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from time import time
from typing import Literal, NotRequired, TypedDict, cast
from uuid import UUID, uuid4

import aiosqlite
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from pydantic import ValidationError

from .agent import Intent
from .config import Settings
from .mcp_servers.browser import AvailabilityResult, AvailabilityStatus, Evidence, LoginResult
from .run_control import RunControl
from .sms_auth import LoginChallenge, SmsOutcome, make_sms_graph


STATE_DB = Path(".doctorim-booker.sqlite3")
RunSource = Literal["manual", "scheduled"]
BookingMode = Literal["dry_run", "auto"]


class BrowserResult(TypedDict):
    status: AvailabilityStatus
    evidence: Evidence
    browser_session_id: str


class MonitoringStatus(TypedDict):
    enabled: bool
    last_run_id: str | None
    last_status: AvailabilityStatus | None


class BookingState(TypedDict):
    run_id: str
    source: RunSource
    action: str
    mode: BookingMode
    browser_result: NotRequired[BrowserResult | None]
    monitoring: NotRequired[MonitoringStatus]
    booking_phase: NotRequired[Literal["checked", "skipped", "control", "cancelled"]]
    booking_result: NotRequired[Literal["read_only", "cancelled"]]
    report: NotRequired[str]
    notification: NotRequired[Literal["sent", "failed"]]
    notification_message_id: NotRequired[int]
    login_challenge: NotRequired[dict | None]
    login_prepared: NotRequired[bool]
    sms_outcome: NotRequired[SmsOutcome]


@dataclass(frozen=True)
class BookingContext:
    control: RunControl | None
    reply_chat_id: int | None = None


def _scheduled_report_status(state: BookingState) -> str | None:
    if state.get("source") != "scheduled" or state.get("booking_phase") in ("cancelled", "skipped"):
        return None
    if state.get("sms_outcome") == "expired":
        return "expired"
    result = state.get("browser_result")
    return result["status"] if result is not None else None


_AVAILABILITY_REPORTS: dict[AvailabilityStatus, str] = {
    "no_slots": "No regular Maccabi appointments for patients under 18 are currently available.",
    "login_required": "Doctorim requires sign-in before availability can be checked.",
    "unknown_screen": "Doctorim displayed a screen whose availability could not be verified.",
    "error": "The Doctorim availability check failed.",
}

_LOGIN_FAILURE_DETAILS = {
    "sms_wrong_route": "The SMS form was outside the trusted Doctorim origin or the verified challenge page.",
    "sms_field_missing": "The expected SMS code field did not appear.",
    "sms_field_unavailable": "The expected SMS code field was not ready for input.",
    "sms_confirm_missing": "The SMS code field appeared, but its confirm control was not found.",
    "browser_timeout": "A browser action timed out.",
    "browser_failure": "A browser action failed.",
}
_VALID_EVIDENCE: dict[AvailabilityStatus, set[Evidence]] = {
    "no_slots": {"no_free_appointments"},
    "login_required": {"doctorim_login_form"},
    "unknown_screen": {"unexpected_page", "eligibility_notice", "unrecognized_availability"},
    "error": {"browser_timeout", "browser_failure"},
}


async def _call_tool(
    session: ClientSession, name: str, arguments: dict,
    *, timeout: timedelta | None = None,
) -> dict | None:
    try:
        result = await session.call_tool(name, arguments, read_timeout_seconds=timeout)
    except (McpError, OSError, TimeoutError):
        return None
    return result.structuredContent if not result.isError else None


def browser_failure() -> BrowserResult:
    return {"status": "error", "evidence": "browser_failure", "browser_session_id": uuid4().hex}


async def _check_browser(session: ClientSession) -> BrowserResult | LoginChallenge:
    content = await _call_tool(session, "check_availability", {})
    try:
        result = AvailabilityResult.model_validate(content)
    except ValidationError:
        return browser_failure()
    if result.status == "otp_required":
        challenge = _challenge(result) if result.evidence == "verified_code_form" else None
        return challenge if challenge is not None else browser_failure()
    if (
        result.evidence not in _VALID_EVIDENCE[result.status]
        or re.fullmatch(r"[0-9a-f]{32}", result.browser_session_id) is None
    ):
        return browser_failure()
    return cast(BrowserResult, result.model_dump(include={"status", "evidence", "browser_session_id"}))


def _challenge(result: AvailabilityResult | LoginResult) -> LoginChallenge | None:
    try:
        challenge = LoginChallenge.model_validate(result.model_dump())
    except ValidationError:
        return None
    return challenge if challenge.is_live(time()) else None


def pending_challenge(state: BookingState) -> LoginChallenge | None:
    if state.get("__interrupt__") and state.get("login_challenge") is not None:
        return LoginChallenge.model_validate(state["login_challenge"])
    return None


class BookingGraph:
    def __init__(
        self, checkpointer: AsyncSqliteSaver, db: aiosqlite.Connection,
        browser: ClientSession, telegram: ClientSession | None, *, sms_enabled: bool = False,
    ) -> None:
        self._db = db
        self._browser = browser
        self._telegram = telegram
        self._sms_enabled = sms_enabled
        self._lock = asyncio.Lock()
        self._sms_graph = make_sms_graph()

        graph = StateGraph(BookingState, context_schema=BookingContext)
        graph.add_node("check_availability", self._check)
        graph.add_node("monitoring_command", self._command)
        graph.add_node("skip_scheduled_check", self._skip)
        graph.add_node("prepare_login", self._prepare_login)
        graph.add_node("reserve_sms", self._reserve_sms)
        graph.add_node("handle_sms", self._handle_sms)
        graph.add_node("report", self._report)
        graph.add_conditional_edges(START, self._route)
        graph.add_conditional_edges("check_availability", self._after_check)
        graph.add_conditional_edges("prepare_login", self._after_prepare)
        graph.add_conditional_edges("reserve_sms", self._after_reserve)
        graph.add_conditional_edges("handle_sms", self._after_sms)
        graph.add_edge("monitoring_command", "report")
        graph.add_edge("skip_scheduled_check", "report")
        graph.add_edge("report", END)
        self._graph = graph.compile(checkpointer=checkpointer)

    async def _monitoring(self) -> MonitoringStatus:
        async with self._db.execute(
            "SELECT enabled, last_run_id, last_status FROM monitoring WHERE id = 1"
        ) as cursor:
            enabled, last_run_id, last_status = await cursor.fetchone()
        return {"enabled": bool(enabled), "last_run_id": last_run_id, "last_status": last_status}

    async def monitoring_status(self) -> MonitoringStatus:
        async with self._lock:
            return await self._monitoring()

    async def _route(
        self, state: BookingState,
    ) -> Literal["check_availability", "monitoring_command", "skip_scheduled_check"]:
        if state["action"] != Intent.CHECK_NOW:
            return "monitoring_command"
        if state["source"] == "scheduled" and not (await self._monitoring())["enabled"]:
            return "skip_scheduled_check"
        return "check_availability"

    async def _check(self, state: BookingState, runtime: Runtime[BookingContext]) -> dict:
        control = runtime.context.control
        if control is not None and control.cancelled:
            return {}
        result = await _check_browser(self._browser)
        if control is not None and control.cancelled:
            if isinstance(result, LoginChallenge):
                await self.cancel_challenge(result)
            return {"login_challenge": None, "browser_result": None}
        if isinstance(result, LoginChallenge):
            if self._sms_enabled and not state.get("sms_outcome"):
                return {"login_challenge": result.model_dump(), "browser_result": None}
            result = browser_failure()
        return {
            "booking_phase": "checked",
            "booking_result": "read_only",
            "browser_result": result,
            "login_challenge": None,
            "report": _AVAILABILITY_REPORTS[result["status"]],
        }

    def _after_check(self, state: BookingState) -> Literal["reserve_sms", "prepare_login", "report"]:
        if state.get("login_challenge"):
            return "reserve_sms"
        result = state.get("browser_result")
        if (
            self._sms_enabled and result and result["status"] == "login_required"
            and not state.get("login_prepared") and not state.get("sms_outcome")
        ):
            return "prepare_login"
        return "report"

    async def _login_tool(
        self, name: str, arguments: dict[str, str], *, timeout: timedelta = timedelta(seconds=90),
    ) -> LoginResult | None:
        content = await _call_tool(self._browser, name, arguments, timeout=timeout)
        try:
            return LoginResult.model_validate(content)
        except ValidationError:
            return None

    async def _prepare_login(self, state: BookingState, runtime: Runtime[BookingContext]) -> dict:
        update = {"login_prepared": True}
        control = runtime.context.control
        if control is not None and control.cancelled:
            return update
        outcome = await self._login_tool("prepare_login", {}, timeout=timedelta(minutes=3))
        if outcome is None or outcome.browser_session_id != state["browser_result"]["browser_session_id"]:
            return update
        if outcome.status == "otp_required" and outcome.evidence == "verified_code_form":
            challenge = _challenge(outcome)
            if challenge is not None:
                if control is not None and control.cancelled:
                    await self.cancel_challenge(challenge)
                else:
                    update["login_challenge"] = challenge.model_dump()
                    update["browser_result"] = None
                    return update
        if outcome.status == "authenticated" and outcome.evidence == "verified_booking_flow":
            return {**update, "browser_result": None}
        if not (control and control.cancelled) and outcome.status in ("unknown_screen", "error"):
            detail = _LOGIN_FAILURE_DETAILS.get(outcome.evidence, "Check the open browser.")
            update["report"] = f"Doctorim sign-in could not be verified. {detail}"
        return update

    @staticmethod
    def _after_prepare(state: BookingState) -> Literal["reserve_sms", "check_availability", "report"]:
        if state.get("login_challenge"):
            return "reserve_sms"
        return "check_availability" if state.get("browser_result") is None else "report"

    async def _reserve_sms(self, state: BookingState, runtime: Runtime[BookingContext]) -> dict:
        challenge = LoginChallenge.model_validate(state["login_challenge"])
        control = runtime.context.control
        if control is not None and control.cancelled:
            await self.cancel_challenge(challenge)
            return {"login_challenge": None}
        await self._db.execute("INSERT OR IGNORE INTO parked_sms VALUES (?)", (state["run_id"],))
        await self._db.commit()
        return {}

    @staticmethod
    def _after_reserve(state: BookingState) -> Literal["handle_sms", "report"]:
        return "handle_sms" if state.get("login_challenge") is not None else "report"

    async def _handle_sms(self, state: BookingState) -> dict:
        challenge = LoginChallenge.model_validate(state["login_challenge"])
        result = await self._sms_graph.ainvoke({
            "browser_session_id": challenge.browser_session_id,
            "expires_at": challenge.expires_at,
        })
        return {"sms_outcome": result["outcome"], "login_challenge": None}

    @staticmethod
    def _after_sms(state: BookingState) -> Literal["check_availability", "report"]:
        return "check_availability" if state["sms_outcome"] == "verified" else "report"

    async def submit_challenge(
        self, challenge: LoginChallenge, code: str, control: RunControl | None = None,
    ) -> Literal["verified", "retry", "expired"]:
        ids = {"browser_session_id": challenge.browser_session_id, "challenge_id": challenge.challenge_id}
        before = await self._login_tool("verify_login", {})
        if before is None or before.browser_session_id != challenge.browser_session_id:
            return "expired"
        if before.status == "authenticated" and before.evidence == "verified_booking_flow":
            return "verified"
        observed = _challenge(before)
        if (
            not challenge.is_live(time()) or before.status != "otp_required"
            or before.evidence != "verified_code_form" or observed != challenge
            or (control is not None and control.cancelled)
        ):
            return "expired"
        after = await self._login_tool("submit_login_code", {**ids, "code": code})
        if after is None or after.browser_session_id != challenge.browser_session_id:
            return "expired"
        if after.status == "authenticated" and after.evidence == "verified_booking_flow":
            return "verified"
        if (
            (after.status, after.evidence) in (("invalid_code", "rejected_code"), ("otp_required", "verified_code_form"))
            and _challenge(after) == challenge
        ):
            return "retry"
        return "expired"

    async def cancel_challenge(self, challenge: LoginChallenge) -> None:
        await self._login_tool("cancel_login", {
            "browser_session_id": challenge.browser_session_id, "challenge_id": challenge.challenge_id,
        })

    async def _skip(self, _state: BookingState) -> dict:
        return {
            "booking_phase": "skipped",
            "monitoring": await self._monitoring(),
            "report": "Scheduled monitoring is paused.",
        }

    async def _command(self, state: BookingState) -> dict:
        action = state["action"]
        if action in (Intent.PAUSE, Intent.RESUME):
            await self._db.execute(
                "UPDATE monitoring SET enabled = ? WHERE id = 1",
                (action == Intent.RESUME,),
            )
            await self._db.commit()
        monitoring = await self._monitoring()
        if action == Intent.UNSUPPORTED:
            report = "Supported commands are status, check now, pause, resume, and /cancel."
        else:
            mode = "enabled" if monitoring["enabled"] else "paused"
            last = monitoring["last_status"]
            report = f"Scheduled monitoring is {mode}. " + (
                _AVAILABILITY_REPORTS[last] if last is not None else "No check has completed yet."
            )
        return {"booking_phase": "control", "monitoring": monitoring, "report": report}

    async def notify(self, text: str, *, force_reply: bool = False, chat_id: int | None = None) -> int | None:
        if self._telegram is None:
            return None
        arguments: dict[str, str | bool | int] = {"text": text}
        if force_reply:
            arguments["force_reply"] = True
        if chat_id is not None:
            arguments["chat_id"] = chat_id
        content = await _call_tool(
            self._telegram, "notify", arguments, timeout=timedelta(seconds=20),
        )
        message_id = content.get("message_id") if content is not None else None
        return message_id if type(message_id) is int and message_id > 0 else None

    async def _report(self, state: BookingState, runtime: Runtime[BookingContext]) -> dict:
        control = runtime.context.control
        cancelled = control is not None and await control.finish()
        update: dict = {}
        if cancelled:
            update = {
                "booking_phase": "cancelled",
                "booking_result": "cancelled",
                "browser_result": None,
                "report": f"Check {state['run_id']} was cancelled.",
            }
        elif state.get("sms_outcome") in ("expired", "cancelled"):
            outcome = state["sms_outcome"]
            update = {
                "booking_phase": "cancelled" if outcome == "cancelled" else "checked",
                "booking_result": "cancelled" if outcome == "cancelled" else "read_only",
                "report": f"Doctorim sign-in challenge {outcome}.",
            }
        elif state.get("browser_result") is not None:
            await self._db.execute(
                "UPDATE monitoring SET last_run_id = ?, last_status = ? WHERE id = 1",
                (state["run_id"], state["browser_result"]["status"]),
            )
            await self._db.commit()
        await self._db.execute("DELETE FROM parked_sms WHERE run_id = ?", (state["run_id"],))
        await self._db.commit()
        update["monitoring"] = await self._monitoring()
        phase = update.get("booking_phase", state.get("booking_phase"))
        if self._telegram is None or phase == "skipped":
            return update

        scheduled_status = _scheduled_report_status(cast(BookingState, {**state, **update}))
        if scheduled_status is not None:
            async with self._db.execute("SELECT status FROM scheduled_notification WHERE id = 1") as cursor:
                previous = await cursor.fetchone()
            if previous == (scheduled_status,):
                return update

        message_id = await self.notify(update.get("report") or state["report"], chat_id=runtime.context.reply_chat_id)
        if message_id is None:
            update["notification"] = "failed"
        else:
            update.update(notification="sent", notification_message_id=message_id)
            if scheduled_status is not None:
                await self._db.execute("INSERT OR REPLACE INTO scheduled_notification VALUES (1, ?)", (scheduled_status,))
                await self._db.commit()
        return update

    async def invoke(
        self, action: Intent, *, source: RunSource = "manual",
        mode: BookingMode = "dry_run", run_id: str | None = None, control: RunControl | None = None,
        reply_chat_id: int | None = None,
    ) -> BookingState:
        action = Intent(action)
        if source not in ("manual", "scheduled") or mode not in ("dry_run", "auto"):
            raise ValueError("Invalid booking source or mode.")
        if source == "scheduled" and action is not Intent.CHECK_NOW:
            raise ValueError("Scheduled runs must check availability.")
        run_id = run_id or uuid4().hex
        UUID(run_id)
        config: RunnableConfig = {"configurable": {"thread_id": run_id}}
        context = BookingContext(control=control, reply_chat_id=reply_chat_id)
        async with self._lock:
            previous = await self._graph.aget_state(config)
            if previous.values:
                if (previous.values["action"], previous.values["source"], previous.values["mode"]) != (
                    action.value, source, mode,
                ):
                    raise ValueError("The run ID already belongs to another request.")
                if previous.interrupts:
                    return cast(BookingState, {**previous.values, "__interrupt__": previous.interrupts})
                if not previous.next:
                    return cast(BookingState, previous.values)
                return cast(BookingState, await self._graph.ainvoke(
                    None, config, context=context, durability="sync",
                ))
            state: BookingState = {"run_id": run_id, "source": source, "action": action.value, "mode": mode}
            return cast(BookingState, await self._graph.ainvoke(
                state, config, context=context, durability="sync",
            ))

    async def read_run(self, run_id: str) -> BookingState | None:
        UUID(run_id)
        async with self._lock:
            snapshot = await self._graph.aget_state({"configurable": {"thread_id": run_id}})
        return cast(BookingState, snapshot.values) if snapshot.values else None

    async def resume_sms(
        self, run_id: str, outcome: SmsOutcome, control: RunControl | None = None, *, reply_chat_id: int | None = None,
    ) -> BookingState:
        config: RunnableConfig = {"configurable": {"thread_id": run_id}}
        value = {"login_verified": True} if outcome == "verified" else {"outcome": outcome}
        async with self._lock:
            previous = await self._graph.aget_state(config)
            if not previous.interrupts:
                raise ValueError("The requested run is not parked for SMS authentication.")
            result = await self._graph.ainvoke(
                Command(resume=value), config, context=BookingContext(control, reply_chat_id), durability="sync",
            )
        return cast(BookingState, result)

    async def expire_parked_sms(self) -> None:
        """Finish abandoned challenges before a fresh browser starts a new login."""
        async with self._db.execute("SELECT run_id FROM parked_sms") as cursor:
            parked = await cursor.fetchall()
        for (run_id,) in parked:
            config: RunnableConfig = {"configurable": {"thread_id": run_id}}
            previous = await self._graph.aget_state(config)
            if previous.interrupts:
                await self.resume_sms(run_id, "expired")
            elif previous.next and previous.values.get("login_challenge"):
                updated = await self._graph.aupdate_state(
                    config, {"sms_outcome": "expired", "login_challenge": None}, as_node="handle_sms",
                )
                await self._graph.ainvoke(None, updated, context=BookingContext(None), durability="sync")
            else:
                await self._db.execute("DELETE FROM parked_sms WHERE run_id = ?", (run_id,))
                await self._db.commit()


async def _connect(stack: AsyncExitStack, params: StdioServerParameters) -> ClientSession:
    reader, writer = await stack.enter_async_context(stdio_client(params))
    session = await stack.enter_async_context(
        ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=150))
    )
    await session.initialize()
    return session


async def _init_scheduled_notification(db: aiosqlite.Connection, checkpointer: AsyncSqliteSaver) -> None:
    async with db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scheduled_notification'") as cursor:
        if await cursor.fetchone() is not None:
            return
    previous_status = None
    async with aclosing(checkpointer.alist(None)) as checkpoints:
        async for checkpoint in checkpoints:
            state = cast(BookingState, checkpoint.checkpoint["channel_values"])
            if state.get("notification") == "sent":
                previous_status = _scheduled_report_status(state)
                if previous_status is not None:
                    break
    await db.execute("CREATE TABLE IF NOT EXISTS scheduled_notification (id INTEGER PRIMARY KEY, status TEXT NOT NULL)")
    if previous_status is not None:
        await db.execute("INSERT OR IGNORE INTO scheduled_notification VALUES (1, ?)", (previous_status,))
    await db.commit()


@asynccontextmanager
async def open_booking_graph(
    browser: StdioServerParameters, telegram: StdioServerParameters | None = None,
    *, database: Path = STATE_DB, sms_enabled: bool = False,
) -> AsyncIterator[BookingGraph]:
    async with AsyncExitStack() as stack:
        checkpointer = await stack.enter_async_context(AsyncSqliteSaver.from_conn_string(str(database)))
        db = await stack.enter_async_context(aiosqlite.connect(database))
        await db.execute("""
            CREATE TABLE IF NOT EXISTS monitoring (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL DEFAULT 1,
                last_run_id TEXT,
                last_status TEXT
            )
        """)
        await db.execute("INSERT OR IGNORE INTO monitoring (id) VALUES (1)")
        await db.execute("CREATE TABLE IF NOT EXISTS parked_sms (run_id TEXT PRIMARY KEY)")
        await db.commit()
        await _init_scheduled_notification(db, checkpointer)
        browser_session = await _connect(stack, browser)
        telegram_session = await _connect(stack, telegram) if telegram is not None else None
        yield BookingGraph(checkpointer, db, browser_session, telegram_session, sms_enabled=sms_enabled)


def open_runtime_graph(
    settings: Settings, *, database: Path = STATE_DB, notifications: bool = True,
):
    display_env = {
        name: os.environ[name] for name in (
            "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "PLAYWRIGHT_BROWSERS_PATH",
        ) if name in os.environ
    }
    sms_enabled = bool(notifications and settings.telegram_enabled and settings.telegram_bot_token)
    args = ["-m", "doctorim_booker.mcp_servers.browser"]
    if sms_enabled:
        args.append("--runtime-auth")
    login_env = {
        name: os.environ[name] for name in (
            "DOCTORIM_PATIENT_ID", "DOCTORIM_PATIENT_PHONE", "DOCTORIM_PATIENT_PHONE_NUMBER",
        ) if sms_enabled and name in os.environ
    }
    browser = StdioServerParameters(
        command=sys.executable, args=args,
        env={
            **display_env,
            **login_env,
            "DOCTORIM_BROWSER_PROFILE": str(settings.browser_profile),
            "DOCTORIM_TELEGRAM_ENABLED": "false",
            "DOCTORIM_OPENAI_ENABLED": "false",
        },
    )
    telegram = None
    if notifications and settings.telegram_enabled and settings.telegram_bot_token:
        telegram = StdioServerParameters(
            command=sys.executable, args=["-m", "doctorim_booker.telegram"],
            env={
                "DOCTORIM_TELEGRAM_ENABLED": "true",
                "TELEGRAM_BOT_TOKEN": settings.telegram_bot_token,
                "DOCTORIM_OPENAI_ENABLED": "false",
            },
        )
    return open_booking_graph(browser, telegram, database=database, sms_enabled=sms_enabled)


async def check_once(settings: Settings) -> BrowserResult:
    try:
        async with open_runtime_graph(settings, notifications=False) as graph:
            run = await graph.invoke(Intent.CHECK_NOW, mode=settings.mode)
            return run["browser_result"] or browser_failure()
    except (McpError, OSError, ExceptionGroup):
        return browser_failure()
