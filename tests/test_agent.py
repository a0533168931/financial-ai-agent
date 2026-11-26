"""Tests for the agent loop. The model is a scripted fake: no network, no API key."""

import json
from datetime import date
from decimal import Decimal

import pytest

from agent import TOOL_LIMITS, Session, run_agent, trim_history
from llm import LLMError, LLMResponse, Message, ToolCall
from schemas import DataProfile, Transaction
from tools import TOOL_NAMES, execute_tool, tool_specs


def tx(row_id: int, amount: str, category: str, when: date) -> Transaction:
    return Transaction(
        id=row_id,
        date=when,
        description="בדיקה",
        amount=Decimal(amount),
        category=category,
        kind="expense",
    )


ROWS = [
    tx(1, "120.00", "מסעדות", date(2026, 10, 3)),
    tx(2, "80.50", "מסעדות", date(2026, 10, 9)),
    tx(3, "300.00", "סופרמרקט", date(2026, 10, 12)),
    tx(4, "999.00", "מסעדות", date(2026, 9, 5)),
]
PROFILE = DataProfile(
    start_date=date(2026, 9, 5),
    end_date=date(2026, 10, 12),
    months=["2026-09", "2026-10"],
    last_month="2026-10",
    last_month_partial=True,
    categories=["מסעדות", "סופרמרקט"],
    transaction_count=4,
    today=date(2026, 11, 26),
)


class ScriptedLLM:
    """Returns prepared responses in order and records what it was sent."""

    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self.responses = list(responses)
        self.calls: list[list[Message]] = []
        self.offers: list[list[str]] = []

    def generate(self, history, tools, system_prompt):
        self.calls.append(list(history))
        self.offers.append([spec.name for spec in tools])
        self.tools = tools
        self.system_prompt = system_prompt
        if not self.responses:
            raise AssertionError("the agent called the model more times than expected")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def ask(name: str, call_id: str = "c1", **args) -> ToolCall:
    return ToolCall(id=call_id, name=name, args=args)


def tools_response(*calls: ToolCall) -> LLMResponse:
    return LLMResponse(text=None, tool_calls=list(calls), raw=None)


def text(answer: str) -> LLMResponse:
    return LLMResponse(text=answer, tool_calls=[], raw=None)


def session_with(llm: ScriptedLLM, mode: str = "advisor") -> Session:
    return Session(llm=llm, transactions=ROWS, profile=PROFILE, mode=mode)


def tool_results(history: list[Message]) -> list[dict]:
    return [json.loads(m.content) for m in history if m.role == "tool"]


def test_tool_request_is_executed_and_result_goes_back_to_the_model() -> None:
    llm = ScriptedLLM(
        [
            tools_response(ask("spending_by_category", month="2026-10")),
            text("במסעדות באוקטובר הוצאת 200.50 ₪."),
        ]
    )
    session = session_with(llm)
    result = run_agent("כמה הוצאתי על מסעדות באוקטובר?", session)

    assert result.stopped_reason == "final"
    assert result.answer == "במסעדות באוקטובר הוצאת 200.50 ₪."
    assert result.steps == 2
    assert [(r.name, r.success) for r in result.tool_calls] == [("spending_by_category", True)]
    # The second model call saw the real tool result, calculated in code.
    sent = tool_results(llm.calls[1])
    categories = sent[0]["data"]["categories"]
    assert [c["category"] for c in categories] == ["סופרמרקט", "מסעדות"]
    restaurants = categories[1]
    assert restaurants == {
        "category": "מסעדות",
        "amount": "200.50",
        "share_percent": "40.06",
        "transaction_count": 2,
    }
    assert "תאריך היום: 2026-11-26" in llm.system_prompt
    assert [spec.name for spec in llm.tools] == [*TOOL_NAMES, "load_skill"]


def test_several_tool_calls_in_one_response_all_run_and_return_together() -> None:
    llm = ScriptedLLM(
        [
            tools_response(
                ask("spending_by_category", "a", month="2026-09"),
                ask("spending_by_category", "b", month="2026-10"),
            ),
            text("ספטמבר מול אוקטובר."),
        ]
    )
    session = session_with(llm)
    result = run_agent("השווה ספטמבר לאוקטובר", session)

    assert result.stopped_reason == "final"
    assert len(result.tool_calls) == 2
    tool_messages = [m for m in llm.calls[1] if m.role == "tool"]
    assert [m.tool_call_id for m in tool_messages] == ["a", "b"]
    totals = [json.loads(m.content)["data"]["total"] for m in tool_messages]
    assert totals == ["999.00", "500.50"]


def test_tool_error_goes_back_to_the_model_and_it_recovers() -> None:
    llm = ScriptedLLM(
        [
            tools_response(ask("spending_by_category", month="2025-01")),
            text("החודש 2025-01 לא קיים בנתונים. החודשים הזמינים: 2026-09, 2026-10."),
        ]
    )
    result = run_agent("כמה הוצאתי בינואר 2025?", session_with(llm))

    assert result.stopped_reason == "final"
    assert result.tool_calls[0].success is False
    error = tool_results(llm.calls[1])[0]
    assert error["success"] is False
    assert error["error"]["code"] == "MONTH_NOT_FOUND"
    assert error["error"]["available_months"] == ["2026-09", "2026-10"]


def test_unknown_tool_is_not_run_and_returns_an_error() -> None:
    llm = ScriptedLLM([tools_response(ask("delete_transaction", id=3)), text("אני לא יכול למחוק.")])
    result = run_agent("מחק את עסקה 3", session_with(llm))

    assert result.stopped_reason == "final"
    error = tool_results(llm.calls[1])[0]
    assert error["error"]["code"] == "UNKNOWN_TOOL"
    assert len(ROWS) == 4


def test_max_steps_stops_with_a_hebrew_message() -> None:
    limit = TOOL_LIMITS["advisor"]
    months = [f"2026-{m:02d}" for m in range(1, 13)]
    responses = [
        tools_response(ask("spending_by_category", f"c{i}", month=months[i]))
        for i in range(limit + 1)
    ]
    llm = ScriptedLLM(responses)
    session = session_with(llm)
    result = run_agent("נתח הכול", session)

    assert result.stopped_reason == "max_steps"
    assert "מגבלת" in result.answer
    assert sum(r.executed for r in result.tool_calls) == limit
    # Every tool request still has a result, and the turn ends with an assistant message.
    assert session.history[-1].role == "assistant"
    assert tool_results(session.history)[-1]["error"]["code"] == "LIMIT_REACHED"


def test_exactly_the_limit_still_lets_the_model_answer() -> None:
    limit = TOOL_LIMITS["advisor"]
    months = [f"2026-{m:02d}" for m in range(1, 13)]
    responses = [
        tools_response(ask("spending_by_category", f"c{i}", month=months[i])) for i in range(limit)
    ]
    llm = ScriptedLLM([*responses, text("סיימתי.")])
    result = run_agent("נתח הכול", session_with(llm))
    assert result.stopped_reason == "final"
    assert result.answer == "סיימתי."


def test_autonomous_mode_has_a_higher_limit() -> None:
    assert TOOL_LIMITS == {"advisor": 8, "autonomous": 12}


def test_repeated_call_is_blocked_then_stops_on_the_third_time() -> None:
    same = ask("spending_by_category", month="2026-10")
    llm = ScriptedLLM([tools_response(same), tools_response(same), tools_response(same)])
    session = session_with(llm)
    result = run_agent("כמה באוקטובר?", session)

    assert result.stopped_reason == "repeated_call"
    assert [r.executed for r in result.tool_calls] == [True, False, False]
    codes = [r.get("error", {}).get("code") for r in tool_results(session.history)]
    assert codes == [None, "REPEATED_CALL", "REPEATED_CALL"]


def test_repeated_call_ignores_argument_order() -> None:
    first = ToolCall(id="a", name="spending_by_category", args={"month": "2026-10", "kind": "expense"})
    second = ToolCall(id="b", name="spending_by_category", args={"kind": "expense", "month": "2026-10"})
    llm = ScriptedLLM([tools_response(first), tools_response(second), text("סיום")])
    result = run_agent("שאלה", session_with(llm))
    assert [r.executed for r in result.tool_calls] == [True, False]


def test_model_error_returns_a_message_and_leaves_history_clean() -> None:
    llm = ScriptedLLM([LLMError("הקריאה למודל נכשלה: 503")])
    session = session_with(llm)
    result = run_agent("שאלה", session)

    assert result.stopped_reason == "error"
    assert "נסו שוב" in result.answer
    assert session.history == []


def test_history_is_kept_between_turns_in_advisor_mode() -> None:
    llm = ScriptedLLM([text("תשובה ראשונה"), text("תשובה שנייה")])
    session = session_with(llm)
    run_agent("שאלה ראשונה", session)
    run_agent("ומה לגבי ספטמבר?", session)

    second_call = llm.calls[1]
    assert [m.content for m in second_call] == ["שאלה ראשונה", "תשובה ראשונה", "ומה לגבי ספטמבר?"]


def test_trim_history_keeps_whole_turns_only() -> None:
    history = [
        Message(role="user", content="1"),
        Message(role="assistant", content=None),
        Message(role="tool", content="{}", tool_name="x"),
        Message(role="assistant", content="a1"),
        Message(role="user", content="2"),
        Message(role="assistant", content=None),
        Message(role="tool", content="{}", tool_name="x"),
        Message(role="assistant", content="a2"),
        Message(role="user", content="3"),
        Message(role="assistant", content="a3"),
    ]
    trimmed = trim_history(history, 2)
    assert [m.content for m in trimmed][0] == "2"
    assert len(trimmed) == 6
    assert trim_history(history, 5) == history
    assert trim_history(history, 0) == []


@pytest.mark.parametrize(
    ("name", "args", "code"),
    [
        ("no_such_tool", {}, "UNKNOWN_TOOL"),
        ("spending_by_category", {"month": "October"}, "INVALID_ARGUMENT"),
        ("spending_by_category", {"bogus": 1}, "INVALID_ARGUMENT"),
        ("spending_by_category", "not a dict", "INVALID_ARGUMENT"),
    ],
)
def test_dispatcher_returns_errors_and_never_raises(name, args, code) -> None:
    result = execute_tool(name, args, ROWS)
    assert result["success"] is False
    assert result["error"]["code"] == code


def test_dispatcher_turns_a_tool_crash_into_an_error(monkeypatch) -> None:
    def boom(transactions, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setitem(
        __import__("tools")._REGISTRY,
        "spending_by_category",
        (__import__("tools").spending_by_category_tool, boom),
    )
    result = execute_tool("spending_by_category", {}, ROWS)
    assert result["error"]["code"] == "TOOL_ERROR"


def test_agent_module_does_not_import_a_provider_sdk() -> None:
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "agent.py").read_text(encoding="utf-8")
    assert "google" not in source
    assert "genai" not in source


def test_tool_specs_lists_allowed_tools() -> None:
    assert [spec.name for spec in tool_specs()] == list(TOOL_NAMES)
    assert [spec.name for spec in tool_specs(["find_anomalies", "get_transaction"])] == [
        "find_anomalies",
        "get_transaction",
    ]
