"""The agent loop: model + tools + loop, with the controls from the spec.

This module never imports a provider SDK. It talks to the model only through
the LLMClient protocol, and to the data only through tools.execute_tool.
"""

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from llm import LLMClient, LLMError, Message, ToolCall
from prompts import build_system_prompt
from schemas import DataProfile, Transaction
from tools import execute_tool, tool_error, tool_specs

Mode = Literal["advisor", "autonomous"]
StopReason = Literal["final", "max_steps", "repeated_call", "error"]

# Spec defaults (SPEC-DETAILS.md section 1).
TOOL_LIMITS: dict[Mode, int] = {"advisor": 8, "autonomous": 12}
HISTORY_TURNS = 20

MAX_STEPS_MESSAGE = (
    "הגעתי למגבלת הפעלות הכלים ({limit}) לבקשה הזו ועצרתי. "
    "הספקתי להפעיל: {done}. נסו לשאול שאלה ממוקדת יותר."
)
REPEATED_MESSAGE = (
    "עצרתי כי המודל ביקש שוב ושוב את אותה פעולה בדיוק. "
    "נסו לנסח את השאלה אחרת."
)
ERROR_MESSAGE = "לא הצלחתי לקבל תשובה מהמודל כרגע. נסו שוב בעוד רגע. ({detail})"
EMPTY_MESSAGE = "המודל לא החזיר תשובה. נסו לנסח את השאלה מחדש."


@dataclass
class Session:
    """Everything one conversation needs. There is no global state.

    history is kept between turns in advisor mode. In autonomous mode each task
    should get a fresh Session.
    """

    llm: LLMClient
    transactions: Sequence[Transaction]
    profile: DataProfile
    mode: Mode = "advisor"
    history: list[Message] = field(default_factory=list)


@dataclass(frozen=True)
class ToolCallRecord:
    """One tool request and what happened to it."""

    name: str
    args: dict[str, Any]
    success: bool
    duration_ms: int
    executed: bool = True


@dataclass
class AgentResult:
    """What run_agent returns. main.py, or a web server later, only reads this."""

    answer: str
    tool_calls: list[ToolCallRecord]
    steps: int
    stopped_reason: StopReason
    warnings: list[str] = field(default_factory=list)


class _Stop(Exception):
    """Ends the loop early with a reason and a user-facing message."""

    def __init__(self, reason: StopReason, message: str) -> None:
        self.reason = reason
        self.message = message
        super().__init__(message)


def run_agent(user_message: str, session: Session) -> AgentResult:
    """Answer one user message. The single entry point of the agent.

    The loop: send history + tool declarations, run every tool the model asks
    for, send all results back, and repeat until the model answers in text or
    a control stops it. This function does not raise for model or tool errors.
    """
    session.history[:] = trim_history(session.history, HISTORY_TURNS - 1)
    turn_start = len(session.history)
    session.history.append(Message(role="user", content=user_message))

    limit = TOOL_LIMITS[session.mode]
    system_prompt = build_system_prompt(session.profile)
    specs = tool_specs()
    records: list[ToolCallRecord] = []
    seen: dict[str, int] = {}
    steps = 0

    try:
        while True:
            steps += 1
            response = session.llm.generate(session.history, specs, system_prompt)
            if not response.tool_calls:
                answer = response.text or EMPTY_MESSAGE
                session.history.append(
                    Message(role="assistant", content=answer, raw=response.raw)
                )
                return AgentResult(answer, records, steps, "final")
            # The model turn that requested tools is stored unchanged (raw),
            # followed by one result per request, in the same order.
            session.history.append(
                Message(role="assistant", content=response.text, raw=response.raw)
            )
            _run_batch(response.tool_calls, session, records, seen, limit)
    except LLMError as exc:
        # Drop the unfinished turn so the next question starts from clean history.
        del session.history[turn_start:]
        return AgentResult(ERROR_MESSAGE.format(detail=exc), records, steps, "error")
    except _Stop as stop:
        session.history.append(Message(role="assistant", content=stop.message))
        return AgentResult(stop.message, records, steps, stop.reason)


def _run_batch(
    calls: list[ToolCall],
    session: Session,
    records: list[ToolCallRecord],
    seen: dict[str, int],
    limit: int,
) -> None:
    """Answer every call in one model turn, then raise _Stop if a control fired.

    Every request gets a result, even when we stop, so the history stays valid.
    """
    stop: _Stop | None = None
    for call in calls:
        key = _call_key(call)
        seen[key] = seen.get(key, 0) + 1
        executed_count = sum(record.executed for record in records)

        if seen[key] >= 3:
            result = tool_error("REPEATED_CALL", "הבקשה הזו כבר נשלחה. העצירה בוצעה.")
            stop = stop or _Stop("repeated_call", REPEATED_MESSAGE)
            records.append(ToolCallRecord(call.name, call.args, False, 0, executed=False))
        elif seen[key] == 2:
            result = tool_error(
                "REPEATED_CALL",
                "כבר הפעלת את הכלי הזה עם אותם פרמטרים. השתמש בתוצאה הקודמת.",
            )
            records.append(ToolCallRecord(call.name, call.args, False, 0, executed=False))
        elif executed_count >= limit:
            result = tool_error("LIMIT_REACHED", "הגעת למגבלת הפעלות הכלים.")
            stop = stop or _Stop("max_steps", _max_steps_message(records, limit))
            records.append(ToolCallRecord(call.name, call.args, False, 0, executed=False))
        else:
            started = time.perf_counter()
            result = execute_tool(call.name, call.args, session.transactions)
            duration_ms = int((time.perf_counter() - started) * 1000)
            records.append(
                ToolCallRecord(call.name, call.args, bool(result.get("success")), duration_ms)
            )

        session.history.append(
            Message(
                role="tool",
                content=json.dumps(result, ensure_ascii=False),
                tool_call_id=call.id or None,
                tool_name=call.name,
            )
        )
    # Using exactly `limit` tools is allowed: the model still gets to answer.
    # We stop only when it asks for one more execution than the limit.
    if stop is not None:
        raise stop


def _max_steps_message(records: list[ToolCallRecord], limit: int) -> str:
    done = sorted({record.name for record in records if record.executed}) or ["אף כלי"]
    return MAX_STEPS_MESSAGE.format(limit=limit, done=", ".join(done))


def _call_key(call: ToolCall) -> str:
    """Same name + same arguments = same call, whatever the argument order."""
    return f"{call.name}:{json.dumps(call.args, sort_keys=True, ensure_ascii=False, default=str)}"


def trim_history(history: list[Message], max_turns: int) -> list[Message]:
    """Keep only the last max_turns whole turns.

    A turn starts at a user message and includes every model, tool request and
    tool result after it. Cutting only at turn starts means a tool request is
    never separated from its result.
    """
    if max_turns <= 0:
        return []
    starts = [index for index, message in enumerate(history) if message.role == "user"]
    if len(starts) <= max_turns:
        return list(history)
    return list(history[starts[-max_turns]:])
