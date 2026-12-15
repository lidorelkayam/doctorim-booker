import asyncio
import unittest
from contextlib import suppress
from unittest.mock import AsyncMock

from doctorim_booker.agent import Intent, IntentDecision, IntentParser
from doctorim_booker.main import MonitorRuntime
from doctorim_booker.telegram import InboundMessage


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_timer_and_listener_share_a_worker_and_respect_persisted_pause(self):
        enabled = False
        reports = asyncio.Queue()
        check_started = asyncio.Event()
        finish_check = asyncio.Event()
        calls = []

        class Graph:
            async def monitoring_status(self):
                return {"enabled": enabled}

            async def invoke(self, intent, *, source, **kwargs):
                nonlocal enabled
                calls.append((intent, source))
                if intent in (Intent.PAUSE, Intent.RESUME):
                    enabled = intent is Intent.RESUME
                if intent is Intent.CHECK_NOW:
                    check_started.set()
                    await finish_check.wait()
                return {"monitoring": {"enabled": enabled}, "report": intent.value}

        runtime = MonitorRuntime(
            Graph(), None, interval=0.01, mode="dry_run", write=reports.put_nowait,
        )
        callback = asyncio.Queue()

        async def fake_listen(consume):
            callback.put_nowait(consume)
            await asyncio.Future()

        task = asyncio.create_task(runtime.run(fake_listen))
        try:
            async with asyncio.timeout(2):
                receive = await callback.get()
                await receive(InboundMessage(1, 41, 41, 101, "status"))
                self.assertEqual(await reports.get(), "status")
                self.assertFalse(check_started.is_set())
                await receive(InboundMessage(2, 41, 41, 102, "resume"))
                self.assertEqual(await reports.get(), "resume")
                await check_started.wait()
                await receive(InboundMessage(3, 41, 41, 103, "pause"))
                finish_check.set()
                self.assertEqual(await reports.get(), "check_now")
                self.assertEqual(await reports.get(), "pause")
                await receive(InboundMessage(4, 41, 41, 104, "status"))
                self.assertEqual(await reports.get(), "status")
                self.assertIsNone(runtime.enqueue_tick())
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        self.assertEqual(calls, [
            (Intent.STATUS, "manual"), (Intent.RESUME, "manual"),
            (Intent.CHECK_NOW, "scheduled"), (Intent.PAUSE, "manual"), (Intent.STATUS, "manual"),
        ])

    async def test_authorized_text_is_classified_in_worker_and_codes_are_filtered(self):
        model = AsyncMock(return_value=IntentDecision(action="status"))
        graph = AsyncMock()
        graph.invoke.return_value = {"monitoring": {"enabled": True}, "report": "done"}
        runtime = MonitorRuntime(
            graph, IntentParser(model), interval=300, mode="dry_run", write=lambda _: None,
        )
        await runtime.receive(InboundMessage(1, 41, 41, 101, "Could you show me the status?"))
        await runtime.receive(InboundMessage(2, 41, 41, 102, "123456", reply_to_message_id=90))
        model.assert_not_awaited()
        worker = asyncio.create_task(runtime.work())
        try:
            await asyncio.wait_for(runtime.queue.join(), 2)
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        model.assert_awaited_once_with("Could you show me the status?")
        self.assertEqual(
            [call.args[0] for call in graph.invoke.await_args_list],
            [Intent.STATUS],
        )
