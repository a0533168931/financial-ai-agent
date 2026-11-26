"""The autonomous report: shared by the terminal (--report) and the web server."""

from dataclasses import dataclass

from agent import AgentResult, Session, run_agent
from data import LoadedData
from llm import LLMClient
from prompts import REPORT_SECTIONS, REPORT_TASK


@dataclass(frozen=True)
class ReportOutcome:
    """text is the full Markdown report, or None when no report could be written.

    message explains a failure in Hebrew (a clarifying question, a stop, a model error).
    """

    text: str | None
    message: str
    result: AgentResult


def report_session(llm: LLMClient, loaded: LoadedData) -> Session:
    """A fresh autonomous session. No skills: REPORT_TASK is its own checklist."""
    return Session(
        llm=llm,
        transactions=loaded.transactions,
        profile=loaded.profile,
        mode="autonomous",
        use_skills=False,
    )


def build_report(session: Session, loaded: LoadedData) -> ReportOutcome:
    """Run the report task. Returns the report only if every section is present."""
    result = run_agent(REPORT_TASK, session)
    missing = [h for h in REPORT_SECTIONS if h not in result.answer]
    if result.stopped_reason != "final" or missing:
        message = result.answer
        if result.stopped_reason == "final" and len(missing) < len(REPORT_SECTIONS):
            message = "חסרים בדוח הפרקים: " + ", ".join(missing) + "\n" + result.answer
        return ReportOutcome(None, message, result)
    body = result.answer[result.answer.index(REPORT_SECTIONS[0]):]
    text = report_header(loaded) + "\n\n" + body.strip() + "\n"
    if result.warnings:
        text += "\n> אזהרות: " + " ".join(result.warnings) + "\n"
    return ReportOutcome(text, "", result)


def report_header(loaded: LoadedData) -> str:
    """The title and "period and data" section, written by code, not by the model."""
    report, profile = loaded.report, loaded.profile
    if profile.start_date and profile.end_date:
        period = f"{profile.start_date.isoformat()} עד {profile.end_date.isoformat()}"
    else:
        period = "אין נתונים"
    lines = [
        "# דוח פיננסי",
        "",
        "## תקופה ונתונים",
        f"- תקופת הנתונים: {period}",
        f"- חודשים: {', '.join(profile.months) or 'אין'}",
        f"- שורות שנטענו: {report.rows_loaded} מתוך {report.rows_read}",
        f"- העברות שהוחרגו מהסיכומים: {report.excluded_transfers}",
    ]
    warnings: list[str] = []
    if profile.last_month_partial and profile.end_date:
        warnings.append(
            f"החודש {profile.last_month} חלקי (נתונים עד {profile.end_date.isoformat()}), "
            "ולכן הוא לא משקף חודש מלא."
        )
    if report.rows_skipped:
        reasons = ", ".join(f"{reason} ({count})" for reason, count in report.skip_reasons.items())
        warnings.append(f"{report.rows_skipped} שורות דולגו: {reasons}")
    warnings.extend(report.warnings)
    lines.append("- אזהרות: " + ("אין" if not warnings else ""))
    lines.extend(f"  - {warning}" for warning in warnings)
    lines.append(f"- הדוח נוצר: {profile.today.isoformat()}. הדוח הוא כלי עזר לניתוח, לא ייעוץ פיננסי.")
    return "\n".join(lines)
