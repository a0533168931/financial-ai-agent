"""Tests for parsing Gemini function calls. These tests never call the API."""

from types import SimpleNamespace

from google.genai import types

from config import Config
from llm import GeminiClient, Message, ToolSpec, _to_response
from tools import spending_by_category_tool


class _FunctionCallResponse:
    """A stand-in for a Gemini response whose only content is a function call.

    The real SDK raises ValueError from `.text` in that situation.
    """

    def __init__(self, parts: list[object]) -> None:
        self.candidates = [SimpleNamespace(content=SimpleNamespace(parts=parts))]

    @property
    def text(self) -> str:
        raise AssertionError("response.text warns when the response contains a function call")


class _TextResponse:
    """A response double that only exposes the .text property."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.candidates = []


def test_native_function_call_is_parsed() -> None:
    part = types.Part.from_function_call(
        name="spending_by_category",
        args={"month": "2026-10", "kind": "expense"},
    )
    assert part.function_call is not None
    part.function_call.id = "call-1"
    response = _FunctionCallResponse([part])
    parsed = _to_response(response)
    assert parsed.text is None
    assert parsed.raw is response.candidates[0].content
    assert len(parsed.tool_calls) == 1
    call = parsed.tool_calls[0]
    assert call.id == "call-1"
    assert call.name == "spending_by_category"
    assert call.args == {"month": "2026-10", "kind": "expense"}


def test_text_part_is_read_without_touching_response_text() -> None:
    part = types.Part(text="שלום")

    class PartsResponse:
        candidates = [SimpleNamespace(content=SimpleNamespace(parts=[part]))]

        @property
        def text(self) -> str:
            raise AssertionError("response.text should not be used when parts exist")

    parsed = _to_response(PartsResponse())
    assert parsed.text == "שלום"
    assert parsed.tool_calls == []


def test_text_response_has_no_tool_call() -> None:
    parsed = _to_response(_TextResponse("שלום"))
    assert parsed.text == "שלום"
    assert parsed.tool_calls == []


def test_generate_sends_declaration_and_disables_sdk_execution(monkeypatch) -> None:
    part = types.Part.from_function_call(
        name="spending_by_category",
        args={"month": "2026-10"},
    )
    captured: dict[str, object] = {}

    class FakeModels:
        def generate_content(self, **kwargs: object) -> _FunctionCallResponse:
            captured.update(kwargs)
            return _FunctionCallResponse([part])

    class FakeGenaiClient:
        def __init__(self, **kwargs: object) -> None:
            self.models = FakeModels()
            self.kwargs = kwargs

    monkeypatch.setattr("llm.genai.Client", FakeGenaiClient)
    client = GeminiClient(Config(api_key="test-key-not-real", model="gemini-3.6-flash"))
    parsed = client.generate(
        history=[Message(role="user", content="כמה הוצאתי על מסעדות באוקטובר?")],
        tools=[spending_by_category_tool()],
        system_prompt="system",
    )
    config = captured["config"]
    assert config.automatic_function_calling.disable is True
    assert config.tool_config.function_calling_config.mode == types.FunctionCallingConfigMode.AUTO
    declaration = config.tools[0].function_declarations[0]
    assert isinstance(declaration, types.FunctionDeclaration)
    assert declaration.name == "spending_by_category"
    assert declaration.parameters_json_schema["properties"]["kind"]["enum"] == [
        "expense",
        "income",
    ]
    assert parsed.tool_calls[0].name == "spending_by_category"
    assert parsed.tool_calls[0].args == {"month": "2026-10"}
    assert captured["model"] == "gemini-3.6-flash"


def test_generate_without_tools_still_returns_text(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeModels:
        def generate_content(self, **kwargs: object) -> _TextResponse:
            captured.update(kwargs)
            return _TextResponse("החיבור למודל עובד.")

    class FakeGenaiClient:
        def __init__(self, **kwargs: object) -> None:
            self.models = FakeModels()

    monkeypatch.setattr("llm.genai.Client", FakeGenaiClient)
    client = GeminiClient(Config(api_key="test-key-not-real", model="gemini-3.6-flash"))
    parsed = client.generate(
        history=[Message(role="user", content="בדיקה")],
        tools=[],
        system_prompt="system",
    )
    config = captured["config"]
    assert parsed.text == "החיבור למודל עובד."
    assert parsed.tool_calls == []
    assert config.tools is None
    assert config.automatic_function_calling.disable is True
    assert config.tool_config is None


def test_tool_results_of_one_turn_are_sent_in_one_content() -> None:
    from llm import Message, _history_to_contents

    history = [
        Message(role="user", content="שאלה"),
        Message(role="tool", content='{"success": true}', tool_call_id="a", tool_name="t1"),
        Message(role="tool", content='{"success": false}', tool_call_id="b", tool_name="t2"),
        Message(role="assistant", content="תשובה"),
    ]
    contents = _history_to_contents(history)
    assert [c.role for c in contents] == ["user", "user", "model"]
    responses = [part.function_response for part in contents[1].parts]
    assert [(r.name, r.id) for r in responses] == [("t1", "a"), ("t2", "b")]
    assert responses[1].response == {"success": False}


class _ApiError(Exception):
    """Looks like a google-genai API error: it has a numeric code and a status."""

    def __init__(self, code: int, status: str) -> None:
        super().__init__(f"{code} {status}")
        self.code = code
        self.status = status


def _client_with(monkeypatch, outcomes: dict[str, list], fallbacks=("backup-1", "backup-2")):
    """A GeminiClient whose fake SDK returns, per model, the next outcome in its list."""
    calls: list[str] = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append(model)
            item = outcomes[model].pop(0) if outcomes.get(model) else _ApiError(503, "UNAVAILABLE")
            if isinstance(item, Exception):
                raise item
            return _TextResponse(item)

    class FakeGenaiClient:
        def __init__(self, **kwargs) -> None:
            self.models = FakeModels()

    monkeypatch.setattr("llm.genai.Client", FakeGenaiClient)
    monkeypatch.setattr("llm.time.sleep", lambda seconds: None)
    client = GeminiClient(Config(api_key="k", model="main", fallback_models=fallbacks))
    return client, calls


def _ask(client):
    return client.generate([Message(role="user", content="שאלה")], [], "system")


def test_overloaded_main_model_is_retried_once_then_fallback_answers(monkeypatch) -> None:
    client, calls = _client_with(
        monkeypatch,
        {"main": [_ApiError(503, "UNAVAILABLE"), _ApiError(503, "UNAVAILABLE")], "backup-1": ["תשובה"]},
    )
    response = _ask(client)
    assert response.text == "תשובה"
    assert response.model == "backup-1"
    assert calls == ["main", "main", "backup-1"]


def test_main_model_recovers_on_its_retry(monkeypatch) -> None:
    client, calls = _client_with(monkeypatch, {"main": [_ApiError(429, "RESOURCE_EXHAUSTED"), "בסדר"]})
    response = _ask(client)
    assert response.model == "main"
    assert calls == ["main", "main"]


def test_second_fallback_is_used_when_the_first_is_also_busy(monkeypatch) -> None:
    client, calls = _client_with(monkeypatch, {"backup-2": ["מהגיבוי השני"]})
    response = _ask(client)
    assert response.model == "backup-2"
    assert calls == ["main", "main", "backup-1", "backup-1", "backup-2"]


def test_missing_model_is_skipped_without_retry(monkeypatch) -> None:
    client, calls = _client_with(
        monkeypatch,
        {"main": [_ApiError(503, "UNAVAILABLE")] * 2, "backup-1": [_ApiError(404, "NOT_FOUND")], "backup-2": ["אוקיי"]},
    )
    assert _ask(client).model == "backup-2"
    assert calls == ["main", "main", "backup-1", "backup-2"]


def test_all_models_busy_gets_one_extra_round_then_llm_error(monkeypatch) -> None:
    import pytest

    from llm import LLMError

    client, calls = _client_with(monkeypatch, {})
    with pytest.raises(LLMError) as raised:
        _ask(client)
    assert len(calls) == 12  # 3 models x 2 attempts x 2 rounds
    assert "503" in str(raised.value)


def test_bad_request_is_not_hidden_by_fallback(monkeypatch) -> None:
    import pytest

    from llm import LLMError

    class FakeBadRequest(_ApiError):
        pass

    FakeBadRequest.__module__ = "google.genai.errors"
    client, calls = _client_with(monkeypatch, {"main": [FakeBadRequest(400, "INVALID_ARGUMENT")]})
    with pytest.raises(LLMError):
        _ask(client)
    assert calls == ["main"]


def test_fallback_list_comes_from_env(monkeypatch) -> None:
    from config import DEFAULT_FALLBACK_MODELS, load_config

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.6-flash")
    monkeypatch.delenv("GEMINI_FALLBACK_MODELS", raising=False)
    monkeypatch.setattr("config.load_dotenv", lambda path: None)
    assert load_config().fallback_models == DEFAULT_FALLBACK_MODELS
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "a, b ,gemini-3.6-flash")
    config = load_config()
    assert config.models == ("gemini-3.6-flash", "a", "b")
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "none")
    assert load_config().models == ("gemini-3.6-flash",)


def test_timeout_moves_to_the_next_model_without_retrying(monkeypatch) -> None:
    client, calls = _client_with(monkeypatch, {"main": [_ApiError(504, "DEADLINE_EXCEEDED")], "backup-1": ["מהיר"]})
    response = _ask(client)
    assert response.model == "backup-1"
    assert calls == ["main", "backup-1"]


class _QuotaError(_ApiError):
    """A 429 that says how long to wait, in the shape Gemini uses."""

    def __init__(self, delay: str) -> None:
        super().__init__(429, "RESOURCE_EXHAUSTED")
        self.details = {"error": {"code": 429, "details": [{"retryDelay": delay}]}}


def test_a_stuck_model_is_skipped_on_the_next_call(monkeypatch) -> None:
    client, calls = _client_with(
        monkeypatch, {"main": [_ApiError(504, "DEADLINE_EXCEEDED"), "חזרתי"], "backup-1": ["א", "ב"]}
    )
    _ask(client)
    _ask(client)
    assert calls == ["main", "backup-1", "backup-1"]


def test_a_skipped_model_is_used_again_after_the_cooldown(monkeypatch) -> None:
    from llm import COOLDOWN_SECONDS

    clock = [1000.0]
    client, calls = _client_with(
        monkeypatch, {"main": [_ApiError(504, "DEADLINE_EXCEEDED"), "חזרתי"], "backup-1": ["א"]}
    )
    monkeypatch.setattr("llm.time.monotonic", lambda: clock[0])
    _ask(client)
    clock[0] += COOLDOWN_SECONDS + 1
    assert _ask(client).model == "main"


def test_used_up_quota_is_not_retried_and_waits_as_long_as_asked(monkeypatch) -> None:
    clock = [1000.0]
    client, calls = _client_with(monkeypatch, {"main": [_QuotaError("80762s")], "backup-1": ["א", "ב"]})
    monkeypatch.setattr("llm.time.monotonic", lambda: clock[0])
    _ask(client)
    clock[0] += 3600
    _ask(client)
    assert calls == ["main", "backup-1", "backup-1"]


def test_when_every_model_is_cooling_down_they_are_still_tried(monkeypatch) -> None:
    client, calls = _client_with(monkeypatch, {"main": [_QuotaError("500s"), "עובד"]}, fallbacks=())
    assert _ask(client).text == "עובד"
    assert calls == ["main", "main"]


def test_answer_split_into_parts_is_joined_without_breaking_words() -> None:
    parts = [types.Part(text="מזג הא"), types.Part(text="וויר\n"), types.Part(text="שורה")]
    assert _to_response(_FunctionCallResponse(parts)).text == "מזג האוויר\nשורה"
