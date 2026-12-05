"""The AI model ClaimTrail's agents use, built with Pydantic AI on any OpenAI-compatible gateway.

Configuration (all in the .env file in the project folder, see .env.example):
    LLM_API_KEY    the key (EURI_API_KEY is accepted too, for the Euri gateway)
    LLM_BASE_URL   the gateway's OpenAI-compatible URL (EURI_BASE_URL accepted; default: Euri)
    LLM_MODELS     comma-separated, tried in order: if one fails, Pydantic AI's FallbackModel tries the next
                   (EURI_MODELS accepted)

Transient failures (rate limit, 5xx, network, timeout) are retried with a SHORT backoff; the total wait is bounded,
because this runs inside a web request: a person is staring at the "please wait" message.
"""
import asyncio
import os
import threading
import time
from functools import cache

from dotenv import find_dotenv, load_dotenv
from openai import AsyncOpenAI
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

# These two exist only in some Pydantic AI versions: import them if present instead of crashing at import time.
try:
    from pydantic_ai.exceptions import ModelAPIError  # connection problems, timeouts (newer versions)
except ImportError:  # pragma: no cover
    ModelAPIError = ModelHTTPError
try:
    from pydantic_ai.exceptions import FallbackExceptionGroup  # every model in the chain failed
except ImportError:  # pragma: no cover
    FallbackExceptionGroup = ExceptionGroup

load_dotenv(find_dotenv(usecwd=True))


def _env(*names, default=None):
    """First non-empty environment variable among `names`."""
    for n in names:
        if os.getenv(n):
            return os.getenv(n)
    return default


BASE_URL = _env("LLM_BASE_URL", "EURI_BASE_URL", default="https://api.euron.one/api/v1/euri")
API_KEY = _env("LLM_API_KEY", "EURI_API_KEY")
MODELS = [m.strip() for m in _env("LLM_MODELS", "EURI_MODELS",
                                  default="euri-auto,gemini-2.5-flash,gpt-5.4-mini").split(",") if m.strip()]

READY = bool(API_KEY)
NO_KEY = "No AI key set. Put LLM_API_KEY in the .env file (see .env.example), then restart: python start_integration.py"

# temperature 0: the same e-mail must give the same reading every time (this is money).
SETTINGS = ModelSettings(temperature=0.0, timeout=45.0)

RETRY_WAITS = [2, 5, 10]                      # at most ~17 s of waiting per call
TRANSIENT_HTTP = {408, 409, 425, 429, 500, 502, 503, 504}
CALL_TIMEOUT = 150                            # hard limit for one agent run, the fallback chain included


@cache
def model():
    """Build and cache the model chain once."""
    if not READY:
        raise RuntimeError(NO_KEY)
    client = AsyncOpenAI(api_key=API_KEY, base_url=BASE_URL, timeout=45.0, max_retries=0)  # FallbackModel does the failover
    provider = OpenAIProvider(openai_client=client)
    chain = [OpenAIChatModel(name, provider=provider) for name in MODELS]
    return chain[0] if len(chain) == 1 else FallbackModel(*chain)


# One background event loop shared by every call (Flask handles requests in threads; Pydantic AI is async).
_loop = asyncio.new_event_loop()
threading.Thread(target=_loop.run_forever, daemon=True, name="claimtrail-loop").start()


def _transient(e: BaseException) -> bool:
    """True if retrying later can help: rate limits, server errors, network problems, timeouts."""
    if isinstance(e, (FallbackExceptionGroup, ExceptionGroup)):
        return all(_transient(sub) for sub in e.exceptions)
    if isinstance(e, ModelHTTPError):
        return e.status_code in TRANSIENT_HTTP
    return isinstance(e, (ModelAPIError, asyncio.TimeoutError, TimeoutError, ConnectionError))


def run(agent, prompt: str):
    """Run a Pydantic AI agent synchronously; retry transient failures a few times, then raise."""
    for wait in [*RETRY_WAITS, None]:
        try:
            return asyncio.run_coroutine_threadsafe(agent.run(prompt), _loop).result(timeout=CALL_TIMEOUT)
        except Exception as e:
            if wait is None or not _transient(e):
                raise
            time.sleep(wait)
