"""Provider-neutral model interface, plus the Gemini implementation.

agent.py and tools.py must not import a provider SDK. All google-genai calls stay here.
"""

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from google import genai
from google.genai import types

from config import Config

# Spec requires 0.2. Gemini 3.6 and newer accept this value and ignore it
# (sampling deprecation on ai.google.dev). A future model may reject it.
TEMPERATURE = 0.2
TIMEOUT_MS = 30_000
logger = logging.getLogger(__name__)

# When a model is overloaded (rate limit, 5xx, network): retry it once after 1s,
# then move to the next model in Config.models. If every model failed, wait 2s
# and go through the list one more time. Then give up with LLMError.
SAME_MODEL_RETRY_SECONDS = 1
EXTRA_ROUND_WAITS = (2,)
# A model that just failed is skipped for a while. One question needs several
# model calls, so without this every call would wait for the same stuck model.
# When the provider says how long to wait (a quota error), that time is used.
COOLDOWN_SECONDS = 120


class LLMError(Exception):
    """The model call failed. The message is safe to print: it never contains the API key."""


@dataclass(frozen=True)
class ToolCall:
    """A tool the model asked to run. This code does not run it."""

    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class ToolSpec:
    """A tool definition sent to the model. parameters is a JSON schema."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class Message:
    """One history item.

    For a model turn that requested tools, keep `raw` and send it back unchanged.
    Gemini needs the original content, including thought signatures, on the next call.
    """

    role: Literal["user", "assistant", "tool"]
    content: str | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    raw: Any = None


@dataclass
class LLMResponse:
    """Provider-neutral model result. model is the model that actually answered."""

    text: str | None
    tool_calls: list[ToolCall]
    raw: Any
    model: str | None = None


class LLMClient(Protocol):
    """The only model API the rest of the program depends on."""

    def generate(
        self,
        history: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
    ) -> LLMResponse:
        """Send the conversation and the tool definitions. Return text and any tool requests."""


class GeminiClient:
    """Gemini implementation of LLMClient, using the official google-genai SDK."""

    def __init__(self, config: Config) -> None:
        self._model = config.model
        self._models = config.models
        self._api_key = config.api_key
        self._skip_until: dict[str, float] = {}  # model -> time.monotonic() value
        self._client = genai.Client(
            api_key=config.api_key,
            http_options=types.HttpOptions(timeout=TIMEOUT_MS),
        )

    def __repr__(self) -> str:
        return f"GeminiClient(models={self._models!r})"

    def generate(
        self,
        history: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
    ) -> LLMResponse:
        """Send the conversation and any tool declarations.

        Declarations describe tools. This client never runs them: the SDK receives
        function declarations rather than Python functions, and automatic execution
        is turned off. A returned tool request is only parsed into LLMResponse.
        """
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": TEMPERATURE,
            "tools": _tool_payload(tools),
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        # AUTO lets the model choose a function call or plain text. It does not run the function.
        if tools:
            config_kwargs["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.AUTO,
                )
            )
        config = types.GenerateContentConfig(**config_kwargs)
        contents = _history_to_contents(history)
        last_error: Exception | None = None
        for round_index in range(len(EXTRA_ROUND_WAITS) + 1):
            if round_index > 0:
                time.sleep(EXTRA_ROUND_WAITS[round_index - 1])
            for model in self._available_models():
                try:
                    response = self._call_model(model, contents, config)
                except _ModelUnavailable as unavailable:
                    last_error = unavailable.cause
                    wait = _retry_delay(unavailable.cause) or COOLDOWN_SECONDS
                    self._skip_until[model] = time.monotonic() + wait
                    logger.info("model %s unavailable (%s), trying the next one", model, unavailable.cause)
                    continue
                if model != self._model:
                    logger.info("answered by fallback model %s", model)
                response.model = model
                return response
        detail = _safe_message(last_error, self._api_key) if last_error else "הקריאה למודל נכשלה."
        raise LLMError(detail)

    def _available_models(self) -> list[str]:
        """Models that did not fail recently, in order. If all of them did, try them all."""
        now = time.monotonic()
        ready = [model for model in self._models if self._skip_until.get(model, 0.0) <= now]
        return ready or list(self._models)

    def _call_model(self, model: str, contents: list[types.Content], config: Any) -> LLMResponse:
        """One model, with one retry. Raises _ModelUnavailable to move to the next model."""
        for attempt in range(2):
            try:
                response = self._client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
                return _to_response(response)
            except Exception as exc:
                if _is_model_missing(exc):
                    # A wrong or retired fallback name should not block the others.
                    raise _ModelUnavailable(exc) from None
                if not _is_retryable(exc):
                    if _is_provider_error(exc):
                        raise LLMError(_safe_message(exc, self._api_key)) from None
                    raise
                if _is_timeout(exc):
                    # A model that hung for the whole timeout will likely hang again.
                    # Retrying it would double the wait, so move to the next model now.
                    raise _ModelUnavailable(exc) from None
                if (_retry_delay(exc) or 0) > SAME_MODEL_RETRY_SECONDS:
                    # The quota is used up and the provider said to wait longer than we would.
                    raise _ModelUnavailable(exc) from None
                if attempt == 0:
                    time.sleep(SAME_MODEL_RETRY_SECONDS)
                    continue
                raise _ModelUnavailable(exc) from None
        raise AssertionError("unreachable")


class _ModelUnavailable(Exception):
    """This model is overloaded or missing right now. Try the next one."""

    def __init__(self, cause: Exception) -> None:
        self.cause = cause
        super().__init__(str(cause))


def _tool_payload(tools: list[ToolSpec]) -> list[types.Tool] | None:
    if not tools:
        return None
    declarations = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description,
            parameters_json_schema=tool.parameters,
        )
        for tool in tools
    ]
    return [types.Tool(function_declarations=declarations)]


def _history_to_contents(history: list[Message]) -> list[types.Content]:
    contents: list[types.Content] = []
    previous_was_tool = False
    for message in history:
        is_tool = message.role == "tool" and message.raw is None
        if message.raw is not None:
            contents.append(message.raw)
        elif is_tool:
            # All results for one model turn go back together in one content,
            # as Gemini expects for parallel function calls.
            part = _tool_result_part(message)
            if previous_was_tool:
                contents[-1].parts.append(part)
            else:
                contents.append(types.Content(role="user", parts=[part]))
        else:
            role = "model" if message.role == "assistant" else "user"
            contents.append(
                types.Content(
                    role=role,
                    parts=[types.Part.from_text(text=message.content or "")],
                )
            )
        previous_was_tool = is_tool
    return contents


def _tool_result_part(message: Message) -> types.Part:
    payload = _tool_result_payload(message.content)
    return types.Part(
        function_response=types.FunctionResponse(
            name=message.tool_name or "",
            response=payload,
            id=message.tool_call_id,
        )
    )


def _tool_result_payload(content: str | None) -> dict[str, Any]:
    if not content:
        return {}
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return {"result": content}
    if isinstance(parsed, dict):
        return parsed
    return {"result": parsed}


def _to_response(response: Any) -> LLMResponse:
    tool_calls: list[ToolCall] = []
    text_parts: list[str] = []
    raw = None
    saw_parts = False
    candidates = getattr(response, "candidates", None) or []
    if candidates and candidates[0].content is not None:
        raw = candidates[0].content
        saw_parts = True
        for part in candidates[0].content.parts or []:
            function_call = getattr(part, "function_call", None)
            if function_call is not None and function_call.name:
                tool_calls.append(
                    ToolCall(
                        id=function_call.id or "",
                        name=function_call.name,
                        args=_plain(function_call.args or {}),
                    )
                )
            text_parts.extend(_part_text(part))
    # One answer may arrive split into parts, even in the middle of a word.
    text = "".join(text_parts).strip() or None
    # response.text logs a warning when a function call is present. Use it only
    # for a response that has no parts, such as a simple test double.
    if text is None and not saw_parts and not tool_calls:
        text = _response_text_property(response)
    return LLMResponse(text=text, tool_calls=tool_calls, raw=raw)


def _part_text(part: Any) -> list[str]:
    """Visible text on one part. Thought text stays internal and is not shown."""
    if getattr(part, "thought", None) is True:
        return []
    value = getattr(part, "text", None)
    if not isinstance(value, str):
        return []
    return [value]


def _response_text_property(response: Any) -> str | None:
    try:
        text = response.text
    except (ValueError, AttributeError):
        return None
    if text is None:
        return None
    stripped = str(text).strip()
    return stripped or None


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "items"):
        return {str(key): _plain(item) for key, item in value.items()}
    return value


def _is_retryable(exc: Exception) -> bool:
    """Rate limits, server errors, and network failures are retried. Bad requests are not."""
    code = getattr(exc, "code", None)
    if isinstance(code, int) and (code == 429 or 500 <= code <= 599):
        return True
    status = str(getattr(exc, "status", "") or "").upper()
    if status in {"RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED", "INTERNAL", "ABORTED"}:
        return True
    return type(exc).__module__.startswith(("httpx", "httpcore")) or isinstance(
        exc, (TimeoutError, ConnectionError)
    )


def _is_timeout(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    return (
        code == 504
        or status == "DEADLINE_EXCEEDED"
        or isinstance(exc, TimeoutError)
        or "timeout" in type(exc).__name__.casefold()
    )


def _retry_delay(exc: Exception) -> float | None:
    """Seconds the provider asked us to wait (RetryInfo in a quota error), if it said so."""
    details = getattr(exc, "details", None)
    error = details.get("error", details) if isinstance(details, dict) else {}
    items = error.get("details") if isinstance(error, dict) else None
    for item in items if isinstance(items, list) else []:
        delay = item.get("retryDelay") if isinstance(item, dict) else None
        if isinstance(delay, str) and delay.endswith("s"):
            try:
                return float(delay[:-1])
            except ValueError:
                return None
    return None


def _is_model_missing(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    return code == 404 or status == "NOT_FOUND"


def _is_provider_error(exc: Exception) -> bool:
    return type(exc).__module__.startswith(("google.genai", "httpx", "httpcore"))


def _safe_message(exc: Exception, api_key: str) -> str:
    text = str(exc)
    if api_key:
        text = text.replace(api_key, "***")
    return f"הקריאה למודל נכשלה: {text}"
