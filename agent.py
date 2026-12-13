"""The agent loop: model + tools + loop, with the controls from the spec.

This module never imports a provider SDK. It talks to the model only through
the LLMClient protocol, and to the data only through tools.execute_tool.
"""

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from llm import LLMClient, LLMError, LLMResponse, Message, ToolCall, ToolSpec
from number_check import find_problems
from prompts import build_system_prompt
from schemas import DataProfile, Transaction
from skills import LOAD_SKILL, allowed_tools, load_skill, load_skill_tool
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
CORRECTION_PROMPT = (
    "Your answer contains numbers that do not appear in the tool results, or are attached "
    "to the wrong category, month, kind (income/expenses) or direction: {numbers}. Rewrite the same answer, in Hebrew, using only numbers "
    "exactly as the tools returned them. Do not calculate anything. Keep the same structure."
)
NUMBER_WARNING = "חלק מהמספרים בתשובה לא אומתו מול תוצאות הכלים: {numbers}"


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
    # False for a task that brings its own checklist (the report): every tool is
    # offered, and there is no load_skill.
    use_skills: bool = True


@dataclass(frozen=True)
class ToolCallRecord:
    """One tool request and what happened to it. summary is a short line for --verbose."""

    name: str
    args: dict[str, Any]
    success: bool
    duration_ms: int
    executed: bool = True
    summary: str = ""


@dataclass
class AgentResult:
    """What run_agent returns. main.py, or a web server later, only reads this."""

    answer: str
    tool_calls: list[ToolCallRecord]
    steps: int
    stopped_reason: StopReason
    warnings: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)  # the model that answered each step


@dataclass
class _TurnState:
    """Bookkeeping for one user message. It is not stored on the Session,
    so a loaded skill does not leak into the next question."""

    limit: int
    use_skills: bool = True
    records: list[ToolCallRecord] = field(default_factory=list)
    seen: dict[str, int] = field(default_factory=dict)
    active_skill: str | None = None
    models: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def executed(self) -> int:
        return sum(record.executed for record in self.records)

    def specs(self) -> list[ToolSpec]:
        """Tools offered now: all of them, or the active skill's tools plus the core ones."""
        if not self.use_skills:
            return tool_specs()
        return [*tool_specs(allowed_tools(self.active_skill)), load_skill_tool()]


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

    state = _TurnState(limit=TOOL_LIMITS[session.mode], use_skills=session.use_skills)
    system_prompt = build_system_prompt(session.profile, include_skills=session.use_skills)
    steps = 0

    def finish(answer: str, reason: StopReason) -> AgentResult:
        return AgentResult(answer, state.records, steps, reason, models=state.models)

    try:
        while True:
            steps += 1
            response = session.llm.generate(session.history, state.specs(), system_prompt)
            if response.model:
                state.models.append(response.model)
            if not response.tool_calls:
                response = _verify_numbers(response, session, state, system_prompt, turn_start)
                answer = response.text or EMPTY_MESSAGE
                session.history.append(
                    Message(role="assistant", content=answer, raw=response.raw)
                )
                result = finish(answer, "final")
                result.warnings.extend(state.warnings)
                return result
            # The model turn that requested tools is stored unchanged (raw),
            # followed by one result per request, in the same order.
            session.history.append(
                Message(role="assistant", content=response.text, raw=response.raw)
            )
            _run_batch(response.tool_calls, session, state)
    except LLMError as exc:
        # Drop the unfinished turn so the next question starts from clean history.
        del session.history[turn_start:]
        return finish(ERROR_MESSAGE.format(detail=exc), "error")
    except _Stop as stop:
        session.history.append(Message(role="assistant", content=stop.message))
        return finish(stop.message, stop.reason)


def _run_batch(calls: list[ToolCall], session: Session, state: _TurnState) -> None:
    """Answer every call in one model turn, then raise _Stop if a control fired.

    Every request gets a result, even when we stop, so the history stays valid.
    """
    stop: _Stop | None = None
    for call in calls:
        key = _call_key(call)
        # Loading a skill again is a legitimate switch back, not a loop.
        # The tool limit below still guarantees the loop ends.
        if call.name != LOAD_SKILL:
            state.seen[key] = state.seen.get(key, 0) + 1

        if state.seen.get(key, 0) >= 3:
            outcome = _blocked(call, state, "REPEATED_CALL", "הבקשה הזו כבר נשלחה. העצירה בוצעה.")
            stop = stop or _Stop("repeated_call", REPEATED_MESSAGE)
        elif state.seen.get(key, 0) == 2:
            outcome = _blocked(
                call,
                state,
                "REPEATED_CALL",
                "כבר הפעלת את הכלי הזה עם אותם פרמטרים. השתמש בתוצאה הקודמת.",
            )
        elif state.executed >= state.limit:
            outcome = _blocked(call, state, "LIMIT_REACHED", "הגעת למגבלת הפעלות הכלים.")
            stop = stop or _Stop("max_steps", _max_steps_message(state.records, state.limit))
        else:
            started = time.perf_counter()
            outcome = _execute(call, session, state)
            duration_ms = int((time.perf_counter() - started) * 1000)
            state.records.append(
                ToolCallRecord(
                    call.name,
                    call.args,
                    bool(outcome.get("success")),
                    duration_ms,
                    summary=summarize(outcome),
                )
            )

        session.history.append(
            Message(
                role="tool",
                content=json.dumps(outcome, ensure_ascii=False),
                tool_call_id=call.id or None,
                tool_name=call.name,
            )
        )
    # Using exactly `limit` tools is allowed: the model still gets to answer.
    # We stop only when it asks for one more execution than the limit.
    if stop is not None:
        raise stop


def _verify_numbers(
    response: LLMResponse,
    session: Session,
    state: _TurnState,
    system_prompt: str,
    turn_start: int,
) -> LLMResponse:
    """Number check after the final answer: one correction round, then a warning.

    Allowed numbers come from this turn's tool results and the data profile.
    The correction request is sent once and is not stored in the history.
    """
    answer = response.text or ""
    tool_results = [
        m.content or "" for m in session.history[turn_start:] if m.role == "tool"
    ]
    profile_text = session.profile.to_hebrew()
    question = session.history[turn_start].content or ""
    problems = find_problems(answer, tool_results, profile_text, question)
    if not problems:
        return response
    # The model must see the answer it is asked to fix.
    draft = Message(role="assistant", content=answer, raw=response.raw)
    correction = Message(role="user", content=CORRECTION_PROMPT.format(numbers=", ".join(problems)))
    try:
        corrected = session.llm.generate([*session.history, draft, correction], [], system_prompt)
    except LLMError:
        corrected = None
    if corrected is not None and corrected.model:
        state.models.append(corrected.model)
    if corrected is not None and corrected.text and not corrected.tool_calls:
        remaining = find_problems(corrected.text, tool_results, profile_text, question)
        if not remaining:
            return corrected
        if len(remaining) < len(problems):
            response, problems = corrected, remaining
    state.warnings.append(NUMBER_WARNING.format(numbers=", ".join(problems)))
    return response


def _blocked(call: ToolCall, state: _TurnState, code: str, message: str) -> dict[str, Any]:
    """A call the loop refused to run. It is recorded but not counted as executed."""
    state.records.append(
        ToolCallRecord(call.name, call.args, False, 0, executed=False, summary=code)
    )
    return tool_error(code, message)


def _execute(call: ToolCall, session: Session, state: _TurnState) -> dict[str, Any]:
    """Run load_skill, or a data tool that the active skill allows."""
    if call.name == LOAD_SKILL:
        if not state.use_skills:
            return tool_error("UNKNOWN_TOOL", "במשימה הזו אין Skills. כל הכלים כבר זמינים.")
        outcome = load_skill(call.args)
        if outcome.get("success"):
            state.active_skill = outcome["data"]["name"]
        return outcome
    allowed = allowed_tools(state.active_skill)
    if allowed is not None and call.name not in allowed:
        return tool_error(
            "UNKNOWN_TOOL",
            f"הכלי '{call.name}' לא זמין ב-skill הנוכחי ({state.active_skill}). "
            f"הכלים הזמינים: {', '.join(allowed)}. אפשר לטעון skill אחר.",
        )
    return execute_tool(call.name, call.args, session.transactions)


def summarize(outcome: dict[str, Any], width: int = 120) -> str:
    """One short line about a tool result, for --verbose. Lists are shown as counts."""
    if not outcome.get("success"):
        error = outcome.get("error", {})
        return f"שגיאה {error.get('code', '')}: {error.get('message', '')}"[:width]
    parts: list[str] = []
    for key, value in (outcome.get("data") or {}).items():
        if isinstance(value, list):
            parts.append(f"{key}: {len(value)}")
        elif isinstance(value, dict) or key in ("instructions", "description", "reason", "rule"):
            continue
        else:
            parts.append(f"{key}={value}")
    if (outcome.get("metadata") or {}).get("truncated"):
        parts.append("truncated")
    return ", ".join(parts)[:width]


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
