"""Classify authorized monitoring requests without granting the model control."""

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

import httpx
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ConfigDict

from .config import Settings


class Intent(StrEnum):
    STATUS = "status"
    CHECK_NOW = "check_now"
    PAUSE = "pause"
    RESUME = "resume"
    UNSUPPORTED = "unsupported"


class IntentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["status", "check_now", "pause", "resume", "unsupported"]


@dataclass(frozen=True)
class CancelCommand:
    run_id: str | None = None


_CANCEL = re.compile(r"/cancel(?:[ \t]+(?P<run_id>[A-Za-z0-9][-A-Za-z0-9_]{0,63}))?")
# Require a whole request for one supported action before calling the model.
# Extra instructions, code replies, and pasted content remain local.
_COMMANDS = {
    Intent.STATUS: re.compile(
        r"status|(?:show|give|tell) me (?:the )?(?:current |monitoring )?status|"
        r"what(?: is|'s) (?:the )?(?:current |monitoring )?status|"
        r"how is (?:the )?monitoring going|מה הסטטוס|מה מצב המעקב|הצג סטטוס"
    ),
    Intent.CHECK_NOW: re.compile(
        r"check_now|check(?: (?:for )?(?:appointments|availability|slots))?(?: right)? now|"
        r"check (?:for )?(?:appointments|availability|slots)|"
        r"check if (?:there are )?(?:any |new )?(?:appointments|slots)(?: are available)?|"
        r"(?:run|do) (?:a |an )?(?:availability )?check(?: now)?|"
        r"are there any (?:appointments|slots)(?: available)?|בדוק עכשיו|בדוק זמינות|יש תורים פנויים"
    ),
    Intent.PAUSE: re.compile(
        r"pause(?: (?:the )?(?:monitor|monitoring|scheduled checks))?|"
        r"stop (?:the )?(?:monitoring|scheduled checks)|השהה את המעקב|עצור את המעקב"
    ),
    Intent.RESUME: re.compile(
        r"resume(?: (?:the )?(?:monitor|monitoring|scheduled checks))?|"
        r"(?:resume|restart|start) (?:the )?monitoring(?: again)?|"
        r"continue (?:the )?monitoring|חדש את המעקב|המשך מעקב"
    ),
}
_POLITE_PREFIX = re.compile(r"^(?:please |(?:can|could|would) you (?:please )?|בבקשה )")
_INSTRUCTIONS = (
    "Classify one Doctorim Booker monitoring request. Use status to report monitoring "
    "state, check_now for one read-only availability check, pause to suspend scheduled "
    "checks, or resume to enable scheduled checks. Use unsupported if the request is "
    "unclear or falls outside these actions."
)


def parse_runtime_control(text: str) -> CancelCommand | None:
    """Recognize cancellation locally so the runtime can dispatch it immediately."""
    match = _CANCEL.fullmatch(text.strip())
    return CancelCommand(match["run_id"]) if match else None


def recognize_command(text: str) -> Intent:
    """Recognize one supported monitoring request locally."""
    command = _POLITE_PREFIX.sub("", text.strip().casefold().rstrip(" .!?"))
    command = command.removesuffix(", please").removesuffix(" please").removesuffix(" בבקשה")
    for intent, pattern in _COMMANDS.items():
        if pattern.fullmatch(command):
            return intent
    return Intent.UNSUPPORTED


class IntentParser:
    def __init__(self, model: Callable[[str], Awaitable[IntentDecision | None]] | None = None) -> None:
        self._model = model

    async def parse_authorized(self, text: str) -> Intent | CancelCommand:
        """Accept text only after the caller verifies the Telegram sender and chat."""
        text = text.strip()
        control = parse_runtime_control(text)
        if control is not None:
            return control

        expected = recognize_command(text)
        if expected is Intent.UNSUPPORTED or self._model is None:
            return Intent.UNSUPPORTED

        result = await self._model(text)
        if isinstance(result, IntentDecision) and result.action == expected.value:
            return expected
        return Intent.UNSUPPORTED


class LangChainIntentModel:
    def __init__(self, model: ChatOpenAI) -> None:
        self._structured_model = model.with_structured_output(
            IntentDecision, method="json_schema", strict=True, include_raw=True,
        )

    async def __call__(self, text: str) -> IntentDecision | None:
        try:
            result = await self._structured_model.ainvoke(
                [("system", _INSTRUCTIONS), ("human", text)]
            )
        except Exception:
            # Provider and LangChain invocation failures cannot authorize a command.
            return None
        raw = result["raw"]
        if (
            result["parsing_error"] is not None
            or raw.response_metadata.get("status") != "completed"
            or raw.tool_calls
            or raw.invalid_tool_calls
        ):
            return None
        blocks = [block for block in raw.content_blocks if block["type"] != "reasoning"]
        if len(blocks) != 1 or blocks[0]["type"] != "text":
            return None
        # Reject ambiguous JSON that LangChain's parser may otherwise normalize.
        try:
            payload = json.loads(blocks[0]["text"], object_pairs_hook=_unique_fields)
        except ValueError:
            return None
        decision = result["parsed"]
        if isinstance(decision, IntentDecision) and payload == decision.model_dump():
            return decision
        return None


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate response fields")
    return result


def create_intent_parser(
    settings: Settings, client: httpx.AsyncClient | None = None,
) -> IntentParser:
    if not settings.openai_enabled or not settings.openai_api_key:
        return IntentParser()
    model = ChatOpenAI(
        model=settings.model,
        api_key=settings.openai_api_key,
        http_async_client=client,
        use_responses_api=True,
        output_version="responses/v1",
        store=False,
        timeout=15,
        max_retries=0,
    )
    return IntentParser(LangChainIntentModel(model))
