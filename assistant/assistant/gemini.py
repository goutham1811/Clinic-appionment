"""The Gemini adapter behind the ``Model`` seam (issue #87, part of the #42 spike).

It lets the spike run on a Google AI Studio free key. The runtime keeps speaking the shapes the
Anthropic adapter uses (tool declarations with ``input_schema``, ``tool_result`` blocks that name
a ``tool_use_id``); this module maps them to Gemini function declarations and function-call and
function-response parts, and maps the reply back to ``ToolUse``.

Rules the module keeps:

- One request at a time. A second call while one is in flight (including while it waits to
  retry) raises instead of queueing.
- Retry only 429, temporary 5xx and a request timeout, a bounded number of times, with
  exponential backoff that honours the server's own retry delay. Waiting is recorded in
  ``backoff_s`` and never counted in ``latency_s``, which is the time of the one request that
  answered. A timed-out attempt is counted in ``timeouts`` and its time in ``timeout_wait_s``.
- Every request carries a timeout (``HttpOptions.timeout``, in milliseconds), 60 s by default, so
  one stalled request cannot hang a run. An optional budget (seconds left in the whole run)
  shortens that timeout, stops a run that has none left, and stops a retry wait that would
  outlast it (``RunLimitReached``).
- The key is never printed, logged, stored on a record or put in an error: it is redacted from
  every message, and an error is raised without the original exception chained to it.
- The SDK is imported by the caller (``spike.py``), not here, so tests need no SDK or key.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .model import ModelCallFailed, ModelReply, ModelRequest, RunLimitReached, ToolUse, Usage

# A current free-tier Flash model (Gemini API models page). Override with --model or
# ASSISTANT_MODEL. gemini-3.5-flash-lite has a lighter free quota cost if the daily limit bites.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_KEY_ENV = "GEMINI_API_KEY"
GEMINI_KEY_FILE = Path("~/.config/clinic-spike/gemini_api_key").expanduser()

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
REDACTED = "[redacted]"
DEFAULT_TIMEOUT_S = 60.0


def is_timeout(exc: BaseException) -> bool:
    """A request that timed out: ``TimeoutError`` or an httpx ``*Timeout*`` class, by name, so
    this module needs no HTTP library. google-genai lets the httpx exception out unchanged."""
    return any(klass is TimeoutError or "Timeout" in klass.__name__ for klass in type(exc).__mro__)


# ------------------------------------------------------------------------------- the key


class GeminiKeyMissing(Exception):
    """No usable key was found. The message says what to do, and never shows a key."""


class GeminiKeyUnusable(GeminiKeyMissing):
    """A key was found but must not be used: an unsafe file mode or a value that is not a key."""


MAX_KEY_LENGTH = 256


def _missing(key_file: Path) -> GeminiKeyMissing:
    return GeminiKeyMissing(
        f"No Gemini API key found: set {GEMINI_KEY_ENV} or put the key in {key_file} "
        "(chmod 600). Do it in your own terminal, outside the assistant chat. Never paste a key "
        "into a chat, a ticket or a file in the repository."
    )


def _checked(key: str, where: str) -> str:
    """A key is one token on one line. Anything else is refused without echoing it."""
    if len(key) > MAX_KEY_LENGTH or any(ch.isspace() for ch in key):
        raise GeminiKeyUnusable(
            f"The Gemini key in {where} does not look like a single API key (it must be only the "
            "key, on one line, with no spaces). Nothing was sent."
        )
    return key


def load_gemini_key(env: Mapping[str, str] | None = None, key_file: Path = GEMINI_KEY_FILE) -> str:
    """The key from ``GEMINI_API_KEY``, else from the key file; never an empty one.

    A blank variable or an empty or whitespace-only file counts as missing. A key file that
    group or others can read is refused (``chmod 600``); the variable is not subject to that.
    """
    env = os.environ if env is None else env
    key = (env.get(GEMINI_KEY_ENV) or "").strip()
    if key:
        return _checked(key, f"${GEMINI_KEY_ENV}")
    try:
        key = key_file.read_text().strip()
        mode = key_file.stat().st_mode
    except OSError:
        key = ""
        mode = 0
    if not key:
        raise _missing(key_file)
    if mode & 0o077:
        raise GeminiKeyUnusable(
            f"The key file {key_file} can be read by other users (mode {mode & 0o777:03o}). "
            f"Run: chmod 600 {key_file}. Nothing was sent."
        )
    return _checked(key, str(key_file))


def redact(text: str, secrets: Sequence[str]) -> str:
    """Remove every secret, and its URL-encoded form, from ``text``."""
    for secret in secrets:
        if not secret:
            continue
        for form in {secret, quote(secret, safe=""), quote(secret)}:
            text = text.replace(form, REDACTED)
    return text


# ------------------------------------------------------------------------------- failures


def _details(exc: Exception) -> list[dict[str, Any]]:
    """The ``error.details`` list of a google-genai ``APIError`` (or an equivalent)."""
    body = getattr(exc, "details", None)
    if not isinstance(body, dict):
        return []
    error = body.get("error", body)
    items = error.get("details") if isinstance(error, dict) else None
    return [item for item in items or [] if isinstance(item, dict)]


def _seconds(value: Any) -> float | None:
    """A protobuf Duration such as ``"34.5s"``, or plain seconds."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*s?\s*", str(value))
    return float(match.group(1)) if match else None


def server_retry_delay_s(exc: Exception) -> float | None:
    """The delay the server asked for: RetryInfo in the body, else a Retry-After header."""
    for item in _details(exc):
        if str(item.get("@type", "")).endswith("RetryInfo") and "retryDelay" in item:
            delay = _seconds(item["retryDelay"])
            if delay is not None:
                return delay
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if headers is not None:
        try:
            value = headers.get("retry-after") or headers.get("Retry-After")
        except AttributeError:
            value = None
        if value is not None:
            return _seconds(value)
    return None


def is_daily_quota(exc: Exception) -> bool:
    """A per-day quota is spent: waiting a minute cannot clear it, so it is not retried."""
    for item in _details(exc):
        if str(item.get("@type", "")).endswith("QuotaFailure"):
            for violation in item.get("violations") or []:
                if "perday" in str(violation.get("quotaId", "")).lower():
                    return True
    return False


# ------------------------------------------------------------------------ message mapping


@dataclass
class GeminiTurn:
    """The assistant turn kept for the history (``ModelReply.raw_content``).

    ``parts`` are the reply's own parts, passed back unchanged so thought signatures survive.
    ``calls`` maps each ``ToolUse.id`` to the function name and the server's own call id (None
    when the server issued none), which a later function response needs.
    """

    parts: list[Any]
    calls: dict[str, tuple[str, str | None]] = field(default_factory=dict)


def _strip_unsupported(schema: Any) -> Any:
    """Drop ``additionalProperties``: Gemini's schema subset does not take it."""
    if isinstance(schema, dict):
        return {k: _strip_unsupported(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_strip_unsupported(item) for item in schema]
    return schema


def function_declaration(tool: dict[str, Any]) -> dict[str, Any]:
    declaration: dict[str, Any] = {"name": tool["name"], "description": tool.get("description", "")}
    schema = tool.get("input_schema") or {}
    if schema.get("properties"):  # a tool with no arguments declares no parameters
        declaration["parameters_json_schema"] = _strip_unsupported(schema)
    return declaration


def _function_response(
    block: dict[str, Any], calls: dict[str, tuple[str, str | None]]
) -> dict[str, Any]:
    use_id = block["tool_use_id"]
    if use_id not in calls:
        raise ValueError(f"tool result for an unknown tool call {use_id!r}")
    name, server_id = calls[use_id]
    content = block["content"]
    try:
        value = json.loads(content) if isinstance(content, str) else content
    except ValueError:
        value = content
    result = value if isinstance(value, dict) else {"output": value}
    response: dict[str, Any] = {"name": name, "response": result}
    if server_id:
        response["id"] = server_id
    return {"function_response": response}


def to_contents(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic-shaped history to Gemini ``contents``."""
    contents: list[dict[str, Any]] = []
    calls: dict[str, tuple[str, str | None]] = {}
    for message in messages:
        content = message["content"]
        if message["role"] == "assistant":
            if not isinstance(content, GeminiTurn):
                raise TypeError("an assistant turn must be a GeminiTurn from GeminiModel.create")
            calls.update(content.calls)
            contents.append({"role": "model", "parts": list(content.parts)})
        elif isinstance(content, str):
            contents.append({"role": "user", "parts": [{"text": content}]})
        else:
            parts = [_function_response(block, calls) for block in content]
            contents.append({"role": "user", "parts": parts})
    return contents


# ---------------------------------------------------------------------------- the adapter


class GeminiModel:
    """Calls the Gemini ``generateContent`` API through a google-genai client."""

    def __init__(
        self,
        client: Any,
        model: str,
        *,
        max_attempts: int = 5,
        base_delay_s: float = 1.0,
        max_wait_s: float = 120.0,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_output_tokens: int = 8192,
        clock: Callable[[], float] = time.perf_counter,
        sleep: Callable[[float], None] = time.sleep,
        secrets: Sequence[str] = (),
    ):
        self._client = client
        self._model = model
        self._max_attempts = max(1, max_attempts)
        self._base_delay_s = base_delay_s
        self._max_wait_s = max_wait_s
        self._timeout_s = timeout_s
        self._budget: Callable[[], float | None] = lambda: None
        # Thinking tokens count toward the output cap, so a small cap can cut an answer short.
        self._max_output_tokens = max_output_tokens
        self._clock = clock
        self._sleep = sleep
        self._redact = list(secrets)  # only to scrub messages; never printed or recorded
        self._ids = count(1)
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"GeminiModel(model={self._model!r})"

    def bind_budget(self, remaining_s: Callable[[], float | None]) -> None:
        """Seconds left in the whole run (None: no limit), asked before each request and wait."""
        self._budget = remaining_s

    # -- the one public call

    def create(self, request: ModelRequest) -> ModelReply:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("GeminiModel: one request at a time; a call is already in flight")
        try:
            return self._create(request)
        finally:
            self._lock.release()

    def _create(self, request: ModelRequest) -> ModelReply:
        contents = to_contents(request.messages)
        config: dict[str, Any] = {
            "system_instruction": request.system,
            "max_output_tokens": max(request.max_tokens, self._max_output_tokens),
            "automatic_function_calling": {"disable": True},
        }
        if request.tools:
            config["tools"] = [
                {"function_declarations": [function_declaration(t) for t in request.tools]}
            ]
        backoff_s = timeout_wait_s = 0.0
        timeouts = 0
        for attempt in range(1, self._max_attempts + 1):
            left = self._budget()
            if left is not None and left <= 0:
                raise RunLimitReached(
                    "the overall run time limit was reached", attempts=attempt - 1
                )
            timeout_s = self._timeout_s if left is None else min(self._timeout_s, left)
            config["http_options"] = {"timeout": max(int(timeout_s * 1000), 1)}
            started = self._clock()
            try:
                response = self._client.models.generate_content(
                    model=self._model, contents=contents, config=config
                )
            except Exception as exc:
                timed_out = is_timeout(exc)
                if timed_out:
                    timeouts += 1
                    timeout_wait_s += self._clock() - started
                backoff_s += self._wait_or_fail(
                    exc, attempt, backoff_s, timed_out, timeouts, timeout_wait_s
                )
                continue
            latency_s = self._clock() - started
            return self._reply(response, latency_s, backoff_s, attempt, timeouts, timeout_wait_s)
        raise AssertionError("unreachable: the last attempt raises")  # pragma: no cover

    # -- retry policy

    def _wait_or_fail(
        self,
        exc: Exception,
        attempt: int,
        backoff_s: float,
        timed_out: bool,
        timeouts: int,
        timeout_wait_s: float,
    ) -> float:
        """Sleep before the next attempt and return the wait, or raise ``ModelCallFailed``."""
        status = getattr(exc, "code", None)
        status = status if isinstance(status, int) else None
        retryable = timed_out or (status in RETRYABLE_STATUS and not is_daily_quota(exc))
        server_delay = server_retry_delay_s(exc) if retryable else None
        wait = min(self._base_delay_s * 2 ** (attempt - 1), self._max_wait_s)
        if server_delay is not None:
            wait = max(wait, server_delay)
        if not retryable or attempt >= self._max_attempts or wait > self._max_wait_s:
            raise self._failure(
                exc, status, attempt, backoff_s, retryable,
                gave_up_waiting=wait > self._max_wait_s, timed_out=timed_out,
                timeouts=timeouts, timeout_wait_s=timeout_wait_s,
            ) from None  # fmt: skip
        left = self._budget()
        if left is not None and wait >= left:
            raise RunLimitReached(
                "the overall run time limit would pass during the retry wait",
                attempts=attempt, backoff_s=backoff_s, timeouts=timeouts,
                timeout_wait_s=timeout_wait_s, timed_out=timed_out,
            ) from None  # fmt: skip
        self._sleep(wait)
        return wait

    def _failure(
        self,
        exc: Exception,
        status: int | None,
        attempts: int,
        backoff_s: float,
        retryable: bool,
        *,
        gave_up_waiting: bool = False,
        timed_out: bool = False,
        timeouts: int = 0,
        timeout_wait_s: float = 0.0,
    ) -> ModelCallFailed:
        reason = redact(str(getattr(exc, "message", None) or type(exc).__name__), self._redact)
        label = (
            f"HTTP {status} {getattr(exc, 'status', '') or ''}".strip()
            if status
            else ("request timed out" if timed_out else type(exc).__name__)
        )
        if is_daily_quota(exc):
            label += ", daily quota used up (waiting will not clear it)"
        elif gave_up_waiting:
            label += ", server retry delay longer than the cap"
        plural = "attempt" if attempts == 1 else "attempts"
        return ModelCallFailed(
            f"Gemini call failed: {label} after {attempts} {plural}: {reason[:200]}",
            status=status,
            attempts=attempts,
            backoff_s=backoff_s,
            retryable=retryable,
            timeouts=timeouts,
            timeout_wait_s=timeout_wait_s,
            timed_out=timed_out,
        )

    # -- reading the reply

    def _reply(
        self,
        response: Any,
        latency_s: float,
        backoff_s: float,
        attempts: int,
        timeouts: int = 0,
        timeout_wait_s: float = 0.0,
    ) -> ModelReply:
        candidates = getattr(response, "candidates", None) or []
        if not candidates or getattr(candidates[0], "content", None) is None:
            block = getattr(getattr(response, "prompt_feedback", None), "block_reason", None)
            reason = (
                f"the prompt was blocked ({getattr(block, 'name', block)})"
                if block
                else ("the reply had no content")
            )
            raise ModelCallFailed(
                f"Gemini call failed: {reason}",
                attempts=attempts,
                backoff_s=backoff_s,
                timeouts=timeouts,
                timeout_wait_s=timeout_wait_s,
            )
        candidate = candidates[0]
        parts = list(getattr(candidate.content, "parts", None) or [])
        text, tool_uses, calls = [], [], {}
        for part in parts:
            call = getattr(part, "function_call", None)
            if call is not None:
                use_id = getattr(call, "id", None) or f"gemini-call-{next(self._ids)}"
                calls[use_id] = (call.name, getattr(call, "id", None))
                tool_uses.append(ToolUse(use_id, call.name, dict(call.args or {})))
            elif getattr(part, "text", None) and not getattr(part, "thought", None):
                text.append(part.text)
        return ModelReply(
            text="".join(text),
            tool_uses=tool_uses,
            stop_reason=self._stop_reason(candidate, bool(tool_uses)),
            usage=self._usage(getattr(response, "usage_metadata", None)),
            latency_s=latency_s,
            raw_content=GeminiTurn(parts, calls),
            backoff_s=backoff_s,
            attempts=attempts,
            timeouts=timeouts,
            timeout_wait_s=timeout_wait_s,
        )

    @staticmethod
    def _stop_reason(candidate: Any, has_tool_use: bool) -> str:
        if has_tool_use:
            return "tool_use"
        finish = getattr(candidate, "finish_reason", None)
        name = str(getattr(finish, "name", finish) or "STOP").upper()
        return "end_turn" if name == "STOP" else name.lower()

    @staticmethod
    def _usage(meta: Any) -> Usage:
        if meta is None:
            return Usage()

        def number(attr: str) -> int:
            return getattr(meta, attr, None) or 0

        cached = number("cached_content_token_count")
        return Usage(
            # prompt tokens include the cached ones; thinking tokens are billed as output
            input_tokens=max(number("prompt_token_count") - cached, 0),
            output_tokens=number("candidates_token_count")
            + number("thoughts_token_count")
            + number("tool_use_prompt_token_count"),
            cache_read_input_tokens=cached,
        )
