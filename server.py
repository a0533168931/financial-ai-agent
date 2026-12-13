"""Web API for the agent. Like main.py, it only wraps run_agent: no agent logic here.

Run (development):  .venv\\Scripts\\python -m uvicorn server:app --reload --port 8000
The React app (frontend/) talks to /api/*. After `npm run build`, this server
also serves the built site from frontend/dist.
"""

import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent import AgentResult, Session, run_agent
from config import ConfigError, load_config
from data import DataLoadError, LoadedData, load_transactions
from llm import GeminiClient, LLMClient
from report import build_report, report_session
from stats import INSIGHTS_TASK, build_stats

ROOT = Path(__file__).resolve().parent
SAMPLE_FILE = ROOT / "sample_data" / "transactions.csv"
FRONTEND_DIST = ROOT / "frontend" / "dist"
MAX_UPLOAD_BYTES = 2_000_000
SESSION_TTL_SECONDS = 60 * 60
MAX_SESSIONS = 200

app = FastAPI(title="Financial AI Agent")


# --- Sessions --------------------------------------------------------------


@dataclass
class WebSession:
    """One uploaded file and its conversation. Kept in memory only."""

    session: Session
    loaded: LoadedData
    filename: str
    last_used: float = field(default_factory=time.monotonic)
    # One question at a time per conversation, so the history stays in order.
    lock: threading.Lock = field(default_factory=threading.Lock)


class SessionStore:
    """In-memory sessions with expiry. Nothing is written to disk."""

    def __init__(self) -> None:
        self._sessions: dict[str, WebSession] = {}
        self._guard = threading.Lock()

    def create(self, web_session: WebSession) -> str:
        with self._guard:
            self._expire()
            if len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions, key=lambda key: self._sessions[key].last_used)
                del self._sessions[oldest]
            session_id = uuid.uuid4().hex
            self._sessions[session_id] = web_session
            return session_id

    def get(self, session_id: str) -> WebSession:
        with self._guard:
            self._expire()
            web_session = self._sessions.get(session_id)
            if web_session is None:
                raise HTTPException(404, "השיחה לא נמצאה או שפג תוקפה. העלו את הקובץ מחדש.")
            web_session.last_used = time.monotonic()
            return web_session

    def _expire(self) -> None:
        now = time.monotonic()
        for key in [k for k, s in self._sessions.items() if now - s.last_used > SESSION_TTL_SECONDS]:
            del self._sessions[key]


store = SessionStore()


@lru_cache(maxsize=1)
def _gemini() -> GeminiClient:
    return GeminiClient(load_config())


def get_llm() -> LLMClient:
    """The model client. Tests replace this dependency with a fake."""
    try:
        return _gemini()
    except ConfigError as exc:
        raise HTTPException(503, str(exc)) from None


# --- Response models -------------------------------------------------------


class DatasetInfo(BaseModel):
    session_id: str
    filename: str
    rows_read: int
    rows_loaded: int
    rows_skipped: int
    skip_reasons: dict[str, int]
    excluded_transfers: int
    column_mapping: dict[str, str]
    period: str | None
    months: list[str]
    last_month: str | None
    last_month_partial: bool
    categories: list[str]
    warnings: list[str]


class ChatRequest(BaseModel):
    session_id: str
    message: str = Field(min_length=1, max_length=1000)


class ToolInfo(BaseModel):
    name: str
    success: bool
    executed: bool
    summary: str
    duration_ms: int


class ChatResponse(BaseModel):
    answer: str
    warnings: list[str]
    stopped_reason: Literal["final", "max_steps", "repeated_call", "error"]
    tools: list[ToolInfo]
    models: list[str]


class TransactionRow(BaseModel):
    id: int
    date: str
    description: str
    amount: str
    category: str
    kind: Literal["income", "expense"]
    flags: list[str]


class ReportRequest(BaseModel):
    session_id: str


class ReportResponse(BaseModel):
    report: str | None
    message: str
    tools: list[ToolInfo]


# --- Endpoints -------------------------------------------------------------


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/session/upload", response_model=DatasetInfo)
def upload(file: UploadFile = File(...), llm: LLMClient = Depends(get_llm)) -> DatasetInfo:
    """Load an uploaded CSV with the same code as the terminal (data.py)."""
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "הקובץ גדול מדי. הגודל המרבי הוא 2MB.")
    if not content.strip():
        raise HTTPException(400, "הקובץ ריק.")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "upload.csv"
        path.write_bytes(content)
        return _open_session(path, file.filename or "upload.csv", llm)


@app.post("/api/session/sample", response_model=DatasetInfo)
def sample(llm: LLMClient = Depends(get_llm)) -> DatasetInfo:
    """Start with the project's demo file."""
    return _open_session(SAMPLE_FILE, "קובץ דוגמה (נתוני דמה)", llm)


@app.post("/api/session/{session_id}/reset")
def reset(session_id: str) -> dict[str, bool]:
    """Start a new conversation on the same file."""
    web_session = store.get(session_id)
    with web_session.lock:
        web_session.session.history.clear()
    return {"ok": True}


@app.get("/api/session/{session_id}/transactions", response_model=list[TransactionRow])
def transactions(session_id: str) -> list[TransactionRow]:
    """The uploaded file after normalization: exactly the rows the agent works with."""
    web_session = store.get(session_id)
    return [
        TransactionRow(
            id=t.id,
            date=t.date.isoformat(),
            description=t.description,
            amount=format(t.amount, "f"),
            category=t.category,
            kind=t.kind,
            flags=list(t.flags),
        )
        for t in web_session.loaded.transactions
    ]


@app.post("/api/chat", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    web_session = store.get(request.session_id)
    if not web_session.lock.acquire(blocking=False):
        raise HTTPException(409, "הסוכן עדיין עונה על השאלה הקודמת.")
    try:
        result = run_agent(request.message.strip(), web_session.session)
    finally:
        web_session.lock.release()
    return ChatResponse(
        answer=result.answer,
        warnings=result.warnings,
        stopped_reason=result.stopped_reason,
        tools=_tools(result),
        models=list(dict.fromkeys(result.models)),
    )


@app.get("/api/session/{session_id}/stats")
def stats(session_id: str) -> dict[str, Any]:
    """Numbers and chart data for the analysis screen. Tools only, no model: instant."""
    web_session = store.get(session_id)
    return build_stats(web_session.loaded.transactions, web_session.loaded.profile)


class InsightsResponse(BaseModel):
    text: str
    warnings: list[str]
    ok: bool


@app.post("/api/session/{session_id}/insights", response_model=InsightsResponse)
def insights(session_id: str, llm: LLMClient = Depends(get_llm)) -> InsightsResponse:
    """A short written analysis by the agent, in a fresh session (the chat is not touched)."""
    web_session = store.get(session_id)
    loaded = web_session.loaded
    session = Session(llm=llm, transactions=loaded.transactions, profile=loaded.profile, use_skills=False)
    result = run_agent(INSIGHTS_TASK, session)
    return InsightsResponse(text=result.answer, warnings=result.warnings, ok=result.stopped_reason == "final")


@app.post("/api/report", response_model=ReportResponse)
def report(request: ReportRequest, llm: LLMClient = Depends(get_llm)) -> ReportResponse:
    """Autonomous report in a fresh session, so the chat history is not touched."""
    web_session = store.get(request.session_id)
    outcome = build_report(report_session(llm, web_session.loaded), web_session.loaded)
    return ReportResponse(report=outcome.text, message=outcome.message, tools=_tools(outcome.result))


# --- Helpers ---------------------------------------------------------------


def _open_session(path: Path, filename: str, llm: LLMClient) -> DatasetInfo:
    try:
        loaded = load_transactions(path)
    except DataLoadError as exc:
        raise HTTPException(400, str(exc)) from None
    if not loaded.transactions:
        raise HTTPException(400, "לא נמצאו בקובץ שורות תקינות לניתוח.")
    session = Session(llm=llm, transactions=loaded.transactions, profile=loaded.profile)
    session_id = store.create(WebSession(session=session, loaded=loaded, filename=filename))
    return _dataset_info(session_id, filename, loaded)


def _dataset_info(session_id: str, filename: str, loaded: LoadedData) -> DatasetInfo:
    report, profile = loaded.report, loaded.profile
    warnings = list(report.warnings)
    if profile.last_month_partial and profile.end_date:
        warnings.insert(
            0, f"החודש {profile.last_month} חלקי: יש נתונים רק עד {profile.end_date.isoformat()}."
        )
    period = None
    if profile.start_date and profile.end_date:
        period = f"{profile.start_date.isoformat()} עד {profile.end_date.isoformat()}"
    return DatasetInfo(
        session_id=session_id,
        filename=filename,
        rows_read=report.rows_read,
        rows_loaded=report.rows_loaded,
        rows_skipped=report.rows_skipped,
        skip_reasons=report.skip_reasons,
        excluded_transfers=report.excluded_transfers,
        column_mapping=report.column_mapping,
        period=period,
        months=profile.months,
        last_month=profile.last_month,
        last_month_partial=profile.last_month_partial,
        categories=profile.categories,
        warnings=warnings,
    )


def _tools(result: AgentResult) -> list[ToolInfo]:
    return [
        ToolInfo(
            name=r.name,
            success=r.success,
            executed=r.executed,
            summary=r.summary,
            duration_ms=r.duration_ms,
        )
        for r in result.tool_calls
    ]


# The built React site. Mounted last so /api/* routes win.
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="site")

