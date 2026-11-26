"""Entry point. Only wraps run_agent: the agent itself lives in agent.py."""

import argparse
import json
import sys
from pathlib import Path

from agent import AgentResult, Session, run_agent
from config import ConfigError, load_config
from data import DataLoadError, LoadedData, load_transactions
from llm import GeminiClient, LLMClient, LLMError, LLMResponse, Message
from prompts import REPORT_SECTIONS, REPORT_TASK, build_system_prompt
from tools import spending_by_category_tool

PING_TEXT = "השב בעברית במשפט אחד קצר: החיבור למודל עובד."
DEFAULT_DEMO_QUESTION = "כמה הוצאתי על מסעדות באוקטובר?"
EXIT_WORDS = {"exit", "quit", "יציאה"}
CHAT_INTRO = "שלום! אפשר לשאול על ההכנסות וההוצאות בקובץ. להקליד exit כדי לצאת."
REPORTS_DIR = Path(__file__).resolve().parent / "reports"


def main(argv: list[str] | None = None) -> int:
    """Run --ping, --file, or --demo-tool. The demo shows a tool request and does not run it."""
    _configure_stdout()
    parser = argparse.ArgumentParser(
        description="סוכן פיננסי: צ'אט על קובץ CSV, בדיקת חיבור למודל, והדגמת בקשת כלי."
    )
    parser.add_argument("--ping", action="store_true", help="שליחת הודעת בדיקה קצרה למודל")
    parser.add_argument("--file", metavar="PATH", help="נתיב לקובץ CSV. בלי פרמטרים נוספים: מצב צ'אט")
    parser.add_argument(
        "--demo-tool",
        action="store_true",
        help="שליחת שאלה פיננסית למודל והצגת בקשת הכלי, בלי להריץ אותו",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="מצב אוטונומי: הסוכן מנתח את הקובץ וכותב דוח Markdown לתיקייה reports",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="הצגת כל הפעלת כלי: שם, פרמטרים, זמן ותוצאה קצרה, וגם איזה מודל ענה",
    )
    parser.add_argument(
        "--question",
        help="השאלה להדגמת הכלי. ברירת המחדל: כמה הוצאתי על מסעדות באוקטובר?",
    )
    args = parser.parse_args(argv)
    if args.question and not args.demo_tool:
        print("הפרמטר --question משמש רק יחד עם --demo-tool.")
        return 2
    if args.report and not args.file:
        print("לדוח צריך גם --file PATH.")
        return 2
    if args.report and (args.demo_tool or args.ping):
        print("אי אפשר לשלב --report עם --ping או --demo-tool.")
        return 2
    if args.demo_tool and not args.file:
        print("להדגמת הכלי צריך גם --file PATH, כדי לטעון את הנתונים ולבנות את פרופיל הנתונים.")
        return 2
    if not args.ping and not args.file:
        parser.print_help()
        print("\nיש לבחור --ping, או --file PATH, או --file PATH --demo-tool.")
        return 2

    loaded: LoadedData | None = None
    if args.file:
        try:
            loaded = load_transactions(args.file)
        except DataLoadError as exc:
            print(str(exc))
            return 1
        print(loaded.report.to_hebrew())
        print()
        print(loaded.profile.to_hebrew())

    if args.demo_tool:
        if loaded is None:
            print("להדגמת הכלי צריך גם --file PATH, כדי לטעון את הנתונים ולבנות את פרופיל הנתונים.")
            return 2
        print()
        question = args.question or DEFAULT_DEMO_QUESTION
        try:
            config = load_config()
            client = GeminiClient(config)
            print(run_tool_demo(client, build_system_prompt(loaded.profile), question))
        except (ConfigError, LLMError) as exc:
            print(str(exc))
            print("Tool execution: NOT EXECUTED")
            return 1

    if loaded is not None and not args.demo_tool and not args.ping:
        try:
            client = GeminiClient(load_config())
        except ConfigError as exc:
            print(str(exc))
            return 1
        print()
        if args.report:
            session = Session(
                llm=client,
                transactions=loaded.transactions,
                profile=loaded.profile,
                mode="autonomous",
                use_skills=False,  # REPORT_TASK is its own checklist and needs tools from several skills
            )
            return run_report(session, loaded, REPORTS_DIR, verbose=args.verbose)
        session = Session(llm=client, transactions=loaded.transactions, profile=loaded.profile)
        run_chat(session, verbose=args.verbose)
        return 0

    if args.ping:
        if args.file:
            print()
        try:
            config = load_config()
            client = GeminiClient(config)
            response = client.generate(
                history=[Message(role="user", content=PING_TEXT)],
                tools=[],
                system_prompt=build_system_prompt(),
            )
        except (ConfigError, LLMError) as exc:
            print(str(exc))
            return 1
        print(response.text or "(המודל החזיר תשובה ריקה)")
    return 0


def run_chat(session: Session, verbose: bool = False) -> None:
    """Advisor mode: read a question, print the answer, keep history between turns."""
    print(CHAT_INTRO)
    while True:
        try:
            question = input("\nשאלה> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            continue
        if question.casefold() in EXIT_WORDS:
            break
        result = run_agent(question, session)
        print(result.answer)
        for warning in result.warnings:
            print(f"אזהרה: {warning}")
        if verbose:
            print(format_verbose(result))
    print("להתראות.")


def run_report(
    session: Session,
    loaded: LoadedData,
    reports_dir: Path,
    verbose: bool = False,
) -> int:
    """Autonomous mode: one task, one fresh session, a Markdown file at the end.

    The report is saved only if the agent finished and wrote every section.
    Otherwise (a clarifying question, a stop, a model error) nothing is saved.
    """
    print("הסוכן מנתח את הנתונים וכותב דוח. זה יכול לקחת דקה...")
    result = run_agent(REPORT_TASK, session)
    if verbose:
        print(format_verbose(result))
    missing = [h for h in REPORT_SECTIONS if h not in result.answer]
    if result.stopped_reason != "final" or missing:
        print("הדוח לא נשמר.")
        if result.stopped_reason == "final" and len(missing) < len(REPORT_SECTIONS):
            print("חסרים בדוח הפרקים: " + ", ".join(missing))
        print(result.answer)
        return 1
    body = result.answer[result.answer.index(REPORT_SECTIONS[0]):]
    text = report_header(loaded) + "\n\n" + body.strip() + "\n"
    if result.warnings:
        text += "\n> אזהרות: " + " ".join(result.warnings) + "\n"
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"report-{loaded.profile.today.isoformat()}.md"
    path.write_text(text, encoding="utf-8")
    print(f"הדוח נשמר: {path}")
    return 0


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


def format_verbose(result: AgentResult) -> str:
    """The tool calls behind an answer, one line each, plus the models that answered."""
    lines = [f"--- פירוט: {len(result.tool_calls)} הפעלות כלים, {result.steps} סבבים, סיום: {result.stopped_reason}"]
    for number, record in enumerate(result.tool_calls, start=1):
        args = json.dumps(record.args, ensure_ascii=False, sort_keys=True)
        status = "OK" if record.success else ("לא הורץ" if not record.executed else "שגיאה")
        lines.append(f"{number}. {record.name} {args} | {record.duration_ms}ms | {status} | {record.summary}")
    if result.models:
        lines.append(f"מודל: {', '.join(dict.fromkeys(result.models))}")
    return "\n".join(lines)


def run_tool_demo(client: LLMClient, system_prompt: str, question: str) -> str:
    """Send one question with the tool declaration and describe what the model requested.

    This function does not call spending_by_category. Execution belongs to a later step.
    """
    response = client.generate(
        history=[Message(role="user", content=question)],
        tools=[spending_by_category_tool()],
        system_prompt=system_prompt,
    )
    return format_demo_response(question, response)


def format_demo_response(question: str, response: LLMResponse) -> str:
    """Show the model's function call, or its text if it did not request a tool."""
    lines = [f"שאלת ההדגמה: {question}"]
    if response.tool_calls:
        lines.append("המודל ביקש כלי:")
        for call in response.tool_calls:
            args = json.dumps(call.args, ensure_ascii=False, sort_keys=True)
            lines.append(f"שם: {call.name}")
            lines.append(f"ארגומנטים: {args}")
            if call.id:
                lines.append(f"מזהה: {call.id}")
        if response.text:
            lines.append("טקסט נוסף מהמודל:")
            lines.append(response.text)
    else:
        lines.append("המודל החזיר טקסט ולא בקשת כלי:")
        lines.append(response.text or "(תשובה ריקה)")
    lines.append("Tool execution: NOT EXECUTED")
    return "\n".join(lines)


def _configure_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    raise SystemExit(main())
