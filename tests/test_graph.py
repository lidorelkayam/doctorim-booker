import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path

from mcp import StdioServerParameters
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel

from doctorim_booker.agent import Intent
from doctorim_booker.graph import open_booking_graph
from doctorim_booker.main import MonitorRuntime
from doctorim_booker.run_control import RunControl
from doctorim_booker.telegram import InboundMessage, PairedUser, Pairing


SESSION_ID = "8924fe54cacb47cdaeff0fa28e10e5e0"
SENSITIVE = "fixture-patient-data-must-stay-out-of-checkpoints"


class FakeAvailability(BaseModel):
    status: str
    evidence: str
    browser_session_id: str
    raw_content: str


class FakeNotification(BaseModel):
    message_id: int | str


class GraphTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / "state.sqlite3"
        self.browser_calls = self.directory / "browser.jsonl"
        self.telegram_calls = self.directory / "telegram.jsonl"

    def server(self, kind, log, *outcomes):
        return StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).resolve()), kind, str(log), *outcomes],
        )

    async def test_manual_and_scheduled_checks_use_read_only_tool_and_persist(self):
        browser = self.server("browser", self.browser_calls, "no_slots", "login_required", "unknown_screen")
        telegram = self.server("telegram", self.telegram_calls)
        async with open_booking_graph(browser, telegram, database=self.database) as graph:
            manual = await graph.invoke(Intent.CHECK_NOW, mode="auto")
            scheduled = await graph.invoke(Intent.CHECK_NOW, source="scheduled")
            unknown = await graph.invoke(Intent.CHECK_NOW, source="scheduled", mode="auto")
            repeated = await graph.invoke(Intent.CHECK_NOW, mode="auto", run_id=manual["run_id"])
            self.assertEqual(repeated, manual)

        for run, status in zip((manual, scheduled, unknown), ("no_slots", "login_required", "unknown_screen")):
            self.assertEqual(run["booking_result"], "read_only")
            self.assertEqual(run["browser_result"]["status"], status)
            self.assertEqual(run["browser_result"]["browser_session_id"], SESSION_ID)
        self.assertEqual(manual["notification_message_id"], 71)
        self.assertEqual(len({run["run_id"] for run in (manual, scheduled, unknown)}), 3)
        self.assertEqual(self.browser_calls.read_text().splitlines(), ["check_availability"] * 3)
        outgoing = [json.loads(line) for line in self.telegram_calls.read_text().splitlines()]
        self.assertEqual(outgoing, [run["report"] for run in (manual, scheduled, unknown)])

        async with open_booking_graph(browser, database=self.database) as graph:
            old_run = await graph.read_run(manual["run_id"])
            status = await graph.invoke(Intent.STATUS)
            self.assertEqual(old_run, manual)
            self.assertEqual(status["monitoring"]["last_run_id"], unknown["run_id"])
            self.assertEqual(status["monitoring"]["last_status"], "unknown_screen")
        self.assertNotIn(SENSITIVE.encode(), self.database.read_bytes())

    async def test_paused_state_survives_reopening_and_manual_check_still_runs(self):
        browser = self.server("browser", self.browser_calls, "no_slots", "no_slots")
        async with open_booking_graph(browser, database=self.database) as graph:
            paused = await graph.invoke(Intent.PAUSE)
            self.assertFalse(paused["monitoring"]["enabled"])
        async with open_booking_graph(browser, database=self.database) as graph:
            skipped = await graph.invoke(Intent.CHECK_NOW, source="scheduled")
            self.assertEqual(skipped["booking_phase"], "skipped")
            self.assertIsNone(skipped["monitoring"]["last_status"])
            self.assertFalse(self.browser_calls.exists())
            manual = await graph.invoke(Intent.CHECK_NOW)
            self.assertEqual(manual["browser_result"]["status"], "no_slots")
            resumed = await graph.invoke(Intent.RESUME)
            self.assertTrue(resumed["monitoring"]["enabled"])
            scheduled = await graph.invoke(Intent.CHECK_NOW, source="scheduled")
            self.assertEqual(scheduled["browser_result"]["status"], "no_slots")
        self.assertEqual(self.browser_calls.read_text().splitlines(), ["check_availability"] * 2)

    async def test_scheduled_reports_only_send_status_changes_across_restarts(self):
        telegram = self.server("telegram", self.telegram_calls)
        browser = self.server("browser", self.browser_calls, "no_slots", "no_slots")
        async with open_booking_graph(browser, telegram, database=self.database) as graph:
            first = await graph.invoke(Intent.CHECK_NOW, source="scheduled")
            repeat = await graph.invoke(Intent.CHECK_NOW, source="scheduled")
            self.assertEqual(first["notification"], "sent")
            self.assertNotIn("notification", repeat)

            binding = Pairing("123", 41, 41, 1, 0, (PairedUser(42, 52),))
            monitor = MonitorRuntime(graph, None, interval=60, mode="dry_run", pairing=binding, write=lambda _: None)
            worker = asyncio.create_task(monitor.work())
            try:
                await monitor.receive(InboundMessage(2, 42, 52, 101, "status"))
                await asyncio.wait_for(monitor.queue.join(), 5)
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

        # Simulate upgrading a database whose reports were recorded only in checkpoints.
        with sqlite3.connect(self.database) as connection:
            connection.execute("DROP TABLE scheduled_notification")

        browser = self.server("browser", self.browser_calls, "no_slots", "unknown_screen", "unknown_screen", "no_slots")
        async with open_booking_graph(browser, telegram, database=self.database) as graph:
            runs = [await graph.invoke(Intent.CHECK_NOW, source="scheduled") for _ in range(4)]
        self.assertEqual([run.get("notification") for run in runs], [None, "sent", None, "sent"])
        messages = [json.loads(line) for line in self.telegram_calls.read_text().splitlines()]
        self.assertEqual(messages[0], first["report"])
        self.assertEqual(messages[1]["chat_id"], 52)
        self.assertTrue(messages[1]["text"].startswith("Scheduled monitoring is enabled."))
        self.assertEqual(messages[2:], [runs[1]["report"], runs[3]["report"]])

    async def test_unverified_browser_result_and_notification_failure_are_safe(self):
        browser = self.server("browser", self.browser_calls, "otp_required", "incorrect_evidence", "invalid_session")
        telegram = self.server("telegram-error", self.telegram_calls)
        async with open_booking_graph(browser, telegram, database=self.database) as graph:
            for _ in range(3):
                run = await graph.invoke(Intent.CHECK_NOW)
                self.assertEqual(run["browser_result"]["status"], "error")
                self.assertEqual(run["notification"], "failed")
                self.assertNotIn("notification_message_id", run)
                self.assertNotIn(SENSITIVE, str(run))
        self.assertNotIn(SENSITIVE.encode(), self.database.read_bytes())

    async def test_runtime_cancels_active_and_queued_checks_without_interrupting_the_browser_call(self):
        browser = self.server("browser", self.browser_calls, "blocked", "no_slots")
        telegram = self.server("telegram", self.telegram_calls)
        messages = []
        async with open_booking_graph(browser, telegram, database=self.database) as graph:
            runtime = MonitorRuntime(graph, None, interval=300, mode="auto", write=messages.append)
            worker = asyncio.create_task(runtime.work())
            try:
                await runtime.receive(InboundMessage(1, 41, 41, 101, "check now"))
                async with asyncio.timeout(5):
                    while not self.browser_calls.exists():
                        await asyncio.sleep(0.01)

                queued_id = runtime.enqueue_tick()
                self.assertIsNotNone(queued_id)
                self.assertIsNone(runtime.enqueue_tick())
                await runtime.receive(InboundMessage(2, 41, 41, 102, f"/cancel {queued_id}"))
                await runtime.receive(InboundMessage(3, 41, 41, 103, "/cancel"))
                self.assertEqual(len(messages), 2)
                self.assertTrue(all("Cancellation requested" in message for message in messages))
                active_id = messages[-1].split()[-1].removesuffix(".")

                self.browser_calls.with_suffix(".release").touch()
                await asyncio.wait_for(runtime.queue.join(), 5)
                self.assertEqual(self.browser_calls.read_text().splitlines(), ["check_availability"])
                for run_id in (active_id, queued_id):
                    result = await graph.read_run(run_id)
                    self.assertEqual(result["booking_result"], "cancelled")
                    self.assertIsNone(result["browser_result"])
                self.assertIsNone((await graph.monitoring_status())["last_status"])

                next_run_id = runtime.enqueue_tick()
                await asyncio.wait_for(runtime.queue.join(), 5)
                self.assertEqual((await graph.read_run(next_run_id))["browser_result"]["status"], "no_slots")
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
        self.assertEqual(self.browser_calls.read_text().splitlines(), ["check_availability"] * 2)

    async def test_cancellation_and_final_submission_share_one_gate(self):
        cancelled = RunControl()
        self.assertTrue(await cancelled.cancel())
        self.assertFalse(await cancelled.begin_final_submission())
        self.assertTrue(await cancelled.finish())

        submitting = RunControl()
        self.assertTrue(await submitting.begin_final_submission())
        self.assertFalse(await submitting.cancel())
        self.assertFalse(await submitting.begin_final_submission())
        self.assertFalse(await submitting.finish())


def _fake_stdio_server(kind, log, outcomes):
    server = FastMCP("fake Doctorim service")
    results = iter(outcomes)

    if kind == "browser":
        @server.tool()
        async def check_availability() -> FakeAvailability:
            with log.open("a", encoding="utf-8") as output:
                output.write("check_availability\n")
            outcome = next(results)
            if outcome == "blocked":
                while not log.with_suffix(".release").exists():
                    await asyncio.sleep(0.01)
                outcome = "no_slots"
            evidence = {
                "no_slots": "no_free_appointments",
                "login_required": "doctorim_login_form",
                "unknown_screen": "unexpected_page",
            }.get(outcome, "no_free_appointments")
            return FakeAvailability(
                status="no_slots" if outcome in ("incorrect_evidence", "invalid_session") else outcome,
                evidence="doctorim_login_form" if outcome == "incorrect_evidence" else evidence,
                browser_session_id=SENSITIVE if outcome == "invalid_session" else SESSION_ID,
                raw_content=SENSITIVE,
            )
    else:
        @server.tool()
        def notify(text: str, chat_id: int | None = None) -> FakeNotification:
            with log.open("a", encoding="utf-8") as output:
                output.write(json.dumps(text if chat_id is None else {"chat_id": chat_id, "text": text}) + "\n")
            return FakeNotification(message_id=71 if kind == "telegram" else SENSITIVE)

    server.run(transport="stdio")


if __name__ == "__main__":
    _fake_stdio_server(sys.argv[1], Path(sys.argv[2]), sys.argv[3:])
