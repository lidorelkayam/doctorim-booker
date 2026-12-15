import asyncio
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from doctorim_booker.telegram import (
    PairedUser,
    TelegramAPI,
    TelegramError,
    listen,
    load_pairing,
    pair,
)


TOKEN = "123:fake-bot-token"


def update(update_id, text, *, sender=41, chat=41, chat_type="private", reply=None):
    message = {
        "message_id": update_id + 100,
        "from": {"id": sender},
        "chat": {"id": chat, "type": chat_type},
        "text": text,
    }
    if reply is not None:
        message["reply_to_message"] = {"message_id": reply}
    return {"update_id": update_id, "message": message}


def updates(*items):
    return httpx.Response(200, json={"ok": True, "result": items})


def conflict():
    return httpx.Response(409, json={"ok": False, "error_code": 409})


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lock_dir = Path(directory.name)
        self.path = self.lock_dir / ".telegram-pairing.json"
        self.options = {"path": self.path, "lock_dir": self.lock_dir}

    async def pair_fake(self):
        def fake(request):
            self.assertEqual(request.url.path, f"/bot{TOKEN}/getUpdates")
            return updates(update(1, "/pair wrong"), update(2, "/pair test-code", chat_type="group"),
                           update(3, "/pair test-code"))

        async with httpx.MockTransport(fake) as transport:
            with patch("doctorim_booker.telegram.secrets.token_urlsafe", return_value="test-code"):
                return await pair(TelegramAPI(TOKEN, transport), show=lambda _: None, **self.options)

    async def test_pairing_authorization_duplicate_and_restart(self):
        binding = await self.pair_fake()
        self.assertEqual((binding.account_id, binding.chat_id, binding.last_update_id), (41, 41, 3))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        authorized = update(7, "fixture-code", reply=56)
        cases = [
            updates(update(4, "check_now", sender=42), update(5, "pause", chat=42),
                    update(6, "/cancel", chat_type="group"), authorized, authorized),
            updates(authorized),
            conflict(),
        ]
        offsets = []
        consumed = []

        async def consume(message):
            consumed.append(message)

        def fake(request):
            payload = json.loads(request.content)
            offsets.append(payload["offset"])
            self.assertEqual(payload["allowed_updates"], ["message"])
            return cases.pop(0)

        async with httpx.MockTransport(fake) as transport:
            api = TelegramAPI(TOKEN, transport)
            with self.assertRaisesRegex(TelegramError, "already active"):
                await listen(api, consume, **self.options)
            cases.extend([updates(authorized, update(8, "/pair test-code")), conflict()])
            with self.assertRaisesRegex(TelegramError, "already active"):
                await listen(api, consume, **self.options)

        self.assertEqual(offsets, [4, 8, 8, 8, 9])
        self.assertEqual(len(consumed), 1)
        self.assertEqual(consumed[0].reply_to_message_id, 56)
        self.assertNotIn("fixture-code", repr(consumed[0]))
        self.assertNotIn("fixture-code", self.path.read_text())
        self.assertEqual(load_pairing(self.path, "123").last_update_id, 7)

    async def test_expired_or_wrong_pairing_cannot_create_a_binding(self):
        async def fake(request):
            if "offset" not in json.loads(request.content):
                return updates(update(1, "/pair wrong"))
            await asyncio.sleep(1)
            return updates(update(2, "/pair test-code"))

        async with httpx.MockTransport(fake) as transport:
            with patch("doctorim_booker.telegram.secrets.token_urlsafe", return_value="test-code"):
                with self.assertRaisesRegex(TelegramError, "expired"):
                    await pair(TelegramAPI(TOKEN, transport), lifetime=0.02,
                               show=lambda _: None, **self.options)
        self.assertFalse(self.path.exists())

    async def test_second_pairing_preserves_the_primary_and_authorizes_exact_pairs(self):
        primary = await self.pair_fake()
        batches = [
            updates(update(4, "/pair next-code", sender=42, chat=52)),
            updates(update(5, "status"), update(6, "pause", sender=42, chat=41),
                    update(7, "status", sender=42, chat=52)),
            conflict(),
        ]
        consumed = AsyncMock()
        async with httpx.MockTransport(lambda _: batches.pop(0)) as transport:
            api = TelegramAPI(TOKEN, transport)
            with patch("doctorim_booker.telegram.secrets.token_urlsafe", return_value="next-code"):
                await pair(api, show=lambda _: None, **self.options)
            with self.assertRaisesRegex(TelegramError, "already active"):
                await listen(api, consumed, **self.options)

        saved = load_pairing(self.path, "123")
        self.assertEqual((saved.account_id, saved.chat_id), (primary.account_id, primary.chat_id))
        self.assertEqual(saved.additional_users, (PairedUser(42, 52),))
        self.assertEqual(saved.last_update_id, 7)
        self.assertEqual([call.args[0].account_id for call in consumed.await_args_list], [41, 42])

    async def test_pairing_and_listener_share_one_lock(self):
        await self.pair_fake()
        polling = asyncio.Event()

        async def fake(_request):
            polling.set()
            await asyncio.Event().wait()

        async with httpx.MockTransport(fake) as transport:
            api = TelegramAPI(TOKEN, transport)
            listener = asyncio.create_task(listen(api, AsyncMock(), **self.options))
            try:
                await asyncio.wait_for(polling.wait(), 1)
                with self.assertRaisesRegex(TelegramError, "polling lock"):
                    await pair(api, **self.options)
            finally:
                listener.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await listener

    async def test_transport_retries_are_bounded_and_errors_omit_secrets(self):
        calls = 0

        def fake(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ReadError(f"private request {TOKEN}", request=request)
            return httpx.Response(503)

        async with httpx.MockTransport(fake) as transport:
            with patch("doctorim_booker.telegram.asyncio.sleep", new_callable=AsyncMock) as sleep:
                with self.assertRaisesRegex(TelegramError, "^Telegram polling failed") as error:
                    await TelegramAPI(TOKEN, transport).get_updates(None)
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertEqual(calls, 4)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [1, 2, 4])

    async def test_api_uses_transport_without_httpx_request_logging(self):
        class HTTPXLogger(logging.Handler):
            def emit(self, record):
                self.records.append(record.getMessage())

        logger = logging.getLogger("httpx")
        handler = HTTPXLogger()
        handler.records = []
        previous_level = logger.level
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        try:
            async with httpx.MockTransport(lambda _: updates()) as transport:
                self.assertEqual(await TelegramAPI(TOKEN, transport).get_updates(None), [])
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)
        self.assertNotIn(TOKEN, "\n".join(handler.records))
