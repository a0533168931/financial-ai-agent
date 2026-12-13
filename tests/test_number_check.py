"""Tests for the number check and its single correction round."""

import json
from decimal import Decimal

from agent import Session, run_agent
from llm import LLMError, ToolCall
from number_check import find_problems, numbers_in_text
from tests.test_agent import PROFILE, ROWS, ScriptedLLM, text, tools_response

SPENDING = json.dumps(
    {
        "success": True,
        "data": {
            "total": "8450.50",
            "categories": [
                {"category": "מסעדות", "amount": "1448.00", "share_percent": "12.50", "transaction_count": 4},
                {"category": "סופרמרקט", "amount": "845.50", "share_percent": "7.30", "transaction_count": 3},
            ],
        },
        "metadata": {"filters": {}, "truncated": False, "warnings": []},
    },
    ensure_ascii=False,
)


def test_number_formats_are_extracted() -> None:
    values = [value for _, value in numbers_in_text("8,450 ₪, 8450, 8,450.50 ו-12.5%")]
    assert values == [Decimal("8450"), Decimal("8450"), Decimal("8450.50"), Decimal("12.5")]


def test_dates_years_and_small_counts_are_ignored() -> None:
    assert numbers_in_text("ב-2026-10-05, ב-05/10/2026, בשנת 2026, 3 המלצות, 4 עסקאות") == []


def test_numbers_from_tools_pass_including_rounding() -> None:
    answer = "הוצאת 8,450.50 ₪ בסך הכול. מסעדות: 1,448 ₪ (12.5%)."
    assert find_problems(answer, [SPENDING]) == []


def test_invented_number_is_caught() -> None:
    assert find_problems("הוצאת 9,999 ₪ על מסעדות.", [SPENDING]) == ["9,999"]


def test_number_attached_to_the_wrong_category_is_caught() -> None:
    problems = find_problems("על מסעדות הוצאת 845.50 ₪.", [SPENDING])
    assert problems == ["845.50 ליד מסעדות (המספר שייך לקטגוריה אחרת)"]


def test_profile_numbers_are_allowed() -> None:
    assert find_problems("בקובץ יש 62 עסקאות.", [], "מספר עסקאות: 62") == []


def ask_spending():
    return tools_response(ToolCall(id="1", name="spending_by_category", args={"month": "2026-10"}))


def test_bad_answer_gets_one_correction_round() -> None:
    llm = ScriptedLLM([ask_spending(), text("הוצאת 777 ₪."), text("הוצאת 500.50 ₪.")])
    session = Session(llm=llm, transactions=ROWS, profile=PROFILE)
    result = run_agent("כמה הוצאתי באוקטובר?", session)

    assert result.answer == "הוצאת 500.50 ₪."
    assert result.warnings == []
    correction = llm.calls[-1][-1]
    assert "777" in correction.content
    assert llm.calls[-1][-2].content == "הוצאת 777 ₪."  # the model sees the answer it must fix
    assert llm.offers[-1] == []  # the correction round offers no tools
    # The correction request is not kept in the conversation history.
    assert [m.content for m in session.history if m.role == "user"] == ["כמה הוצאתי באוקטובר?"]
    assert session.history[-1].content == "הוצאת 500.50 ₪."


def test_still_wrong_after_correction_gives_a_warning() -> None:
    llm = ScriptedLLM([ask_spending(), text("הוצאת 777 ₪."), text("הוצאת 888 ₪.")])
    result = run_agent("כמה?", Session(llm=llm, transactions=ROWS, profile=PROFILE))
    assert result.stopped_reason == "final"
    assert len(result.warnings) == 1
    assert "לא אומתו" in result.warnings[0]


def test_model_error_during_correction_keeps_the_answer_with_a_warning() -> None:
    llm = ScriptedLLM([ask_spending(), text("הוצאת 777 ₪."), LLMError("503")])
    result = run_agent("כמה?", Session(llm=llm, transactions=ROWS, profile=PROFILE))
    assert result.answer == "הוצאת 777 ₪."
    assert result.warnings and "777" in result.warnings[0]


def test_good_answer_needs_no_extra_model_call() -> None:
    llm = ScriptedLLM([ask_spending(), text("הוצאת 500.50 ₪ באוקטובר.")])
    run_agent("כמה?", Session(llm=llm, transactions=ROWS, profile=PROFILE))
    assert len(llm.calls) == 2


def test_a_number_from_the_question_is_allowed_only_when_denied() -> None:
    question = "למה הוצאתי 9,000 ₪ על דלק?"
    assert find_problems("לא נמצאה הוצאה של 9,000 ₪ על דלק.", [SPENDING], question=question) == []
    assert find_problems("הוצאת 9,000 ₪ על דלק כי נסעת הרבה.", [SPENDING], question=question) == ["9,000"]
