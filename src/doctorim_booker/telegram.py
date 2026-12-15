"""Telegram pairing, authorized inbound messages, and notifications."""

import asyncio
import fcntl
import json
import os
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager, suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel

from .config import ConfigError, load_settings


PAIRING_FILE = Path(".telegram-pairing.json")
PAIRING_SECONDS = 300
POLL_SECONDS = 25
MAX_ATTEMPTS = 4
MAX_RETRY_DELAY = 8


class TelegramError(RuntimeError):
    """An error safe to display without printing a request URL or update."""


class TelegramAPI:
    def __init__(self, token: str, transport: httpx.AsyncBaseTransport) -> None:
        if not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
            raise TelegramError("TELEGRAM_BOT_TOKEN has an invalid format.")
        self.bot_id = token.partition(":")[0]
        self._token = token
        self._transport = transport

    async def request(self, method: str, data: dict, *, timeout: float) -> dict:
        request = httpx.Request(
            "POST",
            f"https://api.telegram.org/bot{self._token}/{method}",
            json=data,
            extensions={"timeout": httpx.Timeout(timeout, connect=5).as_dict()},
        )
        # Use the transport directly to keep the token-bearing URL out of HTTPX request logs.
        response = await self._transport.handle_async_request(request)
        try:
            if response.status_code >= 500:
                return {"error_code": response.status_code}
            await response.aread()
            result = response.json()
            if isinstance(result, dict):
                return result
            raise ValueError
        finally:
            await response.aclose()

    async def get_updates(self, offset: int | None) -> list[dict]:
        data = {"timeout": POLL_SECONDS, "allowed_updates": ["message"]}
        if offset is not None:
            data["offset"] = offset

        for attempt in range(MAX_ATTEMPTS):
            retry_delay = 2**attempt
            try:
                response = await self.request("getUpdates", data, timeout=POLL_SECONDS + 5)
            except httpx.TransportError:
                response = {}
            except ValueError:
                raise TelegramError("Telegram returned an invalid response.") from None
            if response.get("ok") is True and isinstance(response.get("result"), list):
                return response["result"]

            code = response.get("error_code")
            if code == 409:
                raise TelegramError("Telegram polling is already active or the bot has a webhook.")
            if code == 429:
                parameters = response.get("parameters")
                retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
                if type(retry_after) is int and retry_after > 0:
                    retry_delay = retry_after
            elif response and (type(code) is not int or code < 500):
                raise TelegramError("Telegram rejected getUpdates. Check the bot token.")

            if attempt == MAX_ATTEMPTS - 1 or retry_delay > MAX_RETRY_DELAY:
                break
            await asyncio.sleep(retry_delay)

        raise TelegramError("Telegram polling failed after bounded retries.")


@dataclass(frozen=True)
class PairedUser:
    account_id: int
    chat_id: int


@dataclass(frozen=True)
class Pairing:
    bot_id: str
    account_id: int
    chat_id: int
    last_update_id: int
    recorded_at: float
    additional_users: tuple[PairedUser, ...] = ()

    @property
    def users(self) -> tuple[PairedUser, ...]:
        return (PairedUser(self.account_id, self.chat_id), *self.additional_users)

    @property
    def offset(self) -> int | None:
        # Telegram retains updates for at most 24 hours and can reset IDs after a week.
        return self.last_update_id + 1 if time() - self.recorded_at < 86400 else None


@dataclass(frozen=True)
class InboundMessage:
    update_id: int
    account_id: int
    chat_id: int
    message_id: int
    text: str = field(repr=False)
    reply_to_message_id: int | None = None


def load_pairing(path: Path, bot_id: str | None) -> Pairing:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        additional_users = data.pop("additional_users", [])
        if not isinstance(additional_users, list):
            raise ValueError
        state = Pairing(**data, additional_users=tuple(PairedUser(**user) for user in additional_users))
        account_ids = [user.account_id for user in state.users]
        chat_ids = [user.chat_id for user in state.users]
        if (
            not isinstance(state.bot_id, str)
            or (bot_id is not None and state.bot_id != bot_id)
            or any(type(value) is not int or value <= 0 for value in (*account_ids, *chat_ids, state.last_update_id))
            or len(set(account_ids)) != len(account_ids)
            or len(set(chat_ids)) != len(chat_ids)
            or type(state.recorded_at) not in (int, float)
        ):
            raise ValueError
    except (OSError, TypeError, ValueError):
        raise TelegramError("Run doctorim-booker --pair-telegram to pair this bot.") from None
    return state


def save_pairing(path: Path, state: Pairing) -> None:
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=path.name + ".", delete=False) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(asdict(state), temporary)
        temporary_path.replace(path)
    except OSError:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)
        raise TelegramError("Could not save the local Telegram pairing file.") from None


@contextmanager
def poll_lock(bot_id: str, lock_dir: Path | None) -> Iterator[None]:
    directory = lock_dir if lock_dir is not None else Path.home() / ".cache" / "doctorim-booker"
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle = (directory / f"telegram-{bot_id}.lock").open("a")
    except OSError:
        raise TelegramError("Could not open the local Telegram polling lock.") from None
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise TelegramError("Could not acquire the Telegram polling lock. Check for another poller.") from None
        yield


def _update_id(update: object) -> int:
    value = update.get("update_id") if isinstance(update, dict) else None
    return value if type(value) is int and value > 0 else 0


def _private_message(update: dict, update_id: int) -> InboundMessage | None:
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat = message.get("chat")
    sender = message.get("from")
    if not isinstance(chat, dict) or chat.get("type") != "private" or not isinstance(sender, dict):
        return None
    account_id, chat_id, message_id = sender.get("id"), chat.get("id"), message.get("message_id")
    text = message.get("text")
    if sender.get("is_bot") or not isinstance(text, str):
        return None
    if any(type(value) is not int or value <= 0 for value in (account_id, chat_id, message_id)):
        return None
    reply = message.get("reply_to_message")
    reply_id = reply.get("message_id") if isinstance(reply, dict) else None
    return InboundMessage(update_id, account_id, chat_id, message_id, text,
                          reply_id if type(reply_id) is int else None)


async def _updates(api: TelegramAPI, offset: int | None) -> AsyncIterator[tuple[int, InboundMessage | None]]:
    while True:
        for update in sorted(await api.get_updates(offset), key=_update_id):
            update_id = _update_id(update)
            if not update_id or (offset is not None and update_id < offset):
                continue
            offset = update_id + 1
            yield update_id, _private_message(update, update_id)


async def pair(
    api: TelegramAPI, *, path: Path = PAIRING_FILE, lock_dir: Path | None = None,
    show: Callable[[str], None] = print, lifetime: float = PAIRING_SECONDS,
) -> Pairing:
    with poll_lock(api.bot_id, lock_dir):
        existing = load_pairing(path, None) if path.exists() else None
        if existing is not None and existing.bot_id != api.bot_id:
            existing = None
        code = secrets.token_urlsafe(12)
        expected = f"/pair {code}"
        show(f"Send {expected} in a private chat with your bot within {lifetime:g} seconds.")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + lifetime
        try:
            async with asyncio.timeout_at(deadline):
                async for update_id, message in _updates(api, existing.offset if existing else None):
                    if loop.time() >= deadline:
                        break
                    if message and secrets.compare_digest(message.text.encode(), expected.encode()):
                        user = PairedUser(message.account_id, message.chat_id)
                        if existing is None:
                            state = Pairing(api.bot_id, user.account_id, user.chat_id, update_id, time())
                        else:
                            additional_users = existing.additional_users
                            if user not in existing.users:
                                if any(u.account_id == user.account_id or u.chat_id == user.chat_id for u in existing.users):
                                    raise TelegramError("The account or chat already belongs to another pairing.")
                                additional_users = (*additional_users, user)
                            state = replace(existing, last_update_id=update_id, recorded_at=time(),
                                            additional_users=additional_users)
                        save_pairing(path, state)
                        return state
        except TimeoutError:
            pass
    raise TelegramError("Telegram pairing code expired. Start pairing again.")


async def listen(
    api: TelegramAPI, consume: Callable[[InboundMessage], Awaitable[None]], *,
    path: Path = PAIRING_FILE, lock_dir: Path | None = None,
) -> None:
    with poll_lock(api.bot_id, lock_dir):
        state = load_pairing(path, api.bot_id)
        users = frozenset(state.users)
        async for update_id, message in _updates(api, state.offset):
            if not message or PairedUser(message.account_id, message.chat_id) not in users:
                continue
            if message.text.split(maxsplit=1)[:1] == ["/pair"]:
                continue
            await consume(message)
            state = replace(state, last_update_id=update_id, recorded_at=time())
            save_pairing(path, state)


async def pair_telegram(token: str) -> None:
    async with httpx.AsyncHTTPTransport() as transport:
        await pair(TelegramAPI(token, transport))
    print("Telegram private chat paired.")


class NotificationResult(BaseModel):
    message_id: int


async def send_notification(
    api: TelegramAPI, text: str, *, path: Path = PAIRING_FILE, force_reply: bool = False, chat_id: int | None = None,
) -> NotificationResult:
    if not text.strip() or len(text) > 4096:
        raise TelegramError("Telegram notification text must contain 1 to 4096 characters.")
    pairing = load_pairing(path, api.bot_id)
    destination = pairing.chat_id if chat_id is None else chat_id
    if type(destination) is not int or destination not in {user.chat_id for user in pairing.users}:
        raise TelegramError("Telegram notification destination is not paired.")
    payload = {"chat_id": destination, "text": text}
    if force_reply:
        payload["reply_markup"] = {"force_reply": True, "input_field_placeholder": "Enter the six-digit SMS code"}
    try:
        response = await api.request("sendMessage", payload, timeout=15)
    except httpx.TransportError:
        raise TelegramError("Telegram could not confirm delivery of the notification.") from None
    except ValueError:
        raise TelegramError("Telegram returned an invalid sendMessage response.") from None

    if response.get("ok") is not True:
        raise TelegramError("Telegram rejected the notification. Check that the paired chat can receive messages.")
    message = response.get("result")
    message_id = message.get("message_id") if isinstance(message, dict) else None
    if type(message_id) is not int or message_id <= 0:
        raise TelegramError("Telegram did not return a valid notification message ID.")
    return NotificationResult(message_id=message_id)


def create_notification_server(
    transport_factory: Callable[[], AbstractAsyncContextManager[httpx.AsyncBaseTransport]],
    token: str, *, path: Path = PAIRING_FILE,
) -> FastMCP:
    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[TelegramAPI]:
        async with transport_factory() as transport:
            yield TelegramAPI(token, transport)

    server = FastMCP("Doctorim Telegram Notifications", lifespan=lifespan)

    @server.tool()
    async def notify(text: str, ctx: Context, force_reply: bool = False, chat_id: int | None = None) -> NotificationResult:
        """Send a plain-text message to the paired Telegram chat and return its message ID."""
        api: TelegramAPI = ctx.request_context.lifespan_context
        try:
            return await send_notification(api, text, path=path, force_reply=force_reply, chat_id=chat_id)
        except TelegramError as error:
            raise ToolError(str(error)) from None

    return server


async def send_test_notification(token: str) -> NotificationResult:
    async with httpx.AsyncHTTPTransport() as transport:
        return await send_notification(
            TelegramAPI(token, transport), "Doctorim Booker Telegram test notification.",
        )


def notification_main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Serve Telegram notifications over MCP stdio")
    parser.parse_args()
    try:
        settings = load_settings()
    except ConfigError as error:
        parser.error(str(error))
    if not settings.telegram_bot_token:
        parser.error("Set DOCTORIM_TELEGRAM_ENABLED=true and TELEGRAM_BOT_TOKEN in .env.")
    create_notification_server(httpx.AsyncHTTPTransport, settings.telegram_bot_token).run(
        transport="stdio"
    )


if __name__ == "__main__":
    notification_main()
