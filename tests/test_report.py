"""Tests for --report (autonomous mode). The model is scripted; no network."""

from datetime import date
from pathlib import Path

from agent import TOOL_LIMITS, Session
from data import load_transactions
from llm import ToolCall
from main import run_report
from report import report_header
from prompts import REPORT_SECTIONS, REPORT_TASK
from tests.test_agent import ScriptedLLM, text, tools_response

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample_data" / "transactions.csv"

BODY = "\n\n".join(f"{heading}\nתוכן." for heading in REPORT_SECTIONS)


def loaded_sample():
    return load_transactions(SAMPLE, today=date(2026, 11, 26))


def session_for(llm, loaded) -> Session:
    return Session(
        llm=llm,
        transactions=loaded.transactions,
        profile=loaded.profile,
        mode="autonomous",
        use_skills=False,
    )


def test_report_is_saved_with_code_written_header(tmp_path: Path) -> None:
    loaded = loaded_sample()
    llm = ScriptedLLM(
        [
            tools_response(ToolCall(id="1", name="get_financial_summary", args={"month": "2026-10"})),
            text("הנה הדוח:\n" + BODY),
        ]
    )
    assert run_report(session_for(llm, loaded), loaded, tmp_path) == 0

    saved = (tmp_path / "report-2026-11-26.md").read_text(encoding="utf-8")
    assert saved.startswith("# דוח פיננסי\n\n## תקופה ונתונים")
    assert "תקופת הנתונים: 2026-08-01 עד 2026-11-02" in saved
    assert "החודש 2026-11 חלקי" in saved
    assert "הנה הדוח" not in saved  # text before the first heading is dropped
    positions = [saved.index(heading) for heading in REPORT_SECTIONS]
    assert positions == sorted(positions)
    assert llm.calls[0][0].content == REPORT_TASK


def test_clarifying_question_is_printed_and_nothing_is_saved(tmp_path: Path, capsys) -> None:
    loaded = loaded_sample()
    llm = ScriptedLLM([text("על איזה חודש לכתוב את הדוח?")])
    assert run_report(session_for(llm, loaded), loaded, tmp_path) == 1
    assert list(tmp_path.iterdir()) == []
    printed = capsys.readouterr().out
    assert "הדוח לא נשמר" in printed
    assert "על איזה חודש" in printed


def test_incomplete_report_lists_missing_sections(tmp_path: Path, capsys) -> None:
    loaded = loaded_sample()
    llm = ScriptedLLM([text("## סיכום\nרק סיכום")])
    assert run_report(session_for(llm, loaded), loaded, tmp_path) == 1
    assert "חסרים בדוח הפרקים" in capsys.readouterr().out


def test_autonomous_mode_gets_twelve_tool_runs(tmp_path: Path) -> None:
    loaded = loaded_sample()
    months = ["2026-08", "2026-09", "2026-10", "2026-11"]
    kinds = ["expense", "income", None]
    calls = []
    for month in months:
        for kind in kinds:
            args = {"month": month} if kind is None else {"month": month, "kind": kind}
            calls.append(ToolCall(id=str(len(calls)), name="spending_by_category", args=args))
    assert len(calls) == TOOL_LIMITS["autonomous"]
    llm = ScriptedLLM([*(tools_response(call) for call in calls), text(BODY)])
    assert run_report(session_for(llm, loaded), loaded, tmp_path) == 0


def test_header_without_partial_month_or_skips() -> None:
    loaded = loaded_sample()
    profile = loaded.profile.model_copy(update={"last_month_partial": False})
    header = report_header(type(loaded)(loaded.transactions, loaded.report, profile))
    assert "- אזהרות: אין" in header
    assert "לא ייעוץ פיננסי" in header


def test_report_mode_offers_every_tool_and_no_skills(tmp_path: Path) -> None:
    from tools import TOOL_NAMES

    loaded = loaded_sample()
    llm = ScriptedLLM([tools_response(ToolCall(id="1", name="load_skill", args={"name": "anomaly_detection"})), text(BODY)])
    assert run_report(session_for(llm, loaded), loaded, tmp_path) == 0
    assert llm.offers[0] == list(TOOL_NAMES)
    assert "load_skill" not in llm.system_prompt
