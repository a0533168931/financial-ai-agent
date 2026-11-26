"""Tests for the step 2 demonstration. The model client is fake, and the tool is not run."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from config import Config
from llm import LLMResponse, ToolCall
from main import format_demo_response, main, run_tool_demo
from schemas import DataProfile
from tools import spending_by_category


class FakeLLM:
    """Records the request and returns a prepared response. No network."""

    def __init__(self, response: LLMResponse) -> None:
        self.response = response
        self.history = None
        self.tools = None
        self.system_prompt = None

    def generate(self, history, tools, system_prompt):
        self.history = history
        self.tools = tools
        self.system_prompt = system_prompt
        return self.response


def test_demo_shows_the_function_call_and_does_not_run_the_tool(monkeypatch) -> None:
    def fail_if_executed(*args, **kwargs):
        raise AssertionError("the demonstration executed spending_by_category")

    monkeypatch.setattr("tools.spending_by_category", fail_if_executed)
    monkeypatch.setattr("main.spending_by_category", fail_if_executed, raising=False)
    client = FakeLLM(
        LLMResponse(
            text=None,
            tool_calls=[
                ToolCall(
                    id="call-1",
                    name="spending_by_category",
                    args={"kind": "expense", "month": "2026-10"},
                )
            ],
            raw={"kept": "for a later step"},
        )
    )
    profile = DataProfile(
        start_date=date(2026, 8, 1),
        end_date=date(2026, 11, 2),
        months=["2026-08", "2026-09", "2026-10", "2026-11"],
        last_month="2026-11",
        last_month_partial=True,
        categories=["מסעדות"],
        transaction_count=4,
        today=date(2026, 11, 2),
    )
    from prompts import build_system_prompt

    question = "כמה הוצאתי על מסעדות באוקטובר?"
    text = run_tool_demo(client, build_system_prompt(profile), question)
    assert "שם: spending_by_category" in text
    assert '"month": "2026-10"' in text
    assert '"kind": "expense"' in text
    assert "Tool execution: NOT EXECUTED" in text
    assert client.history[0].content == question
    assert client.tools[0].name == "spending_by_category"
    assert "חודשים זמינים: 2026-08, 2026-09, 2026-10, 2026-11 (חלקי)" in client.system_prompt
    assert "raw" not in text


def test_demo_reports_plain_text_instead_of_inventing_a_call() -> None:
    client = FakeLLM(LLMResponse(text="אני לא בטוח איזה חודש.", tool_calls=[], raw=None))
    text = run_tool_demo(client, "system", "כמה הוצאתי?")
    assert "המודל החזיר טקסט ולא בקשת כלי:" in text
    assert "אני לא בטוח איזה חודש." in text
    assert "spending_by_category" not in text
    assert text.endswith("Tool execution: NOT EXECUTED")


def test_format_keeps_text_that_arrived_with_a_function_call() -> None:
    text = format_demo_response(
        "שאלה",
        LLMResponse(
            text="בודק את אוקטובר",
            tool_calls=[ToolCall(id="", name="spending_by_category", args={"month": "2026-10"})],
            raw=None,
        ),
    )
    assert "בודק את אוקטובר" in text
    assert "שם: spending_by_category" in text
    assert "מזהה:" not in text
    assert text.endswith("Tool execution: NOT EXECUTED")


def test_file_only_starts_chat_and_exit_does_not_call_the_model(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    path = _write_csv(tmp_path)

    class NoCallsClient:
        def __init__(self, config) -> None:
            pass

        def generate(self, history, tools, system_prompt):
            raise AssertionError("typing exit called the model")

    monkeypatch.setattr("main.load_config", lambda: Config(api_key="test", model="test"))
    monkeypatch.setattr("main.GeminiClient", NoCallsClient)
    monkeypatch.setattr("builtins.input", lambda prompt="": "exit")
    assert main(["--file", str(path)]) == 0
    printed = capsys.readouterr().out
    assert "דוח טעינה" in printed
    assert "להתראות" in printed
    assert "Tool execution" not in printed


def test_cli_demo_prints_the_request_and_does_not_execute(tmp_path: Path, monkeypatch, capsys) -> None:
    path = _write_csv(tmp_path)
    executed = {"count": 0}

    def fail_if_executed(*args, **kwargs):
        executed["count"] += 1
        raise AssertionError("the CLI executed the tool")

    monkeypatch.setattr("tools.spending_by_category", fail_if_executed)
    monkeypatch.setattr("main.load_config", lambda: Config(api_key="test-key-not-real", model="test-model"))

    class FakeClient:
        def __init__(self, config: Config) -> None:
            self.config = config

        def generate(self, history, tools, system_prompt):
            return LLMResponse(
                text=None,
                tool_calls=[
                    ToolCall(id="call-9", name="spending_by_category", args={"month": "2026-10"})
                ],
                raw=None,
            )

    monkeypatch.setattr("main.GeminiClient", FakeClient)
    code = main(
        ["--file", str(path), "--demo-tool", "--question", "כמה הוצאתי על מסעדות באוקטובר?"]
    )
    assert code == 0
    assert executed["count"] == 0
    printed = capsys.readouterr().out
    assert "שם: spending_by_category" in printed
    assert '"month": "2026-10"' in printed
    assert "Tool execution: NOT EXECUTED" in printed
    assert "מזהה: call-9" in printed


def test_demo_requires_a_file_and_question_requires_the_demo(capsys) -> None:
    assert main(["--demo-tool"]) == 2
    assert "צריך גם --file" in capsys.readouterr().out
    assert main(["--question", "כמה?"]) == 2
    assert "--demo-tool" in capsys.readouterr().out


def test_direct_tool_still_calculates_outside_the_demo() -> None:
    """The calculation exists. The demo tests above are what keep the demonstration from calling it."""
    from schemas import Transaction

    row = Transaction(
        id=1,
        date=date(2026, 10, 8),
        description="קפה",
        amount=Decimal("10.00"),
        category="מסעדות",
        kind="expense",
        flags=[],
    )
    result = spending_by_category([row], month="2026-10")
    assert result["data"]["total"] == "10.00"


def _write_csv(tmp_path: Path) -> Path:
    path = tmp_path / "transactions.csv"
    path.write_text(
        "date,description,amount,category,kind\n"
        "2026-10-08,קפה,10.00,מסעדות,expense\n",
        encoding="utf-8",
    )
    return path
