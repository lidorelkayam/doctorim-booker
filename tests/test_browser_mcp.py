import sys
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from doctorim_booker.mcp_servers.browser import BOOKING_URL, BrowserSession, create_server


class FakeLocator:
    def __init__(self, page, *names):
        self.page = page
        self.names = names

    def locator(self, selector):
        return self.page.locator(selector)

    def get_by_role(self, role, *, name, exact):
        return self.page.get_by_role(role, name=name, exact=exact)

    def get_by_text(self, name, *, exact):
        return FakeLocator(self.page, name)

    def or_(self, other):
        return FakeLocator(self.page, *self.names, *other.names)

    def filter(self, *, visible):
        return self

    @property
    def first(self):
        return self

    async def is_visible(self):
        return any(name in self.page.visible for name in self.names)

    async def is_enabled(self):
        return await self.is_visible()

    async def wait_for(self, *, timeout, state="visible"):
        if await self.is_visible() != (state == "visible"):
            raise BrowserTimeout("fake timeout")

    async def click(self, *, timeout):
        await self.wait_for(timeout=timeout)
        (name,) = self.names
        self.page.clicks.append(name)
        self.page.visible = self.page.transitions[name]


class FakePage:
    def __init__(self, initial=None, *, result="#question_NoFreeAppoints"):
        self.url = "about:blank"
        self.initial = {"קביעת תור"} if initial is None else initial
        self.visible = set()
        self.clicks = []
        self.transitions = {
            "קביעת תור": {"קופת חולים מכבי"},
            "קופת חולים מכבי": {"#question_ZakautMessageBlock", "להמשך"},
            "להמשך": {"#question_Age", "מתחת לגיל 18"},
            "מתחת לגיל 18": {"תור רגיל"},
            "תור רגיל": {result},
        }

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_role(self, role, *, name, exact):
        return FakeLocator(self, name)

    async def goto(self, url, *, wait_until, timeout):
        if url != BOOKING_URL:
            raise AssertionError("unexpected URL")
        self.url = url
        self.visible = self.initial


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_slots_requires_the_full_route(self):
        page = FakePage()
        result = await BrowserSession(page).check_availability()
        self.assertEqual(result.status, "no_slots")
        self.assertEqual(page.clicks, list(page.transitions))

    async def test_signed_out_stays_available_for_manual_login(self):
        page = FakePage({"שלחו לי קוד לנייד"})
        session = BrowserSession(page)
        self.assertEqual((await session.check_availability()).status, "login_required")
        page.visible = {"input.JS-otp-code-field"}
        self.assertEqual((await session.check_availability()).status, "unknown_screen")
        self.assertEqual(page.visible, {"input.JS-otp-code-field"})
        self.assertEqual(page.clicks, [])

    async def test_unknown_pages_remain_unknown(self):
        for page in (FakePage(set()), FakePage(result="unverified slot")):
            with self.subTest(initial=page.initial):
                self.assertEqual(
                    (await BrowserSession(page).check_availability()).status, "unknown_screen"
                )

    async def test_blocking_eligibility_notice_is_preserved(self):
        page = FakePage()
        page.transitions["קופת חולים מכבי"] = {"#question_ZakautMessageBlock"}
        result = await BrowserSession(page).check_availability()
        self.assertEqual(result.status, "unknown_screen")
        self.assertEqual(result.evidence, "eligibility_notice")
        self.assertEqual(page.clicks, ["קביעת תור", "קופת חולים מכבי"])

    async def test_browser_error_omits_raw_details(self):
        class BrokenPage(FakePage):
            async def goto(self, *args, **kwargs):
                raise BrowserError("private browser details")

        result = await BrowserSession(BrokenPage()).check_availability()
        self.assertEqual(result.status, "error")
        self.assertNotIn("private browser details", result.model_dump_json())

    async def test_stdio_client_lists_and_calls_on_the_same_session(self):
        params = StdioServerParameters(
            command=sys.executable, args=[str(Path(__file__).resolve())]
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(
                reader, writer, read_timeout_seconds=timedelta(seconds=10)
            ) as client:
                await client.initialize()
                listed = await client.list_tools()
                self.assertEqual(
                    [tool.name for tool in listed.tools],
                    ["check_availability", "prepare_login", "verify_login"],
                )
                first = await client.call_tool("check_availability", {})
                second = await client.call_tool("check_availability", {})
        self.assertFalse(first.isError)
        self.assertFalse(second.isError)
        self.assertEqual(first.structuredContent["status"], "no_slots")
        self.assertEqual(first.structuredContent, second.structuredContent)


if __name__ == "__main__":
    @asynccontextmanager
    async def fake_session():
        yield BrowserSession(FakePage())

    create_server(fake_session).run(transport="stdio")
