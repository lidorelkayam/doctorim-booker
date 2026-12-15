import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from time import time
from unittest.mock import patch

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from doctorim_booker.main import main
from doctorim_booker.telegram import (
    PairedUser,
    Pairing,
    TelegramAPI,
    TelegramError,
    create_notification_server,
    load_pairing,
    save_pairing,
    send_notification,
)


TOKEN = "123:fake-bot-token"
CHAT_ID = 41
MESSAGE_ID = 567


def write_pairing(path):
    save_pairing(path, Pairing("123", CHAT_ID, CHAT_ID, 3, time()))


def fake_send(request):
    assert request.method == "POST"
    assert request.url.path == f"/bot{TOKEN}/sendMessage"
    body = json.loads(request.content)
    assert body["chat_id"] == CHAT_ID
    assert isinstance(body["text"], str) and body["text"]
    if body["text"] == "Doctorim sent an SMS.":
        assert body.pop("reply_markup") == {
            "force_reply": True, "input_field_placeholder": "Enter the six-digit SMS code",
        }
    assert set(body) == {"chat_id", "text"}
    return httpx.Response(200, json={"ok": True, "result": {"message_id": MESSAGE_ID}})


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_returns_telegram_id_and_uses_only_the_paired_chat(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairing.json"
            write_pairing(path)
            params = StdioServerParameters(
                command=sys.executable, args=[str(Path(__file__).resolve()), str(path)]
            )
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(
                    reader, writer, read_timeout_seconds=timedelta(seconds=10)
                ) as client:
                    await client.initialize()
                    listed = await client.list_tools()
                    self.assertEqual([tool.name for tool in listed.tools], ["notify"])
                    self.assertEqual(set(listed.tools[0].inputSchema["properties"]), {"text", "force_reply", "chat_id"})
                    result = await client.call_tool("notify", {"text": "Example availability notice"})
                    self.assertFalse(result.isError)
                    self.assertEqual(result.structuredContent, {"message_id": MESSAGE_ID})
                    prompt = await client.call_tool("notify", {"text": "Doctorim sent an SMS.", "force_reply": True})
                    self.assertFalse(prompt.isError)
                    self.assertEqual(prompt.structuredContent, {"message_id": MESSAGE_ID})

    async def test_transport_failure_does_not_retry_or_expose_request(self):
        calls = 0

        def fail(request):
            nonlocal calls
            calls += 1
            raise httpx.ReadError(TOKEN, request=request)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairing.json"
            write_pairing(path)
            async with httpx.MockTransport(fail) as transport:
                with self.assertRaisesRegex(TelegramError, "^Telegram could not confirm") as error:
                    await send_notification(TelegramAPI(TOKEN, transport), "test", path=path)
        self.assertEqual(calls, 1)
        self.assertNotIn(TOKEN, str(error.exception))

    async def test_notification_can_target_only_a_paired_chat(self):
        destinations = []

        def fake(request):
            destinations.append(json.loads(request.content)["chat_id"])
            return httpx.Response(200, json={"ok": True, "result": {"message_id": MESSAGE_ID}})

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairing.json"
            save_pairing(path, Pairing("123", CHAT_ID, CHAT_ID, 3, time(), (PairedUser(42, 52),)))
            async with httpx.MockTransport(fake) as transport:
                api = TelegramAPI(TOKEN, transport)
                await send_notification(api, "Status", chat_id=52, path=path)
                with self.assertRaisesRegex(TelegramError, "destination is not paired"):
                    await send_notification(api, "Status", chat_id=99, path=path)
        self.assertEqual(destinations, [52])

    async def test_unpaired_bot_cannot_send(self):
        def unexpected_request(request):
            self.fail("Unpaired bot made a Telegram request")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairing.json"
            write_pairing(path)
            async with httpx.MockTransport(unexpected_request) as transport:
                with self.assertRaisesRegex(TelegramError, "--pair-telegram"):
                    await send_notification(TelegramAPI("789:other-fake", transport), "test", path=path)

    async def test_invalid_message_id_is_reported_as_error(self):
        def fake(_request):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": "567"}})

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairing.json"
            write_pairing(path)
            async with httpx.MockTransport(fake) as transport:
                with self.assertRaisesRegex(TelegramError, "valid notification message ID"):
                    await send_notification(TelegramAPI(TOKEN, transport), "test", path=path)


class NotificationCLITests(unittest.TestCase):
    def test_cli_sends_one_message_using_the_paired_chat(self):
        calls = []

        def fake(request):
            calls.append(json.loads(request.content)["text"])
            return fake_send(request)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pairing.json"
            write_pairing(path)
            output = io.StringIO()
            with (
                patch.dict(os.environ, {"DOCTORIM_TELEGRAM_ENABLED": "true", "TELEGRAM_BOT_TOKEN": TOKEN}),
                patch.object(sys, "argv", ["doctorim-booker", "--test-telegram"]),
                patch("doctorim_booker.telegram.httpx.AsyncHTTPTransport", return_value=httpx.MockTransport(fake)),
                patch("doctorim_booker.telegram.load_pairing", side_effect=lambda _, bot_id: load_pairing(path, bot_id)),
                redirect_stdout(output),
            ):
                self.assertEqual(main(), 0)

        self.assertEqual(calls, ["Doctorim Booker Telegram test notification."])
        self.assertIn(f"Message ID {MESSAGE_ID}", output.getvalue())


if __name__ == "__main__":
    create_notification_server(
        lambda: httpx.MockTransport(fake_send), TOKEN, path=Path(sys.argv[1])
    ).run(transport="stdio")
