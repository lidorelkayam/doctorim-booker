"""Command-line entry point and monitoring runtime."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import time
from typing import TYPE_CHECKING
from uuid import uuid4

from .config import ConfigError, Settings, load_settings
from .run_control import RunControl

if TYPE_CHECKING:
    from .agent import CancelCommand, Intent, IntentParser
    from .graph import BookingGraph, BookingMode, BookingState, RunSource
    from .sms_auth import LoginChallenge, SmsOutcome
    from .telegram import InboundMessage, Pairing


@dataclass(frozen=True)
class QueuedEvent:
    intent: Intent
    source: RunSource = "manual"
    run_id: str = field(default_factory=lambda: uuid4().hex)
    text: str | None = field(default=None, repr=False)
    control: RunControl | None = None
    reply_chat_id: int | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AuthReply:
    update_id: int
    chat_id: int
    sender_id: int
    message_id: int
    reply_to_message_id: int | None
    code: str | None = field(repr=False)


@dataclass(frozen=True)
class AuthWake:
    run_id: str


@dataclass
class PendingAuth:
    event: QueuedEvent
    challenge: LoginChallenge
    chat_id: int
    sender_id: int
    prompt_message_id: int
    timer: asyncio.TimerHandle
    last_reply_update_id: int = 0


class MonitorRuntime:
    def __init__(
        self, graph: BookingGraph, parser: IntentParser | None, *,
        interval: int, mode: BookingMode, write: Callable[[str], None] = print,
        pairing: Pairing | None = None,
    ) -> None:
        self.graph = graph
        self.parser = parser
        self.interval = interval
        self.mode = mode
        self.write = write
        self.pairing = pairing
        self.queue: asyncio.Queue[QueuedEvent | AuthReply | AuthWake] = asyncio.Queue()
        self._checks: dict[str, RunControl] = {}
        self._active_run_id: str | None = None
        self._scheduled_pending = False
        self._monitoring_enabled = True
        self._pending_auth: PendingAuth | None = None
        self._deferred: deque[QueuedEvent] = deque()

    def _enqueue(
        self, intent: Intent, *, source: RunSource = "manual", text: str | None = None,
        reply_chat_id: int | None = None,
    ) -> str:
        from .agent import Intent

        control = RunControl() if intent is Intent.CHECK_NOW else None
        event = QueuedEvent(intent=intent, source=source, text=text, control=control, reply_chat_id=reply_chat_id)
        if control is not None:
            self._checks[event.run_id] = control
        self.queue.put_nowait(event)
        return event.run_id

    def enqueue_tick(self) -> str | None:
        from .agent import Intent

        if self._scheduled_pending or not self._monitoring_enabled:
            return None
        self._scheduled_pending = True
        return self._enqueue(Intent.CHECK_NOW, source="scheduled")

    async def _cancel(self, command: CancelCommand, reply_chat_id: int | None = None) -> None:
        pending = self._pending_auth
        waiting_id = pending.event.run_id if pending else None
        run_id = command.run_id or self._active_run_id or waiting_id or next(iter(self._checks), None)
        target = self._checks.get(run_id) if run_id is not None else None
        if target is None:
            report = "No matching check is waiting or running."
        elif await target.cancel():
            report = f"Cancellation requested for check {run_id}."
            if self._pending_auth is not None and run_id == self._pending_auth.event.run_id:
                self.queue.put_nowait(AuthWake(run_id))
        else:
            report = "That check has already passed its cancellation boundary."
        self.write(report)
        await self.graph.notify(report, chat_id=reply_chat_id)

    async def receive(self, message: InboundMessage) -> None:
        from .agent import Intent, parse_runtime_control, recognize_command
        from .sms_auth import sms_code
        from .telegram import PairedUser

        reply_chat_id = None
        if self.pairing is not None:
            if PairedUser(message.account_id, message.chat_id) not in self.pairing.users:
                return
            if message.chat_id != self.pairing.chat_id:
                reply_chat_id = message.chat_id

        control = parse_runtime_control(message.text)
        if control is not None:
            await self._cancel(control, reply_chat_id)
            return
        code = sms_code(message.text)
        pending = self._pending_auth
        if code is not None and reply_chat_id is not None:
            await self.graph.notify("Doctorim SMS codes are accepted in the primary paired chat.", chat_id=reply_chat_id)
            return
        if code is not None or (
            reply_chat_id is None and pending is not None and message.reply_to_message_id == pending.prompt_message_id
        ):
            self.queue.put_nowait(AuthReply(
                update_id=message.update_id, chat_id=message.chat_id, sender_id=message.account_id,
                message_id=message.message_id, reply_to_message_id=message.reply_to_message_id, code=code,
            ))
            return

        if self.parser is None:
            command = message.text.strip().casefold()
            intent = {
                "status": Intent.STATUS,
                "check now": Intent.CHECK_NOW,
                "check_now": Intent.CHECK_NOW,
                "pause": Intent.PAUSE,
                "resume": Intent.RESUME,
            }.get(command, Intent.UNSUPPORTED)
            self._enqueue(intent, reply_chat_id=reply_chat_id)
            return

        intent = recognize_command(message.text)
        text = message.text if intent is not Intent.UNSUPPORTED else None
        self._enqueue(intent, text=text, reply_chat_id=reply_chat_id)

    def _show_result(self, result: BookingState) -> None:
        self._monitoring_enabled = result["monitoring"]["enabled"]
        self.write(result["report"])
        if result.get("notification") == "failed":
            self.write("Telegram could not confirm delivery of the report.")

    async def _release(self, event: QueuedEvent) -> None:
        if event.control is not None:
            await event.control.finish()
            self._checks.pop(event.run_id, None)
            if self._active_run_id == event.run_id:
                self._active_run_id = None
        if event.source == "scheduled":
            self._scheduled_pending = False

    async def _park(self, event: QueuedEvent, challenge: LoginChallenge) -> bool:
        if self.pairing is not None and not event.control.cancelled and challenge.is_live(time()):
            prompt = await self.graph.notify(
                "Doctorim sent an SMS. Send the six-digit code here.",
                force_reply=True,
            )
            if prompt is not None:
                timer = asyncio.get_running_loop().call_later(
                    max(0, challenge.expires_at - time()), self.queue.put_nowait, AuthWake(event.run_id),
                )
                self._pending_auth = PendingAuth(
                    event, challenge, self.pairing.chat_id, self.pairing.account_id, prompt, timer,
                )
                self._active_run_id = None
                if event.reply_chat_id is not None:
                    await self.graph.notify(
                        "Doctorim is waiting for sign-in through the primary paired Telegram chat.",
                        chat_id=event.reply_chat_id,
                    )
                if event.control.cancelled:
                    self.queue.put_nowait(AuthWake(event.run_id))
                return True

        await self.graph.cancel_challenge(challenge)
        outcome = "cancelled" if event.control.cancelled else "expired"
        self._show_result(await self.graph.resume_sms(
            event.run_id, outcome, event.control, reply_chat_id=event.reply_chat_id,
        ))
        return False

    async def _finish_auth(self, pending: PendingAuth, outcome: SmsOutcome) -> None:
        pending.timer.cancel()
        self._pending_auth = None
        if outcome != "verified":
            await self.graph.cancel_challenge(pending.challenge)
        try:
            result = await self.graph.resume_sms(
                pending.event.run_id, outcome, pending.event.control, reply_chat_id=pending.event.reply_chat_id,
            )
            self._show_result(result)
        finally:
            await self._release(pending.event)
            while self._deferred:
                self.queue.put_nowait(self._deferred.popleft())

    async def _handle_auth(self, event: AuthReply | AuthWake) -> None:
        pending = self._pending_auth
        if pending is None:
            if isinstance(event, AuthReply) and self.pairing is not None and (
                event.chat_id, event.sender_id
            ) == (self.pairing.chat_id, self.pairing.account_id):
                await self.graph.notify("No Doctorim SMS prompt is active. Send 'check now' to start a new check.")
            return
        if isinstance(event, AuthWake) and event.run_id != pending.event.run_id:
            return
        if isinstance(event, AuthReply) and (event.chat_id, event.sender_id) != (pending.chat_id, pending.sender_id):
            return
        control = pending.event.control
        if control.cancelled:
            await self._finish_auth(pending, "cancelled")
        elif not pending.challenge.is_live(time()):
            await self._finish_auth(pending, "expired")
        elif isinstance(event, AuthReply) and event.update_id > pending.last_reply_update_id:
            pending.last_reply_update_id = event.update_id
            if event.reply_to_message_id not in (None, pending.prompt_message_id):
                await self.graph.notify("That reply refers to a different message. Send the current six-digit code here.")
                return
            if event.reply_to_message_id is None and event.message_id <= pending.prompt_message_id:
                await self.graph.notify("That message arrived before the current SMS prompt. Send the current code here.")
                return
            if event.code is None or len(event.code) != 6:
                await self.graph.notify("Send just the six digits from the SMS.")
                return
            self.write("SMS code matched the active challenge. Checking with Doctorim.")
            await self.graph.notify("SMS reply received. Checking with Doctorim.")
            outcome = await self.graph.submit_challenge(pending.challenge, event.code, control)
            if control.cancelled:
                await self._finish_auth(pending, "cancelled")
            elif outcome == "verified":
                await self._finish_auth(pending, "verified")
            elif outcome == "retry" and pending.challenge.is_live(time()):
                await self.graph.notify("Doctorim did not accept the code. Send the correct six-digit code here.")
            else:
                await self._finish_auth(pending, "expired")

    async def work(self) -> None:
        from .agent import Intent
        from .graph import pending_challenge

        while True:
            event = await self.queue.get()
            try:
                if isinstance(event, (AuthReply, AuthWake)):
                    await self._handle_auth(event)
                elif self._pending_auth is not None and event.control is not None and not event.control.cancelled:
                    self._deferred.append(event)
                else:
                    control = event.control
                    if control is not None:
                        self._active_run_id = event.run_id
                    parked = False
                    try:
                        intent = event.intent
                        if (
                            event.text is not None and self.parser is not None
                            and not (control and control.cancelled)
                        ):
                            decision = await self.parser.parse_authorized(event.text)
                            intent = decision if isinstance(decision, Intent) else Intent.UNSUPPORTED
                        if control is not None and intent is not Intent.CHECK_NOW and await control.finish():
                            intent = Intent.CHECK_NOW
                        result = await self.graph.invoke(
                            intent, source=event.source, mode=self.mode, run_id=event.run_id,
                            control=control if intent is Intent.CHECK_NOW else None, reply_chat_id=event.reply_chat_id,
                        )
                        challenge = pending_challenge(result)
                        if challenge is not None:
                            parked = await self._park(event, challenge)
                        else:
                            self._show_result(result)
                    finally:
                        if not parked:
                            await self._release(event)
            finally:
                self.queue.task_done()

    async def _timer(self) -> None:
        while True:
            self.enqueue_tick()
            await asyncio.sleep(self.interval)

    async def run(
        self, listen: Callable[[Callable[[InboundMessage], Awaitable[None]]], Awaitable[None]] | None = None,
    ) -> None:
        self._monitoring_enabled = (await self.graph.monitoring_status())["enabled"]
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self.work())
                tasks.create_task(self._timer())
                if listen is not None:
                    tasks.create_task(listen(self.receive))
        finally:
            if self._pending_auth is not None:
                self._pending_auth.timer.cancel()


async def run_monitor(settings: Settings) -> None:
    from contextlib import AsyncExitStack

    import httpx

    from .agent import create_intent_parser
    from .graph import open_runtime_graph
    from .telegram import PAIRING_FILE, TelegramAPI, listen, load_pairing

    async with AsyncExitStack() as stack:
        listener = None
        pairing = None
        if settings.telegram_bot_token:
            transport = await stack.enter_async_context(httpx.AsyncHTTPTransport())
            telegram = TelegramAPI(settings.telegram_bot_token, transport)
            pairing = load_pairing(PAIRING_FILE, telegram.bot_id)

            async def listener(consume):
                await listen(telegram, consume)

        parser = None
        if settings.openai_enabled:
            client = await stack.enter_async_context(httpx.AsyncClient())
            parser = create_intent_parser(settings, client)
        graph = await stack.enter_async_context(open_runtime_graph(settings))
        await graph.expire_parked_sms()
        runtime = MonitorRuntime(
            graph, parser, interval=settings.check_interval, mode=settings.mode, pairing=pairing,
        )
        print("Monitoring Doctorim. Press Ctrl+C to stop.", flush=True)
        await runtime.run(listener)


def _monitor_exit(settings: Settings, parser: argparse.ArgumentParser) -> int:
    from mcp.shared.exceptions import McpError

    from .telegram import TelegramError

    try:
        try:
            asyncio.run(run_monitor(settings))
        except* (TelegramError, McpError, OSError) as error:
            if len(error.exceptions) == 1 and isinstance(error.exceptions[0], TelegramError):
                parser.exit(1, f"{error.exceptions[0]}\n")
            parser.exit(1, "Monitoring stopped. Check the browser and Telegram configuration.\n")
    except KeyboardInterrupt:
        return 130
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Doctorim appointment availability")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--once", action="store_true", help="perform one read-only availability check")
    actions.add_argument("--monitor", action="store_true", help="run scheduled checks and listen for paired Telegram commands")
    actions.add_argument("--pair-telegram", action="store_true", help="pair a private Telegram chat")
    actions.add_argument("--test-telegram", action="store_true", help="send one test message to the paired chat")
    args = parser.parse_args()
    try:
        settings = load_settings()
    except ConfigError as error:
        parser.error(str(error))

    if args.pair_telegram or args.test_telegram:
        from .telegram import TelegramError, pair_telegram, send_test_notification

        if not settings.telegram_bot_token:
            parser.error("Set DOCTORIM_TELEGRAM_ENABLED=true and TELEGRAM_BOT_TOKEN in .env.")
        try:
            if args.pair_telegram:
                asyncio.run(pair_telegram(settings.telegram_bot_token))
            else:
                result = asyncio.run(send_test_notification(settings.telegram_bot_token))
                print(f"Telegram test message sent. Message ID {result.message_id}.")
        except TelegramError as error:
            parser.exit(1, f"{error}\n")
        except KeyboardInterrupt:
            return 130
        return 0

    if args.monitor:
        return _monitor_exit(settings, parser)

    if args.once or settings.once:
        from .graph import check_once

        result = asyncio.run(check_once(settings))
        print(json.dumps(result))
        return int(result["status"] == "error")

    print("Configuration is valid. Use --once or --monitor to check availability.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
