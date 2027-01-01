"""
Gemini-powered streaming AI assistant & per-IP rate limiter for Ask Fischer Labs.

Uses the official modern `google-genai` SDK (`from google import genai`).
"""

from collections import defaultdict, deque
import json
import logging
import os
import re
import threading
import time
from typing import Iterator

from google import genai
from google.genai import types

from services.knowledge_base import SYSTEM_INSTRUCTION

logger = logging.getLogger("fischer_labs.ai")

DEFAULT_MODEL = "gemini-helium"
DEFAULT_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-4-hydrogen")
DEFAULT_THINKING_LEVEL = "minimal"
MAX_OUTPUT_TOKENS = 1200
MAX_HISTORY_TURNS = 4
MAX_HISTORY_CHARS = 600

# Rate limits per IP
MINUTE_LIMIT = 12
HOUR_LIMIT = 60

_rate_lock = threading.Lock()
_ip_minute_hits: dict[str, deque[float]] = defaultdict(deque)
_ip_hour_hits: dict[str, deque[float]] = defaultdict(deque)

_client_lock = threading.Lock()
_cached_client: genai.Client | None = None
_cached_key: str = ""

_WAITLIST_INTENT_RE = re.compile(
    r"("
    r"download|play\s*store|app\s*store|apk|install|early\s*access|waitlist|"
    r"launch\s*date|when\s*(is|will|does).*launch|release\s*date|kab\s*launch|"
    r"kab\s*aayega|kobe\s*launch|cert\s*id|certificate|verify\s*(my|a)?\s*cert|"
    r"qr\s*code|scan\s*qr|beta|sign\s*up|notify\s*me|link\s*do|download\s*link"
    r")",
    re.IGNORECASE,
)


def get_model_name() -> str:
    return (os.getenv("GEMINI_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def get_model_chain() -> list[str]:
    primary = get_model_name()
    raw_fallbacks = os.getenv("GEMINI_FALLBACK_MODELS", "")
    if raw_fallbacks.strip():
        fallbacks = [m.strip() for m in raw_fallbacks.split(",") if m.strip()]
    else:
        fallbacks = list(DEFAULT_FALLBACK_MODELS)
    chain = [primary]
    for model in fallbacks:
        if model and model not in chain:
            chain.append(model)
    return chain


def is_ai_configured() -> bool:
    return bool((os.getenv("GEMINI_API_KEY") or "").strip())


def _get_client() -> genai.Client:
    global _cached_client, _cached_key
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured on the server.")
    with _client_lock:
        if _cached_client is None or _cached_key != api_key:
            _cached_client = genai.Client(api_key=api_key)
            _cached_key = api_key
        return _cached_client


def check_rate_limit(client_ip: str) -> tuple[bool, str]:
    """Check per-IP rate limits (12/min, 60/hr). Returns (allowed, error_message)."""
    now = time.monotonic()
    with _rate_lock:
        m_q = _ip_minute_hits[client_ip]
        while m_q and now - m_q[0] > 60.0:
            m_q.popleft()

        h_q = _ip_hour_hits[client_ip]
        while h_q and now - h_q[0] > 3600.0:
            h_q.popleft()

        if len(m_q) >= MINUTE_LIMIT:
            return False, "You've sent too many questions in a minute. Please pause briefly and try again."
        if len(h_q) >= HOUR_LIMIT:
            return False, "Hourly question limit reached. Please come back in a bit or join Early Access below."

        m_q.append(now)
        h_q.append(now)
        return True, ""


def should_show_waitlist_cta(user_message: str, assistant_reply: str) -> bool:
    if _WAITLIST_INTENT_RE.search(user_message):
        return True
    reply_lower = assistant_reply.lower()
    if "early access" in reply_lower or "waitlist" in reply_lower:
        if any(k in reply_lower for k in ("active development", "coming soon", "at launch", "not live yet", "pre-launch")):
            return True
    return False


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def build_contents(message: str, history: list[dict]) -> list[types.Content]:
    contents: list[types.Content] = []
    # Keep at most the last 4 turns (8 messages max if paired, or last 4 entries if flat)
    recent = history[-(MAX_HISTORY_TURNS * 2):] if history else []
    for item in recent:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).strip().lower()
        text = str(item.get("text") or item.get("content") or "").strip()
        if not text:
            continue
        if len(text) > MAX_HISTORY_CHARS:
            text = text[:MAX_HISTORY_CHARS]
        if role == "user":
            gemini_role = "user"
        elif role in ("assistant", "model"):
            gemini_role = "model"
        else:
            continue
        contents.append(types.Content(role=gemini_role, parts=[types.Part(text=text)]))

    contents.append(types.Content(role="user", parts=[types.Part(text=message)]))
    return contents


def _build_config(include_thinking: bool = True) -> types.GenerateContentConfig:
    kwargs: dict = {
        "system_instruction": SYSTEM_INSTRUCTION,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "temperature": 0.4,
    }
    if include_thinking:
        level = (os.getenv("GEMINI_THINKING_LEVEL") or DEFAULT_THINKING_LEVEL).strip().upper()
        thinking_cls = getattr(types, "ThinkingConfig", None)
        if thinking_cls is not None and level in ("MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"):
            level_enum = getattr(types, "ThinkingLevel", None)
            resolved = getattr(level_enum, level, level) if level_enum is not None else level
            kwargs["thinking_config"] = thinking_cls(thinking_level=resolved)
    return types.GenerateContentConfig(**kwargs)


def _stream_single_model(
    client: genai.Client,
    model_name: str,
    contents: list[types.Content],
    include_thinking: bool,
) -> Iterator[str]:
    config = _build_config(include_thinking=include_thinking)
    response_stream = client.models.generate_content_stream(
        model=model_name,
        contents=contents,
        config=config,
    )
    for chunk in response_stream:
        text = getattr(chunk, "text", None)
        if text:
            yield text


def stream_ask_sse(message: str, history: list[dict]) -> Iterator[str]:
    """Stream SSE events: `token`, `done`, or `error`, with model fallback."""
    if not is_ai_configured():
        yield _sse(
            "error",
            {
                "message": (
                    "Ask Fischer Labs is finishing setup right now. "
                    "In the meantime, explore the page below or join CamScore Early Access!"
                )
            },
        )
        return

    model_chain = get_model_chain()
    contents = build_contents(message, history)

    try:
        client = _get_client()
    except Exception as exc:
        logger.error("Gemini client init error: %s", exc)
        yield _sse(
            "error",
            {"message": "Sorry, I couldn't initialize our AI guide just now. Please try again shortly."},
        )
        return

    last_exc: Exception | None = None
    for candidate_model in model_chain:
        chunks_out: list[str] = []
        # Try with minimal thinking_config first, then without if the model rejects it.
        for include_thinking in (True, False):
            try:
                for text in _stream_single_model(client, candidate_model, contents, include_thinking):
                    chunks_out.append(text)
                    yield _sse("token", {"text": text})
                if chunks_out:
                    full_text = "".join(chunks_out)
                    yield _sse(
                        "done",
                        {"show_waitlist_cta": should_show_waitlist_cta(message, full_text)},
                    )
                    return
                logger.warning("Gemini model=%s (thinking=%s) returned empty output", candidate_model, include_thinking)
                # Empty output is often thinking-budget exhaustion; try next model without retrying same empty mode
                break
            except Exception as exc:
                last_exc = exc
                err_lower = str(exc).lower()
                logger.warning(
                    "Gemini model=%s (thinking=%s) failed (%s): %s",
                    candidate_model,
                    include_thinking,
                    type(exc).__name__,
                    exc,
                )
                # If we already streamed partial tokens to the user, don't splice a second model mid-sentence.
                if chunks_out:
                    yield _sse(
                        "error",
                        {"message": "The response was interrupted. Please ask again in a moment."},
                    )
                    return
                # Retry same model without thinking_config only if the config parameter itself looks rejected.
                if include_thinking and any(k in err_lower for k in ("thinking", "invalid_argument", "unsupported", "unknown field")):
                    continue
                # Otherwise move on to the next fallback model immediately.
                break

    err_text = str(last_exc).lower() if last_exc else ""
    if any(k in err_text for k in ("quota", "429", "503", "resource_exhausted", "unavailable", "overloaded", "high demand")):
        user_msg = "Our AI guide is busy right now due to high traffic. Please try again in a few seconds."
    else:
        user_msg = "Sorry, I couldn't reach our AI guide just now. Please try again in a moment."
    yield _sse("error", {"message": user_msg})
