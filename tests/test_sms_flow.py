import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path
from time import time
from unittest.mock import AsyncMock, patch

import httpx
from mcp import StdioServerParameters
from mcp.server.fastmcp import FastMCP

from doctorim_booker.mcp_servers.browser import AvailabilityResult, LoginResult
from doctorim_booker.telegram import InboundMessage, NotificationResult, Pairing, TelegramAPI, listen, save_pairing

if __name__ != "__main__":
    from doctorim_booker.agent import Intent, IntentDecision, IntentParser
    from doctorim_booker.graph import open_booking_graph, pending_challenge
    from doctorim_booker.main import MonitorRuntime


SESSION = "a" * 32
CHALLENGE = "b" * 32
GOOD_CODE = "773178"
BAD_CODE = "678144"


class SmsFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.database = root / "state.sqlite3"
        self.browser_log = root / "browser.txt"
        self.telegram_log = root / "telegram.jsonl"
        self.pairing = Pairing("test", 41, 91, 1, time())

    def servers(self, *modes):
        prefix = [str(Path(__file__).resolve())]
        return (
            StdioServerParameters(command=sys.executable, args=[*prefix, "browser", str(self.browser_log), *modes]),
            StdioServerParameters(command=sys.executable, args=[*prefix, "telegram", str(self.telegram_log)]),
        )

    async def test_nested_interrupt_only_for_positive_otp_and_resumes_same_thread(self):
        browser, _ = self.servers("no_slots", "unknown_screen", "login_required", "unconfirmed", "direct_otp")
        async with open_booking_graph(browser, database=self.database, sms_enabled=True) as graph:
            for expected in ("no_slots", "unknown_screen", "login_required", "login_required"):
                result = await graph.invoke(Intent.CHECK_NOW)
                self.assertEqual(result["browser_result"]["status"], expected)
                self.assertIsNone(pending_challenge(result))
            parked = await graph.invoke(Intent.CHECK_NOW)
            challenge = pending_challenge(parked)
            self.assertEqual(challenge.challenge_id, CHALLENGE)
            self.assertEqual((await graph.invoke(Intent.STATUS))["monitoring"]["last_status"], "login_required")
            recovered = await graph.resume_sms(parked["run_id"], "verified")
            self.assertEqual(recovered["run_id"], parked["run_id"])
            self.assertEqual(recovered["sms_outcome"], "verified")
            self.assertEqual(recovered["browser_result"]["status"], "no_slots")
            self.assertEqual(self.browser_log.read_text().count("prepare_login"), 2)

    async def test_worker_handles_fast_reply_invalid_code_and_authorization(self):
        browser, telegram = self.servers("otp")
        model = AsyncMock(return_value=IntentDecision(action="status"))
        outputs = []
        async with open_booking_graph(browser, telegram, database=self.database, sms_enabled=True) as graph:
            runtime = MonitorRuntime(
                graph, IntentParser(model), interval=300, mode="dry_run", pairing=self.pairing, write=outputs.append,
            )
            original_notify = graph.notify

            async def notify_with_fast_reply(text, *, force_reply=False, chat_id=None):
                prompt = await original_notify(text, force_reply=force_reply, chat_id=chat_id)
                if text.startswith("Doctorim sent an SMS"):
                    await runtime.receive(InboundMessage(10, 41, 91, 110, BAD_CODE, prompt))
                return prompt

            graph.notify = notify_with_fast_reply
            worker = asyncio.create_task(runtime.work())
            try:
                run_id = runtime.enqueue_tick()
                await asyncio.wait_for(runtime.queue.join(), 10)
                checkpoint = await graph.read_run(run_id)
                self.assertIsNotNone(checkpoint["login_challenge"])
                self.assertEqual(self.browser_log.read_text().count("submit_login_code"), 1)
                await runtime.receive(InboundMessage(11, 41, 91, 111, "status"))
                await runtime.receive(InboundMessage(12, 42, 91, 112, GOOD_CODE, 567))
                await runtime.receive(InboundMessage(13, 41, 92, 113, GOOD_CODE, 567))
                await runtime.receive(InboundMessage(14, 41, 91, 114, GOOD_CODE))
                await runtime.receive(InboundMessage(15, 41, 91, 115, GOOD_CODE, 999))
                await runtime.receive(InboundMessage(16, 41, 91, 116, f"Code: {GOOD_CODE}", 567))
                await runtime.receive(InboundMessage(10, 41, 91, 110, BAD_CODE, 567))
                await asyncio.wait_for(runtime.queue.join(), 10)
                self.assertEqual(self.browser_log.read_text().count("submit_login_code"), 1)
                self.assertIn("before the current SMS prompt", self.telegram_log.read_text())
                self.assertIn("refers to a different message", self.telegram_log.read_text())
                self.assertIn("just the six digits", self.telegram_log.read_text())

                await runtime.receive(InboundMessage(17, 41, 91, 117, GOOD_CODE, 567))
                await runtime.receive(InboundMessage(17, 41, 91, 117, GOOD_CODE, 567))
                await asyncio.wait_for(runtime.queue.join(), 10)
                done = await graph.read_run(run_id)
                self.assertEqual(done["sms_outcome"], "verified")
                self.assertEqual(done["browser_result"]["status"], "no_slots")
                self.assertEqual(self.browser_log.read_text().count("submit_login_code"), 2)
                self.assertEqual(self.browser_log.read_text().count("prepare_login"), 1)
                self.assertEqual(self.telegram_log.read_text().count("SMS reply received."), 2)
                self.assertIn("No Doctorim SMS prompt is active.", self.telegram_log.read_text())
                prompts = [
                    line for line in self.telegram_log.read_text().splitlines()
                    if json.loads(line).startswith("Doctorim sent an SMS")
                ]
                self.assertEqual(len(prompts), 1)
                model.assert_awaited_once_with("status")
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
        for code in (GOOD_CODE, BAD_CODE):
            self.assertNotIn(code.encode(), self.database.read_bytes())
            self.assertNotIn(code, self.telegram_log.read_text())
            self.assertNotIn(code, repr(outputs))

    async def test_restart_expires_instead_of_reusing_an_abandoned_sms_prompt(self):
        browser, _ = self.servers("otp")
        async with open_booking_graph(browser, database=self.database, sms_enabled=True) as graph:
            parked = await graph.invoke(Intent.CHECK_NOW)
            self.assertIsNotNone(pending_challenge(parked))
        async with open_booking_graph(browser, database=self.database, sms_enabled=True) as graph:
            await graph.expire_parked_sms()
            state = await graph.read_run(parked["run_id"])
            self.assertEqual(state["sms_outcome"], "expired")
            self.assertIsNone(state.get("login_challenge"))
            self.assertNotIn("submit_login_code", self.browser_log.read_text())

    async def test_monitor_timer_and_paired_getupdates_complete_an_offline_dry_run(self):
        browser, telegram = self.servers("otp")
        pairing_file = self.database.with_name("pairing.json")
        pairing = Pairing("123", 41, 91, 1, time())
        save_pairing(pairing_file, pairing)
        status_seen = asyncio.Event()
        manual_done = asyncio.Event()
        reports = []

        def write(report):
            reports.append(report)
            if report.startswith("Scheduled monitoring is enabled"):
                status_seen.set()
            if sum(text.startswith("No regular Maccabi") for text in reports) == 2:
                manual_done.set()

        def telegram_update(update_id, sender, text, reply=None):
            message = {
                "message_id": 567 + update_id, "from": {"id": sender},
                "chat": {"id": 91, "type": "private"}, "text": text,
            }
            if reply is not None:
                message["reply_to_message"] = {"message_id": reply}
            return {"update_id": update_id, "message": message}

        async def inbound(request):
            offset = json.loads(request.content)["offset"]
            if offset == 2:
                updates = [telegram_update(2, 41, "status"), telegram_update(3, 41, "check now")]
            elif offset == 4:
                await status_seen.wait()
                updates = [telegram_update(4, 42, GOOD_CODE), telegram_update(5, 41, GOOD_CODE)]
            else:
                await asyncio.Future()
            return httpx.Response(200, json={"ok": True, "result": updates})

        model = AsyncMock(side_effect=lambda text: IntentDecision(
            action="status" if text == "status" else "check_now",
        ))
        async with (
            open_booking_graph(browser, telegram, database=self.database, sms_enabled=True) as graph,
            httpx.MockTransport(inbound) as transport,
        ):
            api = TelegramAPI("123:fixture", transport)
            runtime = MonitorRuntime(
                graph, IntentParser(model), interval=300, mode="dry_run", pairing=pairing, write=write,
            )

            async def listener(consume):
                await listen(api, consume, path=pairing_file, lock_dir=pairing_file.parent)

            running = asyncio.create_task(runtime.run(listener))
            try:
                await asyncio.wait_for(manual_done.wait(), 15)
                self.assertEqual((await graph.monitoring_status())["last_status"], "no_slots")
            finally:
                running.cancel()
                with suppress(asyncio.CancelledError):
                    await running
        self.assertEqual(self.browser_log.read_text().count("prepare_login"), 1)
        self.assertEqual(self.browser_log.read_text().count("submit_login_code"), 1)
        self.assertEqual([call.args[0] for call in model.await_args_list], ["status", "check now"])

    async def test_cancel_expiry_and_replaced_browser_prevent_resume_by_reply(self):
        for reason in ("cancelled", "expired", "replaced"):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                self.database = Path(directory) / "new.sqlite3"
                self.browser_log = Path(directory) / "browser.txt"
                self.telegram_log = Path(directory) / "telegram.jsonl"
                browser, telegram = self.servers("replaced" if reason == "replaced" else "otp")
                async with open_booking_graph(browser, telegram, database=self.database, sms_enabled=True) as graph:
                    runtime = MonitorRuntime(
                        graph, None, interval=300, mode="dry_run", pairing=self.pairing, write=lambda _: None,
                    )
                    worker = asyncio.create_task(runtime.work())
                    try:
                        run_id = runtime.enqueue_tick()
                        await asyncio.wait_for(runtime.queue.join(), 10)
                        if reason == "cancelled":
                            await runtime.receive(InboundMessage(1, 41, 91, 101, "/cancel"))
                        clock = time() + (900 if reason == "expired" else 0)
                        with patch("doctorim_booker.main.time", return_value=clock):
                            await runtime.receive(InboundMessage(2, 41, 91, 102, GOOD_CODE, 567))
                            await asyncio.wait_for(runtime.queue.join(), 10)
                        result = await graph.read_run(run_id)
                        self.assertEqual(result["sms_outcome"], "cancelled" if reason == "cancelled" else "expired")
                        self.assertNotIn("submit_login_code", self.browser_log.read_text())
                    finally:
                        worker.cancel()
                        with suppress(asyncio.CancelledError):
                            await worker


def fake_server(service, log, modes):
    server = FastMCP("fake SMS integration")
    expires_at = time() + 300
    results = iter(modes)
    current = None

    def track(operation):
        with log.open("a", encoding="utf-8") as output:
            output.write(operation + "\n")

    if service == "telegram":
        @server.tool()
        def notify(text: str, force_reply: bool = False) -> NotificationResult:
            if force_reply != text.startswith("Doctorim sent an SMS"):
                raise AssertionError("Only the SMS prompt should open a reply composer")
            track(json.dumps(text))
            return NotificationResult(message_id=567)
    else:
        @server.tool()
        def check_availability() -> AvailabilityResult:
            nonlocal current
            track("check_availability")
            current = next(results, "no_slots")
            if current == "direct_otp":
                return AvailabilityResult(
                    status="otp_required", evidence="verified_code_form", browser_session_id=SESSION,
                    challenge_id=CHALLENGE, expires_at=expires_at,
                )
            if current == "no_slots":
                return AvailabilityResult(status="no_slots", evidence="no_free_appointments", browser_session_id=SESSION)
            if current == "unknown_screen":
                return AvailabilityResult(status="unknown_screen", evidence="unexpected_page", browser_session_id=SESSION)
            return AvailabilityResult(status="login_required", evidence="doctorim_login_form", browser_session_id=SESSION)

        @server.tool()
        def prepare_login() -> LoginResult:
            track("prepare_login")
            if current == "unconfirmed":
                return LoginResult(status="error", evidence="browser_timeout", browser_session_id=SESSION)
            if current == "login_required":
                return LoginResult(status="login_required", evidence="doctorim_login_form", browser_session_id=SESSION)
            return LoginResult(
                status="otp_required", evidence="verified_code_form", browser_session_id=SESSION,
                challenge_id=CHALLENGE, expires_at=expires_at,
            )

        @server.tool()
        def verify_login() -> LoginResult:
            track("verify_login")
            return LoginResult(
                status="otp_required", evidence="verified_code_form",
                browser_session_id="c" * 32 if current == "replaced" else SESSION,
                challenge_id=CHALLENGE, expires_at=expires_at,
            )

        @server.tool()
        def submit_login_code(browser_session_id: str, challenge_id: str, code: str) -> LoginResult:
            track("submit_login_code")
            assert (browser_session_id, challenge_id) == (SESSION, CHALLENGE)
            if code == GOOD_CODE:
                return LoginResult(status="authenticated", evidence="verified_booking_flow", browser_session_id=SESSION)
            return LoginResult(
                status="invalid_code", evidence="rejected_code", browser_session_id=SESSION,
                challenge_id=CHALLENGE, expires_at=expires_at,
            )

        @server.tool()
        def cancel_login(browser_session_id: str, challenge_id: str) -> LoginResult:
            track("cancel_login")
            return LoginResult(status="cancelled", evidence="challenge_cancelled", browser_session_id=SESSION)

    server.run(transport="stdio")


if __name__ == "__main__":
    fake_server(sys.argv[1], Path(sys.argv[2]), sys.argv[3:])
