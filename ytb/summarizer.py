"""Summarize a video transcript with an OpenAI-compatible chat API.

The summary is produced by an **external** LLM endpoint (issue #5, phase
1). The endpoint is vendor neutral: any API that speaks the
OpenAI ``/chat/completions`` protocol can be used, nothing about a
specific vendor is hard-coded here.

Configuration (highest precedence first):

1. the environment variables ``YT_SUMMARY_BASE_URL``, ``YT_SUMMARY_MODEL``
   and ``YT_SUMMARY_API_KEY``,
2. a JSON config file with the keys ``base_url``, ``model`` and
   ``api_key``: ``config.json`` next to ``app.py`` first, then
   ``~/.yt-preview/config.json``,
3. otherwise the summarizer is **not configured** - which is its own
   state, not a crash and not an empty summary.

The API key is only ever read from the environment or from a config file.
It is never written into the repository, never logged and never echoed
back in a response, an error message or a stack trace.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

from ytb.transcript import (
    Deadline,
    FetchBroken,
    TranscriptError,
    fetch_transcript,
    log_detail,
)

# The transcript is sent to the model in one request. The cap only keeps a
# runaway transcript (or a small-context model) from producing an oversized
# request: 200,000 characters is about 47,000 tokens / 4.5 hours of speech,
# and a 74,000-character tutorial is summarized whole in ~13 s in practice.
# Lower it with ``max_transcript_chars`` when the configured model has a
# smaller context window. A transcript above the cap is truncated and the
# user is told (``transcriptTruncated``).
MAX_TRANSCRIPT_CHARS = 200000

# Reasoning models spend their tokens on the reasoning and can come back
# with an empty answer, so the budget is generous. 1024 was not enough in
# practice.
MAX_TOKENS = 4096
TEMPERATURE = 0.2
DEFAULT_TIMEOUT = 120
TRANSCRIPT_TIMEOUT = 25

# One overall budget for a whole request: the transcript fetch and the
# provider call together. Without it a request could pin a server thread
# for minutes (the transcript path alone makes up to five upstream calls).
OVERALL_DEADLINE_SECONDS = 90
# The transcript may not eat the whole budget: the provider call needs
# what is left.
TRANSCRIPT_BUDGET_SECONDS = 45

ENV_BASE_URL = "YT_SUMMARY_BASE_URL"
ENV_MODEL = "YT_SUMMARY_MODEL"
ENV_API_KEY = "YT_SUMMARY_API_KEY"
ENV_MAX_TRANSCRIPT_CHARS = "YT_SUMMARY_MAX_TRANSCRIPT_CHARS"

CONFIG_KEYS = ("base_url", "model", "api_key")
# Optional keys have a default and are never part of missing_parts().
OPTIONAL_CONFIG_KEYS = ("max_transcript_chars",)

# The summary cache: a summary is a paid request, so a video that was
# already summarized must not be billed twice.
MAX_CACHE_ENTRIES = 64

_CACHE: dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()


# ------------------------------------------------------------------ errors


class SummarizerError(RuntimeError):
    """Base class for every failure of the summarizer.

    ``state`` is what the API reports, ``status`` the HTTP status it is
    answered with and ``message`` the human readable text. The upstream
    status is kept separately so the API key can never leak into it.
    """

    state = "llm_upstream_error"
    status = 502
    message = "The summarizer failed."
    upstream_status = None

    def __init__(self, detail: str = ""):
        super().__init__(detail or self.message)
        # The technical detail belongs into the log, not into the answer:
        # the browser only ever sees the message of the state.
        self.detail = detail
        if detail:
            log_detail(f"{self.state}: {detail}")

    def payload(self) -> dict:
        body = {"state": self.state, "message": self.message}
        if self.upstream_status is not None:
            body["status"] = self.upstream_status
        return body


class NotConfigured(SummarizerError):
    state = "not_configured"
    status = 503
    message = "The summarizer is not configured."

    def __init__(self, user_message: str = "", detail: str = ""):
        super().__init__(detail)
        if user_message:
            # A curated message ("No summarizer API key configured."), not
            # a raw error.
            self.message = user_message


class LLMTimeout(SummarizerError):
    state = "llm_timeout"
    status = 504
    message = "The summarizer timed out. Try again."


class SummaryTimeout(SummarizerError):
    """The overall deadline of the request was over."""

    state = "timeout"
    status = 504
    message = "The request took too long. Try again."


class LLMUpstreamError(SummarizerError):
    state = "llm_upstream_error"
    status = 502
    message = "The summarizer provider returned an error."

    def __init__(self, detail: str = "", upstream_status: int | None = None):
        super().__init__(detail)
        self.upstream_status = upstream_status
        if upstream_status is not None:
            # The upstream status is a fact, not a secret: the key only
            # ever travels in the request header, never in the body.
            self.message = f"The summarizer provider returned {upstream_status}."


class LLMEmpty(SummarizerError):
    state = "llm_empty"
    status = 502
    message = "The summarizer returned an empty answer."


class LLMBadResponse(SummarizerError):
    state = "llm_bad_response"
    status = 502
    message = "The summarizer returned an unexpected answer."


class _HttpError(Exception):
    """The provider answered with a non-2xx status."""

    def __init__(self, status: int, body: str = ""):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class _UpstreamTimeout(Exception):
    """The provider did not answer in time."""


class _UpstreamUnreachable(Exception):
    """The provider could not be reached."""


# ------------------------------------------------------------------ config


def config_paths() -> list[str]:
    """The config files, most specific first."""
    if getattr(sys, "frozen", False):
        # A frozen build runs from a temporary extraction directory; the
        # config belongs next to the executable (portable install).
        app_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        app_dir = os.path.dirname(here)  # the directory app.py lives in
    return [
        os.path.join(app_dir, "config.json"),
        os.path.join(os.path.expanduser("~"), ".yt-preview", "config.json"),
    ]


def _read_config_file(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: data.get(key) for key in CONFIG_KEYS + OPTIONAL_CONFIG_KEYS
            if data.get(key)}


def _positive_int(value) -> int | None:
    """A positive whole number, or None when the value is not one.

    The environment always holds strings, a config file may hold a number;
    booleans are not numbers here.
    """
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _normalize_config(config: dict) -> dict:
    result = {key: (str(config[key]).strip() if config.get(key) else None)
              for key in CONFIG_KEYS}
    result["max_transcript_chars"] = _positive_int(
        config.get("max_transcript_chars"))
    return result


def load_file_config(paths: list[str] | None = None) -> dict:
    """The configuration stored in the config files, ignoring the environment.

    This is what the settings dialog edits: it must show what is saved in
    the files even when an environment variable currently overrides it.
    """
    paths = config_paths() if paths is None else paths
    config: dict = {}
    for path in paths:
        for key, value in _read_config_file(path).items():
            config.setdefault(key, value)
    return _normalize_config(config)


def load_config(env: dict | None = None, paths: list[str] | None = None) -> dict:
    """The summarizer configuration.

    The environment wins over the config files, ``config.json`` next to
    ``app.py`` wins over ``~/.yt-preview/config.json``. Every field is
    resolved on its own, so a file that only carries the model does not
    hide the key of the other file. ``max_transcript_chars`` is optional:
    ``None`` means the default cap, and an invalid value is ignored.
    """
    env = os.environ if env is None else env
    paths = config_paths() if paths is None else paths

    config: dict = {}
    for path in paths:
        for key, value in _read_config_file(path).items():
            config.setdefault(key, value)

    for env_name, key in ((ENV_BASE_URL, "base_url"),
                          (ENV_MODEL, "model"),
                          (ENV_API_KEY, "api_key"),
                          (ENV_MAX_TRANSCRIPT_CHARS, "max_transcript_chars")):
        value = env.get(env_name)
        if value and str(value).strip():
            config[key] = str(value).strip()

    return _normalize_config(config)


def config_file_path() -> str:
    """The config file the settings dialog reads and writes."""
    return config_paths()[0]


def save_config(values: dict, path: str | None = None) -> str:
    """Merge *values* into the user config file and return its path.

    Unknown keys already in the file are preserved. A blank ``api_key``
    keeps the stored key (the browser never receives it, so the user
    cannot retype it accidentally); clear the key by editing the file.
    Blank text fields and an invalid/empty ``max_transcript_chars``
    remove that key from the file. The write is atomic (temp file +
    replace) and the file is created with owner-only permissions where
    the platform supports it.
    """
    path = config_file_path() if path is None else path
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}

    for key in CONFIG_KEYS + OPTIONAL_CONFIG_KEYS:
        if key not in values:
            continue
        value = values[key]
        if key == "api_key":
            text = "" if value is None else str(value).strip()
            if text:
                data[key] = text
            # blank: keep whatever is already stored
        elif key == "max_transcript_chars":
            number = _positive_int(value)
            if number is None:
                data.pop(key, None)
            else:
                data[key] = number
        else:
            text = "" if value is None else str(value).strip()
            if text:
                data[key] = text
            else:
                data.pop(key, None)

    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    body = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if os.name == "nt":
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(body)
    else:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
    os.replace(tmp, path)
    return path


def missing_parts(config: dict) -> list[str]:
    """Which parts of the configuration are missing."""
    return [key for key in CONFIG_KEYS if not config.get(key)]


def _not_configured(config: dict) -> NotConfigured:
    missing = missing_parts(config)
    if missing == ["api_key"]:
        message = "No summarizer API key configured."
    elif missing == ["base_url"]:
        message = "No summarizer base URL configured."
    elif missing == ["model"]:
        message = "No summarizer model configured."
    else:
        names = ", ".join(missing)
        message = f"The summarizer is not configured (missing: {names})."
    return NotConfigured(message, detail=f"missing: {', '.join(missing)}")


# --------------------------------------------------------------------- http


def _http_post_json(url: str, payload: dict, headers: dict | None = None,
                    timeout: float = DEFAULT_TIMEOUT) -> str:
    """POST *payload* as JSON and return the answer as text."""
    body = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise _HttpError(exc.code, _safe_body(exc)) from exc
    except socket.timeout as exc:
        raise _UpstreamTimeout(str(exc)) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise _UpstreamTimeout(str(exc)) from exc
        raise _UpstreamUnreachable(str(exc)) from exc
    except (TimeoutError, OSError) as exc:
        raise _UpstreamUnreachable(str(exc)) from exc
    return raw.decode("utf-8", "replace")


def _safe_body(exc: urllib.error.HTTPError) -> str:
    """A short excerpt of an error body.

    The body is truncated because it can be arbitrarily long. It cannot
    contain the API key (the key is only ever sent in a header), but the
    excerpt is not logged or returned to the client either.
    """
    try:
        return exc.read().decode("utf-8", "replace")[:300]
    except Exception:  # noqa: BLE001 - the excerpt is a nicety
        return ""


# ---------------------------------------------------------------- the model


def normalize_base_url(base_url: str) -> str:
    """The base url, normalized.

    A base url **without** a path (``https://api.example.com``) gets the
    usual ``/v1`` appended, because every OpenAI-compatible endpoint lives
    under it. A base url **with** a path is used exactly as it was given
    (``http://host:8888/v1``, ``https://host/openai/v1``), so a provider
    with a different layout keeps working.
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return base
    parsed = urllib.parse.urlparse(base)
    if not parsed.path:
        base = base + "/v1"
    return base


def chat_url(base_url: str) -> str:
    """The chat completions url of a configured base url.

    The base url may be given with or without a ``/v1`` prefix: see
    ``normalize_base_url`` for the exact rule.
    """
    return normalize_base_url(base_url) + "/chat/completions"


def provider_name(base_url: str) -> str:
    """The base url, normalized, as it is reported to the user."""
    return normalize_base_url(base_url)


SYSTEM_PROMPT = (
    "You summarize YouTube video transcripts. Reply with ONLY a JSON "
    "object, no markdown and no text around it, in exactly this shape:\n"
    '{"key_points": ["a short sentence", "another short sentence"], '
    '"abstract": "a concise paragraph"}\n'
    "Rules: at most 7 key points, each one a short complete sentence; the "
    "abstract is 3 to 6 sentences and states what the video is about and "
    "what it teaches or shows; never invent facts that are not in the "
    "transcript; write in the language of the transcript."
)


def build_messages(text: str, title: str = "") -> list[dict]:
    """The chat messages for a transcript."""
    head = f"Video title: {title}\n\n" if title else ""
    user = (f"{head}Transcript:\n{text}\n\n"
            "Return the JSON object with the key points and the abstract.")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def cap_transcript(text: str, limit: int = MAX_TRANSCRIPT_CHARS) -> tuple[str, bool]:
    """Cap the transcript and say whether it was cut."""
    text = text or ""
    if len(text) <= limit:
        return text, False
    head = text[:limit]
    cut = head.rfind(" ")
    if cut > limit // 2:  # do not leave half a word at the end
        head = head[:cut]
    return head, True


def _strip_think(text: str) -> str:
    """Remove the reasoning block a reasoning model may add."""
    return re.sub(r"<\s*(think|thinking)\b[^>]*>.*?<\s*/\s*\1\s*>", "", text,
                  flags=re.S | re.I)


def _strip_fence(text: str) -> str:
    """Remove a ```json ... ``` fence."""
    text = text.strip()
    if not text.startswith("```"):
        return text
    text = re.sub(r"^```[a-zA-Z0-9_+-]*\s*", "", text)
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def parse_reply(content: str) -> tuple[list, str, bool]:
    """Parse the model's answer.

    Returns ``(key_points, abstract, structured_parse_failed)``. The model
    is asked for JSON; when the answer cannot be parsed as JSON the whole
    reply is used as the abstract and the failed parse is recorded.
    """
    text = _strip_think(content or "").strip()
    if not text:
        # The class message ("The summarizer returned an empty answer.")
        # is what the user sees; the detail goes into the log.
        raise LLMEmpty("the model returned no content")

    candidate = _strip_fence(text)
    data = None
    try:
        data = json.loads(candidate)
    except ValueError:
        # A model that answers with prose around the JSON object.
        start, end = candidate.find("{"), candidate.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(candidate[start:end + 1])
            except ValueError:
                data = None

    if data is None:
        # Not the JSON we asked for: salvage the whole reply as the
        # abstract and remember that the structured parse failed.
        return [], text, True
    if not isinstance(data, dict):
        raise LLMBadResponse("the model did not return a JSON object")

    key_points = []
    for item in data.get("key_points") or []:
        if isinstance(item, (str, int, float)):
            point = str(item).strip()
            if point:
                key_points.append(point)
    abstract = str(data.get("abstract") or "").strip()
    if not key_points and not abstract:
        raise LLMBadResponse("the model JSON had neither key points nor an abstract")
    return key_points, abstract, False


def summarize_transcript(text: str, title: str = "",
                         config: dict | None = None,
                         timeout: float = DEFAULT_TIMEOUT,
                         deadline: Deadline | None = None) -> dict:
    """Ask the configured provider for a summary of *text*.

    Returns ``{"key_points", "abstract", "provider", "model",
    "transcriptTruncated"}`` or raises a ``SummarizerError``.
    """
    config = load_config() if config is None else config
    missing = missing_parts(config)
    if missing:
        raise _not_configured(config)

    if deadline is not None and deadline.expired():
        raise SummaryTimeout(f"the deadline of {deadline.seconds:g}s is over")

    limit = (_positive_int(config.get("max_transcript_chars"))
             or MAX_TRANSCRIPT_CHARS)
    capped, truncated = cap_transcript(text, limit)
    payload = {
        "model": config["model"],
        "messages": build_messages(capped, title),
        "max_tokens": MAX_TOKENS,
        "temperature": TEMPERATURE,
    }
    headers = {"Authorization": "Bearer " + config["api_key"]}
    call_timeout = timeout if deadline is None else deadline.slice(timeout)

    try:
        raw = _http_post_json(chat_url(config["base_url"]), payload, headers,
                               call_timeout)
    except _UpstreamTimeout as exc:
        raise LLMTimeout(f"the summarizer timed out: {exc}") from exc
    except _UpstreamUnreachable as exc:
        raise LLMUpstreamError(f"could not reach the summarizer: {exc}") from exc
    except _HttpError as exc:
        # The upstream status is reported, never the key: the key only
        # ever travels in the request header.
        raise LLMUpstreamError(
            f"the summarizer provider returned HTTP {exc.status}",
            upstream_status=exc.status,
        ) from exc

    try:
        envelope = json.loads(raw)
    except ValueError as exc:
        raise LLMBadResponse("the summarizer answer was not JSON") from exc
    if not isinstance(envelope, dict):
        raise LLMBadResponse("the summarizer answer was not a JSON object")

    choices = envelope.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMBadResponse("the summarizer answer had no choices")
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") or {}
    content = message.get("content")
    if content is None:
        content = first.get("text")
    if not isinstance(content, str):
        content = ""

    key_points, abstract, parse_failed = parse_reply(content)

    result = {
        "key_points": key_points,
        "abstract": abstract,
        "provider": provider_name(config["base_url"]),
        "model": config["model"],
        "transcriptTruncated": truncated,
    }
    if parse_failed:
        # Honest about it: the answer was not the JSON that was asked for.
        result["structuredParseFailed"] = True
    return result


# ------------------------------------------------------------------- cache


def clear_cache() -> None:
    """Drop the summary cache (used by the tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _cache_key(video_id: str, provider: str, model: str) -> tuple:
    """The cache key of a summary.

    The provider and the model are part of it: a summary that provider A
    produced must not be served after the configuration was switched to
    provider B - the user would get the old summary under the new name.
    """
    return (video_id, provider, model)


def _cache_get(video_id: str, provider: str, model: str) -> dict | None:
    with _CACHE_LOCK:
        return _CACHE.get(_cache_key(video_id, provider, model))


def _cache_put(video_id: str, provider: str, model: str, payload: dict) -> None:
    key = _cache_key(video_id, provider, model)
    with _CACHE_LOCK:
        if len(_CACHE) >= MAX_CACHE_ENTRIES:
            # Simple FIFO eviction: the cache is a convenience, not a
            # database.
            for old in list(_CACHE)[:len(_CACHE) - MAX_CACHE_ENTRIES + 1]:
                _CACHE.pop(old, None)
        _CACHE[key] = payload


# ------------------------------------------------------------------- entry


def get_summary(video_id: str, timeout: float = DEFAULT_TIMEOUT,
                config: dict | None = None) -> dict:
    """The summary of a video - the payload of ``GET /api/summary``.

    Only a successful summary is cached: a failure must never be served
    again as if it were a result.
    """
    video_id = (video_id or "").strip()
    config = load_config() if config is None else config

    # Fail fast: without a configuration nothing can succeed, so not even
    # the transcript is fetched (the app must not talk to YouTube for a
    # request that cannot work).
    if missing_parts(config):
        raise _not_configured(config)

    provider = provider_name(config["base_url"])
    model = config["model"]

    cached = _cache_get(video_id, provider, model)
    if cached is not None:
        return dict(cached, cached=True)

    # One budget for the whole request: the transcript fetch and the
    # provider call together.
    deadline = Deadline(OVERALL_DEADLINE_SECONDS)
    transcript_deadline = deadline.child(TRANSCRIPT_BUDGET_SECONDS)

    try:
        transcript = fetch_transcript(video_id, timeout=TRANSCRIPT_TIMEOUT,
                                       deadline=transcript_deadline)
    except TranscriptError:
        raise
    except Exception as exc:  # noqa: BLE001 - never leak a stack trace
        raise FetchBroken(f"unexpected transcript failure: {exc}") from exc

    try:
        summary = summarize_transcript(
            transcript["text"], transcript.get("title") or "", config=config,
            timeout=timeout, deadline=deadline,
        )
    except SummarizerError:
        raise
    except Exception as exc:  # noqa: BLE001 - never leak a stack trace
        raise LLMBadResponse(f"unexpected summarizer failure: {exc}") from exc

    payload = {
        "state": "ok",
        "videoId": video_id,
        "title": transcript.get("title") or "",
        "language": transcript["language"],
        "provider": summary["provider"],
        "model": summary["model"],
        "keyPoints": summary["key_points"],
        "abstract": summary["abstract"],
        "transcriptWords": transcript["words"],
        "transcriptTruncated": bool(summary["transcriptTruncated"]),
        "cached": False,
    }
    if summary.get("structuredParseFailed"):
        payload["structuredParseFailed"] = True

    _cache_put(video_id, provider, model, payload)
    return dict(payload)
