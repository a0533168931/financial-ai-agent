"""Tests for the web API. The model is scripted; no network and no API key."""

import pytest
from fastapi.testclient import TestClient

import server
from llm import ToolCall
from prompts import REPORT_SECTIONS
from tests.test_agent import ScriptedLLM, text, tools_response


@pytest.fixture
def make_client():
    def build(responses):
        llm = ScriptedLLM(responses)
        server.app.dependency_overrides[server.get_llm] = lambda: llm
        server.store = server.SessionStore()
        return TestClient(server.app), llm

    yield build
    server.app.dependency_overrides.clear()


def test_sample_session_returns_load_report_and_profile(make_client) -> None:
    client, _ = make_client([])
    response = client.post("/api/session/sample")
    assert response.status_code == 200
    body = response.json()
    assert body["rows_loaded"] == 62
    assert body["months"] == ["2026-08", "2026-09", "2026-10", "2026-11"]
    assert body["last_month_partial"] is True
    assert "חלקי" in body["warnings"][0]
    assert len(body["session_id"]) == 32


def test_upload_and_chat_runs_the_agent(make_client) -> None:
    client, llm = make_client(
        [
            tools_response(ToolCall(id="1", name="spending_by_category", args={"month": "2026-10"})),
            text("באוקטובר הוצאת 150.00 ₪ על מסעדות."),
        ]
    )
    csv = "date,description,amount,category,kind\n2026-10-01,פיצה,150,מסעדות,expense\n"
    upload = client.post("/api/session/upload", files={"file": ("my.csv", csv.encode(), "text/csv")})
    assert upload.status_code == 200
    session_id = upload.json()["session_id"]

    reply = client.post("/api/chat", json={"session_id": session_id, "message": "כמה על מסעדות?"})
    assert reply.status_code == 200
    body = reply.json()
    assert body["answer"] == "באוקטובר הוצאת 150.00 ₪ על מסעדות."
    assert body["stopped_reason"] == "final"
    assert [t["name"] for t in body["tools"]] == ["spending_by_category"]
    assert body["warnings"] == []


def test_history_is_kept_and_reset_clears_it(make_client) -> None:
    client, llm = make_client([text("ראשון"), text("שני"), text("שלישי")])
    session_id = client.post("/api/session/sample").json()["session_id"]
    client.post("/api/chat", json={"session_id": session_id, "message": "א"})
    client.post("/api/chat", json={"session_id": session_id, "message": "ב"})
    assert len(llm.calls[1]) == 3
    assert client.post(f"/api/session/{session_id}/reset").status_code == 200
    client.post("/api/chat", json={"session_id": session_id, "message": "ג"})
    assert len(llm.calls[2]) == 1


@pytest.mark.parametrize(
    ("content", "status", "words"),
    [
        (b"", 400, "ריק"),
        (b"foo,bar\n1,2\n", 400, "כותרת לא מזוהה"),
        (b"date,description,amount\nbad,x,y\n", 400, "שורות תקינות"),
        (b"x" * (server.MAX_UPLOAD_BYTES + 1), 413, "גדול"),
    ],
)
def test_bad_uploads_get_a_hebrew_error(make_client, content, status, words) -> None:
    client, _ = make_client([])
    response = client.post("/api/session/upload", files={"file": ("f.csv", content, "text/csv")})
    assert response.status_code == status
    assert words in response.json()["detail"]


def test_unknown_session_is_404(make_client) -> None:
    client, _ = make_client([])
    response = client.post("/api/chat", json={"session_id": "nope", "message": "שלום"})
    assert response.status_code == 404


def test_empty_or_long_message_is_rejected(make_client) -> None:
    client, _ = make_client([])
    session_id = client.post("/api/session/sample").json()["session_id"]
    assert client.post("/api/chat", json={"session_id": session_id, "message": ""}).status_code == 422
    long = "א" * 1001
    assert client.post("/api/chat", json={"session_id": session_id, "message": long}).status_code == 422


def test_report_endpoint_returns_markdown_and_keeps_chat_history(make_client) -> None:
    body = "\n\n".join(f"{h}\nתוכן." for h in REPORT_SECTIONS)
    client, llm = make_client([text(body)])
    session_id = client.post("/api/session/sample").json()["session_id"]
    response = client.post("/api/report", json={"session_id": session_id})
    assert response.status_code == 200
    report = response.json()["report"]
    assert report.startswith("# דוח פיננסי")
    assert server.store.get(session_id).session.history == []


def test_report_failure_returns_the_reason(make_client) -> None:
    client, _ = make_client([text("על איזה חודש?")])
    session_id = client.post("/api/session/sample").json()["session_id"]
    body = client.post("/api/report", json={"session_id": session_id}).json()
    assert body["report"] is None
    assert body["message"] == "על איזה חודש?"


def test_missing_api_key_is_a_clear_503(monkeypatch) -> None:
    def no_key():
        raise server.ConfigError("חסר מפתח API.")

    server._gemini.cache_clear()
    monkeypatch.setattr(server, "load_config", no_key)
    response = TestClient(server.app).post("/api/session/sample")
    assert response.status_code == 503
    assert "מפתח" in response.json()["detail"]
    server._gemini.cache_clear()


def test_transactions_endpoint_returns_normalized_rows(make_client) -> None:
    client, _ = make_client([])
    session_id = client.post("/api/session/sample").json()["session_id"]
    rows = client.get(f"/api/session/{session_id}/transactions").json()
    assert len(rows) == 62
    assert rows[0] == {
        "id": 1,
        "date": "2026-08-01",
        "description": "משכורת חודש אוגוסט",
        "amount": "18500.00",
        "category": "משכורת",
        "kind": "income",
        "flags": [],
    }
    assert any(r["flags"] == ["transfer"] for r in rows)
    assert any(r["flags"] == ["refund"] for r in rows)
    assert client.get("/api/session/nope/transactions").status_code == 404


def test_stats_come_from_tools_without_calling_the_model(make_client) -> None:
    client, llm = make_client([])
    session_id = client.post("/api/session/sample").json()["session_id"]
    stats = client.get(f"/api/session/{session_id}/stats").json()
    assert llm.calls == []
    assert stats["analysis_month"] == "2026-10"  # 2026-11 is partial
    assert stats["previous_month"] == "2026-09"
    assert stats["kpis"] == {
        "income": "18500.00",
        "expenses": "6886.70",
        "balance": "11613.30",
        "savings_rate_percent": "62.77",
        "expenses_change_percent": "-52.37",
    }
    assert [m["month"] for m in stats["monthly"]] == ["2026-08", "2026-09", "2026-10", "2026-11"]
    assert stats["monthly"][-1]["partial"] is True
    assert stats["categories"][0]["category"] == "שכר דירה"
    assert stats["duplicates"][0]["description"] == "נטפליקס"


def test_insights_run_the_agent_in_a_fresh_session(make_client) -> None:
    client, llm = make_client([text("- ההוצאות באוקטובר ירדו לעומת ספטמבר.")])
    session_id = client.post("/api/session/sample").json()["session_id"]
    body = client.post(f"/api/session/{session_id}/insights").json()
    assert body["ok"] is True
    assert body["text"].startswith("- ההוצאות")
    assert server.store.get(session_id).session.history == []


def test_stats_for_a_single_partial_month(make_client) -> None:
    client, _ = make_client([])
    csv = "date,description,amount,category,kind\n2026-10-01,פיצה,150,מסעדות,expense\n"
    session_id = client.post("/api/session/upload", files={"file": ("a.csv", csv.encode(), "text/csv")}).json()["session_id"]
    stats = client.get(f"/api/session/{session_id}/stats").json()
    assert stats["analysis_month"] == "2026-10"
    assert stats["analysis_month_partial"] is True
    assert stats["previous_month"] is None
    assert stats["kpis"]["savings_rate_percent"] is None
