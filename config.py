"""Load settings from the environment."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Measured on the free tier, 2026-12-13: flash-lite answers in about half a second,
# while 3.6 and 3.8 allow only 20 requests a day each (one question uses about 3),
# and 3.6 sometimes hung until the timeout.
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Free-tier models with function calling, tried in order when the main model is
# overloaded (checked on aistudio.google.com/docs/models, 2026-11-26).
DEFAULT_FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-3.6-flash")
_ENV_PATH = Path(__file__).resolve().parent / ".env"


class ConfigError(Exception):
    """Raised when required settings are missing."""


@dataclass(frozen=True)
class Config:
    """Runtime settings. The API key must never be printed."""

    api_key: str
    model: str
    fallback_models: tuple[str, ...] = ()

    @property
    def models(self) -> tuple[str, ...]:
        """The main model first, then each fallback once, in order."""
        return tuple(dict.fromkeys((self.model, *self.fallback_models)))


def load_config() -> Config:
    """Load the API key and model name. Fail with a clear message if the key is missing."""
    load_dotenv(_ENV_PATH)
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    fallback_models = _model_list(os.environ.get("GEMINI_FALLBACK_MODELS"))
    if not api_key:
        raise ConfigError(
            "חסר מפתח API. צרו קובץ .env לפי .env.example "
            "והגדירו בו את GEMINI_API_KEY. אל תכתבו את המפתח בקוד."
        )
    return Config(api_key=api_key, model=model, fallback_models=fallback_models)


def _model_list(raw: str | None) -> tuple[str, ...]:
    """Comma-separated model names. Not set: the defaults. Set to "none": no fallback."""
    if raw is None or not raw.strip():
        return DEFAULT_FALLBACK_MODELS
    if raw.strip().casefold() == "none":
        return ()
    return tuple(name.strip() for name in raw.split(",") if name.strip())
