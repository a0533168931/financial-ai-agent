"""Tests for skills: the short list in the prompt, load_skill, and tool narrowing."""

import json

from agent import AgentResult, Session, ToolCallRecord, run_agent, summarize
from llm import LLMResponse, ToolCall
from main import format_verbose
from skills import CORE_TOOLS, SKILLS, allowed_tools, load_skill, skills_summary
from tests.test_agent import PROFILE, ROWS, ScriptedLLM, text, tools_response
from tools import TOOL_NAMES


def test_every_skill_uses_only_real_tools() -> None:
    for skill in SKILLS.values():
        assert set(skill.tools) <= set(TOOL_NAMES)
    assert set(CORE_TOOLS) <= set(TOOL_NAMES)


def test_mvp_skills_exist() -> None:
    assert list(SKILLS) == ["financial_analysis", "transaction_investigation", "anomaly_detection"]


def test_summary_lists_names_but_not_full_instructions() -> None:
    summary = skills_summary()
    for skill in SKILLS.values():
        assert skill.name in summary
        assert skill.instructions not in summary


def test_load_skill_returns_instructions_and_tools() -> None:
    result = load_skill({"name": "anomaly_detection"})
    assert result["success"] is True
    assert result["data"]["instructions"] == SKILLS["anomaly_detection"].instructions
    assert set(CORE_TOOLS) <= set(result["data"]["tools"])
    assert "find_anomalies" in result["data"]["tools"]


def test_load_skill_rejects_unknown_names() -> None:
    for args in ({"name": "hack"}, {}, {"name": "anomaly_detection", "x": 1}, "text"):
        assert load_skill(args)["error"]["code"] == "INVALID_ARGUMENT"


def test_allowed_tools_without_skill_is_everything() -> None:
    assert allowed_tools(None) is None


def test_after_load_skill_only_its_tools_are_offered_and_others_are_refused() -> None:
    llm = ScriptedLLM(
        [
            tools_response(ToolCall(id="1", name="load_skill", args={"name": "anomaly_detection"})),
            tools_response(
                ToolCall(id="2", name="compare_months", args={"month_a": "2026-09", "month_b": "2026-10"})
            ),
            text("סיום"),
        ]
    )
    session = Session(llm=llm, transactions=ROWS, profile=PROFILE)
    result = run_agent("יש משהו חריג?", session)

    assert result.stopped_reason == "final"
    first_offer = llm.offers[0]
    second_offer = llm.offers[1]
    assert first_offer == [*TOOL_NAMES, "load_skill"]
    allowed = allowed_tools("anomaly_detection")
    assert second_offer == [*(n for n in TOOL_NAMES if n in allowed), "load_skill"]
    assert "compare_months" not in second_offer
    refused = json.loads([m for m in session.history if m.role == "tool"][-1].content)
    assert refused["error"]["code"] == "UNKNOWN_TOOL"
    assert "anomaly_detection" in refused["error"]["message"]


def test_skill_does_not_carry_over_to_the_next_question() -> None:
    llm = ScriptedLLM(
        [
            tools_response(ToolCall(id="1", name="load_skill", args={"name": "anomaly_detection"})),
            text("אין חריגות"),
            text("תשובה שנייה"),
        ]
    )
    session = Session(llm=llm, transactions=ROWS, profile=PROFILE)
    run_agent("חריגות?", session)
    run_agent("כמה הוצאתי?", session)
    assert llm.offers[2] == [*TOOL_NAMES, "load_skill"]


def test_system_prompt_lists_skills() -> None:
    llm = ScriptedLLM([text("שלום")])
    run_agent("שלום", Session(llm=llm, transactions=ROWS, profile=PROFILE))
    assert "financial_analysis" in llm.system_prompt
    assert "load_skill" in llm.system_prompt


def test_summarize_is_short_and_shows_counts() -> None:
    ok = {"success": True, "data": {"total": "5.00", "categories": [1, 2]}, "metadata": {"truncated": True}}
    assert summarize(ok) == "total=5.00, categories: 2, truncated"
    bad = {"success": False, "error": {"code": "NO_DATA", "message": "אין"}}
    assert summarize(bad) == "שגיאה NO_DATA: אין"


def test_verbose_lists_each_tool_and_the_model() -> None:
    result = AgentResult(
        answer="x",
        tool_calls=[
            ToolCallRecord("find_anomalies", {"month": "2026-10"}, True, 3, summary="anomalies: 1"),
            ToolCallRecord("find_anomalies", {"month": "2026-10"}, False, 0, executed=False, summary="REPEATED_CALL"),
        ],
        steps=3,
        stopped_reason="final",
        models=["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"],
    )
    printed = format_verbose(result)
    assert '1. find_anomalies {"month": "2026-10"} | 3ms | OK | anomalies: 1' in printed
    assert "לא הורץ" in printed
    assert printed.endswith("מודל: gemini-3.5-flash-lite")


def test_switching_back_to_an_earlier_skill_is_allowed() -> None:
    def load(name: str, call_id: str) -> LLMResponse:
        return tools_response(ToolCall(id=call_id, name="load_skill", args={"name": name}))

    llm = ScriptedLLM(
        [
            load("financial_analysis", "1"),
            load("anomaly_detection", "2"),
            load("financial_analysis", "3"),
            text("סיום"),
        ]
    )
    result = run_agent("ניתוח", Session(llm=llm, transactions=ROWS, profile=PROFILE))
    assert result.stopped_reason == "final"
    assert [r.executed for r in result.tool_calls] == [True, True, True]
