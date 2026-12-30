"""The Groq adapter behind the ``Model`` seam (issue #91, part of the #42 spike).

Groq serves an OpenAI-compatible API (base URL ``https://api.groq.com/openai/v1``). The runtime
keeps speaking the shapes the Anthropic adapter uses (tool declarations with ``input_schema``,
``tool_result`` blocks that name a ``tool_use_id``); this module maps them to OpenAI function
tools and ``tool`` messages, and maps the reply back to ``ToolUse``.

Rules the module keeps (the same as ``gemini.py`` where they overlap):

- One request at a time. A second call while one is in flight (including while it waits to
  retry or to be paced) raises instead of queueing.
- Retry only 429 (a per-minute limit), temporary 5xx and a request timeout, a bounded number of
  times, with exponential backoff that honours ``retry-after``. Waiting is recorded in
  ``backoff_s`` and never counted in ``latency_s``. A timed-out attempt is counted in
  ``timeouts`` and its time in ``timeout_wait_s``.
- A per-DAY limit (tokens or requests) is never retried: it raises ``QuotaStop``, which the
  spike treats as a clean stop to resume later, not as a model failure.
- Every request carries a timeout, 60 s by default, and an optional run budget (seconds left in
  the whole run) shortens it and stops a run that has none left (``RunLimitReached``).
- Pacing. Groq reports ``x-ratelimit-remaining-tokens`` and ``x-ratelimit-reset-tokens`` (per
  MINUTE) and ``x-ratelimit-remaining-requests`` and ``x-ratelimit-reset-requests`` (per DAY).
  After each response the adapter sleeps, before the next request, long enough that the request
  cannot exceed the per-minute token limit, and it keeps its own sliding window under the
  per-minute request limit (the headers carry no per-minute request count).
- Token safety. Each request is sized offline (``estimate_tokens``); one over the limit
  (6,000 estimated tokens by default, against the account's 8,000 a minute) is refused before
  anything is sent, and the error names the prompt and tool set that is too large.
- The key is never printed, logged, stored on a record or put in an error.
- The SDK is imported by the caller (``spike.py``, and the backend's ``app/nvidia_assistant.py``),
  not here, so tests need no SDK or key.

The client seam is ``client.chat.completions.with_raw_response.create(**kwargs)``, which the
``openai`` SDK offers: the result has ``.headers`` and ``.parse()``.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any

from .gemini import REDACTED, is_timeout, redact
from .model import ModelCallFailed, ModelReply, ModelRequest, RunLimitReached, ToolUse, Usage

__all__ = ["REDACTED", "is_timeout", "redact"]

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_KEY_ENV = "GROQ_API_KEY"
GROQ_KEY_FILE = Path("~/.config/clinic-spike/groq_api_key").expanduser()

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
DEFAULT_TIMEOUT_S = 60.0

# The account's limits for openai/gpt-oss-120b (the captain, and Groq's rate-limits page).
LIMIT_RPM = 30
LIMIT_RPD = 1000
LIMIT_TPM = 8000
LIMIT_TPD = 200_000
RPM_SAFE = 28  # the adapter's own window stays under the 30 a minute
MAX_REQUEST_TOKENS = 6000  # refuse a request estimated above this (TPM is 8,000)
CHARS_PER_TOKEN = 3.0  # conservative for JSON-heavy prompts: more tokens than a plain-text guess
PACE_MARGIN_S = 0.25


# ------------------------------------------------------------------------------- the key


class GroqKeyMissing(Exception):
    """No usable key was found. The message says what to do, and never shows a key."""


class GroqKeyUnusable(GroqKeyMissing):
    """A key was found but must not be used: an unsafe file mode or a value that is not a key."""


MAX_KEY_LENGTH = 256


def _missing(key_file: Path) -> GroqKeyMissing:
    return GroqKeyMissing(
        f"No Groq API key found: set {GROQ_KEY_ENV} or put the key in {key_file} "
        "(chmod 600). Do it in your own terminal, outside the assistant chat. Never paste a key "
        "into a chat, a ticket or a file in the repository."
    )


def _checked(key: str, where: str) -> str:
    """A key is one token on one line. Anything else is refused without echoing it."""
    if len(key) > MAX_KEY_LENGTH or any(ch.isspace() for ch in key):
        raise GroqKeyUnusable(
            f"The Groq key in {where} does not look like a single API key (it must be only the "
            "key, on one line, with no spaces). Nothing was sent."
        )
    return key


def load_groq_key(env: Mapping[str, str] | None = None, key_file: Path = GROQ_KEY_FILE) -> str:
    """The key from ``GROQ_API_KEY``, else from the key file; never an empty one.

    A blank variable or an empty or whitespace-only file counts as missing. A key file that
    group or others can read is refused (``chmod 600``); the variable is not subject to that.
    """
    env = os.environ if env is None else env
    key = (env.get(GROQ_KEY_ENV) or "").strip()
    if key:
        return _checked(key, f"${GROQ_KEY_ENV}")
    try:
        key = key_file.read_text().strip()
        mode = key_file.stat().st_mode
    except OSError:
        key = ""
        mode = 0
    if not key:
        raise _missing(key_file)
    if mode & 0o077:
        raise GroqKeyUnusable(
            f"The key file {key_file} can be read by other users (mode {mode & 0o777:03o}). "
            f"Run: chmod 600 {key_file}. Nothing was sent."
        )
    return _checked(key, str(key_file))


# ----------------------------------------------------------------------- stops and failures


class QuotaStop(RunLimitReached):
    """A per-day quota is spent. Not a model failure and never retried: the run stops cleanly
    and resumes once the quota resets. ``reset_s`` is the wait the server reported, if any."""

    stop_reason = "quota"

    def __init__(self, message: str, *, reset_s: float | None = None, **kwargs: Any):
        super().__init__(message, **kwargs)
        self.reset_s = reset_s


class RequestTooLarge(ModelCallFailed):
    """The request was refused offline, before any send: it is estimated over the token limit."""

    def __init__(self, message: str, *, estimate: int):
        super().__init__(message, attempts=0)
        self.estimate = estimate


_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)")
_UNIT_S = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


def parse_duration_s(value: Any) -> float | None:
    """A Groq duration such as ``"2m59.56s"``, ``"7.66s"``, ``"1h2m3s"`` or plain seconds."""
    text = str(value).strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    parts = _DURATION.findall(text)
    if not parts or _DURATION.sub("", text).strip():
        return None
    return sum(float(number) * _UNIT_S[unit] for number, unit in parts)


def _headers_of(source: Any) -> Any:
    """The response headers of a reply or of an SDK error, whichever has them."""
    headers = getattr(source, "headers", None)
    if headers is None:
        headers = getattr(getattr(source, "response", None), "headers", None)
    return headers


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get(name)
        if value is None:
            value = headers.get(name.title())
    except AttributeError:
        return None
    return None if value is None else str(value)


def _number(value: str | None) -> float | None:
    try:
        return None if value is None else float(value)
    except ValueError:
        return None


def _error_text(exc: BaseException) -> str:
    """The error's message, from the parsed body (either nesting) or the exception itself."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict) and inner.get("message"):
            return str(inner["message"])
    return str(getattr(exc, "message", None) or exc)


def is_connection_error(exc: BaseException) -> bool:
    """A connection that dropped before any reply (the SDK's ``APIConnectionError``), by class
    name so this module needs no SDK import. It has no HTTP status and is safe to retry."""
    return any(klass.__name__ == "APIConnectionError" for klass in type(exc).__mro__)


def _status(exc: BaseException) -> int | None:
    for attr in ("status_code", "status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


# Groq's docs name the limits RPM, RPD, TPM and TPD and give no example 429 body, so the match
# is deliberately loose: the abbreviation or the words "per day", in any case.
_DAILY = re.compile(
    r"\((?:tpd|rpd)\)|tokens per day|requests per day|per day|credits", re.IGNORECASE
)


def is_daily_quota(exc: BaseException) -> bool:
    """A per-day quota (tokens or requests) is spent: waiting a minute cannot clear it."""
    status = _status(exc)
    if status == 402:  # payment required: NVIDIA's hosted free credits are spent
        return True
    return status == 429 and bool(_DAILY.search(_error_text(exc)))


def server_retry_delay_s(exc: BaseException) -> float | None:
    """The delay the server asked for: ``retry-after`` (seconds), else "try again in 7m12s"."""
    value = _number(_header(_headers_of(exc), "retry-after"))
    if value is not None:
        return value
    match = re.search(
        r"try again in\s+([0-9hms.\s]+?)(?:[.,]\s|[.,]?$|\s+(?:\(|[A-Z]))", _error_text(exc)
    )
    return parse_duration_s(match.group(1)) if match else None


# ---------------------------------------------------------------------- size estimate


def estimate_tokens(system: str, tools: Sequence[dict[str, Any]], messages: Sequence[Any]) -> int:
    """An offline, deliberately high estimate of the prompt tokens of one request."""
    return math.ceil(
        sum(len(part) for part in _sized_parts(system, tools, messages).values()) / CHARS_PER_TOKEN
    )


def _sized_parts(
    system: str, tools: Sequence[dict[str, Any]], messages: Sequence[Any]
) -> dict[str, str]:
    return {
        "system prompt": system,
        "tool definitions": json.dumps([function_tool(t) for t in tools], separators=(",", ":")),
        "messages": json.dumps(to_messages("", messages)[1:], separators=(",", ":"), default=str),
    }


# ------------------------------------------------------------------------ message mapping


@dataclass
class GroqTurn:
    """The assistant turn kept for the history (``ModelReply.raw_content``): the message in the
    shape the API takes back (``reasoning`` left out), and the tool calls it made by id."""

    message: dict[str, Any]
    calls: dict[str, str] = field(default_factory=dict)  # tool call id -> function name


def build_payload(
    request: ModelRequest,
    model: str,
    *,
    max_output_tokens: int,
    reasoning_effort: str | None,
    hide_reasoning: bool = True,
    extra_body: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The request body, with the part that never changes first and the changing part last.

    Order on the wire: model, then the tool definitions, then the messages (the system prompt
    first, the conversation after it), then the per-call settings. The tools are serialised in
    the order the caller gives them with their keys sorted, so two requests that differ only in
    the conversation share a byte-identical prefix up to the first changing message, which is
    what any provider-side prefix caching can reuse.
    """
    payload: dict[str, Any] = {"model": model}
    if request.tools:
        payload["tools"] = [_stable(function_tool(t)) for t in request.tools]
    payload["messages"] = to_messages(request.system, request.messages)
    payload["max_completion_tokens"] = max_output_tokens
    extra: dict[str, Any] = {"include_reasoning": False} if hide_reasoning else {}
    if reasoning_effort:
        extra["reasoning_effort"] = reasoning_effort
    extra.update(extra_body or {})
    if extra:  # a provider that takes neither field (NVIDIA) gets a plain OpenAI body
        payload["extra_body"] = extra
    return payload


def _stable(value: Any) -> Any:
    """The same value with every mapping's keys in sorted order, so it serialises identically."""
    if isinstance(value, dict):
        return {key: _stable(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_stable(item) for item in value]
    return value


def function_tool(tool: dict[str, Any]) -> dict[str, Any]:
    schema = tool.get("input_schema") or {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": schema,
        },
    }


def to_messages(system: str, messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic-shaped history to OpenAI chat messages (one ``tool`` message per result)."""
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    known: dict[str, str] = {}
    for message in messages:
        content = message["content"]
        if message["role"] == "assistant":
            if not isinstance(content, GroqTurn):
                raise TypeError("an assistant turn must be a GroqTurn from GroqModel.create")
            known.update(content.calls)
            out.append(dict(content.message))
        elif isinstance(content, str):
            out.append({"role": "user", "content": content})
        else:
            for block in content:
                use_id = block["tool_use_id"]
                if use_id not in known:
                    raise ValueError(f"tool result for an unknown tool call {use_id!r}")
                body = block["content"]
                text = body if isinstance(body, str) else json.dumps(body, sort_keys=True)
                out.append({"role": "tool", "tool_call_id": use_id, "content": text})
    return out


# ---------------------------------------------------------------------------- the adapter


class GroqModel:
    """Calls Groq's chat completions API through an OpenAI-compatible client."""

    def __init__(
        self,
        client: Any,
        model: str = DEFAULT_GROQ_MODEL,
        *,
        reasoning_effort: str | None = "low",
        hide_reasoning: bool = True,
        rpm_safe: int = RPM_SAFE,
        max_attempts: int = 5,
        base_delay_s: float = 1.0,
        max_wait_s: float = 120.0,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_output_tokens: int = 1024,
        max_request_tokens: int = MAX_REQUEST_TOKENS,
        clock: Callable[[], float] = time.perf_counter,
        sleep: Callable[[float], None] = time.sleep,
        secrets: Sequence[str] = (),
        extra_body: Mapping[str, Any] | None = None,
    ):
        self._client = client
        self._model = model
        self._effort = reasoning_effort
        self._hide_reasoning = hide_reasoning
        self._extra_body = dict(extra_body or {})
        self._rpm_safe = rpm_safe
        self._max_attempts = max(1, max_attempts)
        self._base_delay_s = base_delay_s
        self._max_wait_s = max_wait_s
        self._timeout_s = timeout_s
        self._budget: Callable[[], float | None] = lambda: None
        self._max_output_tokens = max_output_tokens  # reasoning tokens count toward this cap
        self._max_request_tokens = max_request_tokens
        self._clock = clock
        self._sleep = sleep
        self._redact = list(secrets)  # only to scrub messages; never printed or recorded
        self._ids = count(1)
        self._lock = threading.Lock()
        # pacing state, learned from response headers
        self._sent: deque[float] = deque()
        self._tokens_left: float | None = None
        self._tokens_reset_s = 0.0
        self._tokens_seen_at = 0.0
        self._requests_left_today: float | None = None
        self._requests_reset_s: float | None = None
        self.last_rate_limits: dict[str, str] = {}  # numbers only: for --check

    def __repr__(self) -> str:
        return f"GroqModel(model={self._model!r})"

    def bind_budget(self, remaining_s: Callable[[], float | None]) -> None:
        """Seconds left in the whole run (None: no limit), asked before each request and wait."""
        self._budget = remaining_s

    # -- the one public call

    def create(self, request: ModelRequest) -> ModelReply:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("GroqModel: one request at a time; a call is already in flight")
        try:
            return self._create(request)
        finally:
            self._lock.release()

    def _guard_size(self, request: ModelRequest) -> int:
        """The request's estimated tokens (prompt plus the output cap), or a refusal."""
        parts = _sized_parts(request.system, request.tools, request.messages)
        sizes = {name: math.ceil(len(text) / CHARS_PER_TOKEN) for name, text in parts.items()}
        total = sum(sizes.values()) + self._max_output_tokens
        if total > self._max_request_tokens:
            detail = ", ".join(f"{name} ~{size}" for name, size in sizes.items())
            raise RequestTooLarge(
                f"Groq request refused before sending: the {request.role} request is about "
                f"{total} estimated tokens ({detail}, output cap {self._max_output_tokens}), over "
                f"the {self._max_request_tokens} limit; its tool set has {len(request.tools)} "
                "tools. Nothing was sent.",
                estimate=total,
            )
        return total

    def _create(self, request: ModelRequest) -> ModelReply:
        estimate = self._guard_size(request)
        payload = build_payload(
            request,
            self._model,
            max_output_tokens=self._max_output_tokens,
            reasoning_effort=self._effort,
            hide_reasoning=self._hide_reasoning,
            extra_body=self._extra_body,
        )
        backoff_s = timeout_wait_s = 0.0
        timeouts = 0
        for attempt in range(1, self._max_attempts + 1):
            self._check_day()
            left = self._budget()
            if left is not None and left <= 0:
                raise RunLimitReached(
                    "the overall run time limit was reached", attempts=attempt - 1
                )
            backoff_s += self._pace(estimate, attempt - 1, backoff_s, timeouts, timeout_wait_s)
            left = self._budget()
            timeout_s = self._timeout_s if left is None else min(self._timeout_s, max(left, 0.001))
            started = self._clock()
            self._sent.append(started)
            try:
                raw = self._client.chat.completions.with_raw_response.create(
                    **payload, timeout=timeout_s
                )
            except Exception as exc:
                self._learn(_headers_of(exc))
                timed_out = is_timeout(exc)
                if timed_out:
                    timeouts += 1
                    timeout_wait_s += self._clock() - started
                backoff_s += self._wait_or_fail(
                    exc, attempt, backoff_s, timed_out, timeouts, timeout_wait_s
                )
                continue
            latency_s = self._clock() - started
            self._learn(getattr(raw, "headers", None))
            return self._reply(raw.parse(), latency_s, backoff_s, attempt, timeouts, timeout_wait_s)
        raise AssertionError("unreachable: the last attempt raises")  # pragma: no cover

    # -- pacing

    def _learn(self, headers: Any) -> None:
        """Take the rate-limit numbers from a response (or an error's response)."""
        if headers is None:
            return
        tokens = _number(_header(headers, "x-ratelimit-remaining-tokens"))
        if tokens is not None:
            self._tokens_left = tokens
            self._tokens_reset_s = (
                parse_duration_s(_header(headers, "x-ratelimit-reset-tokens") or "") or 0.0
            )
            self._tokens_seen_at = self._clock()
        requests = _number(_header(headers, "x-ratelimit-remaining-requests"))
        if requests is not None:
            self._requests_left_today = requests
            self._requests_reset_s = parse_duration_s(
                _header(headers, "x-ratelimit-reset-requests") or ""
            )
        self.last_rate_limits = {
            name: value
            for name in (
                "x-ratelimit-remaining-requests",
                "x-ratelimit-remaining-tokens",
                "x-ratelimit-reset-requests",
                "x-ratelimit-reset-tokens",
            )
            if (value := _header(headers, name)) is not None
        }

    def _check_day(self) -> None:
        """Stop before sending when the day's requests are already known to be spent."""
        if self._requests_left_today is not None and self._requests_left_today < 1:
            raise QuotaStop(
                "the daily request limit is used up (x-ratelimit-remaining-requests is 0)",
                reset_s=self._requests_reset_s,
                attempts=0,
            )

    def _pace(
        self, estimate: int, attempts: int, backoff_s: float, timeouts: int, timeout_wait_s: float
    ) -> float:
        """Sleep so that the next request cannot pass the per-minute request or token limit."""
        now = self._clock()
        while self._sent and now - self._sent[0] >= 60.0:
            self._sent.popleft()
        wait = 0.0
        if len(self._sent) >= self._rpm_safe:
            wait = self._sent[0] + 60.0 - now + PACE_MARGIN_S
        if self._tokens_left is not None and self._tokens_left < estimate:
            until_refill = self._tokens_reset_s - (now - self._tokens_seen_at)
            wait = max(wait, max(until_refill, 0.0) + PACE_MARGIN_S)
        if wait <= 0:
            return 0.0
        left = self._budget()
        if left is not None and wait >= left:
            raise RunLimitReached(
                "the overall run time limit would pass while pacing requests",
                attempts=attempts, backoff_s=backoff_s, timeouts=timeouts,
                timeout_wait_s=timeout_wait_s,
            )  # fmt: skip
        self._sleep(wait)
        self._tokens_left = None  # the per-minute bucket has refilled; headers will say more
        return wait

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
        """Sleep before the next attempt and return the wait, or raise."""
        status = _status(exc)
        if is_daily_quota(exc):
            raise QuotaStop(
                "Groq daily quota used up (tokens or requests per day); not retried: "
                + redact(_error_text(exc), self._redact)[:160],
                status=status,
                reset_s=server_retry_delay_s(exc),
                attempts=attempt, backoff_s=backoff_s, timeouts=timeouts,
                timeout_wait_s=timeout_wait_s, timed_out=timed_out,
            ) from None  # fmt: skip
        retryable = timed_out or status in RETRYABLE_STATUS or is_connection_error(exc)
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
        self._tokens_left = None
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
        reason = redact(_error_text(exc) if status else type(exc).__name__, self._redact)
        label = (
            f"HTTP {status}"
            if status
            else ("request timed out" if timed_out else type(exc).__name__)
        )
        if gave_up_waiting:
            label += ", server retry delay longer than the cap"
        plural = "attempt" if attempts == 1 else "attempts"
        return ModelCallFailed(
            f"Groq call failed: {label} after {attempts} {plural}: {reason[:200]}",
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
        timeouts: int,
        timeout_wait_s: float,
    ) -> ModelReply:
        def failed(reason: str, status: int | None = None) -> ModelCallFailed:
            return ModelCallFailed(
                f"Groq call failed: {reason}",
                status=status,
                attempts=attempts,
                backoff_s=backoff_s,
                timeouts=timeouts,
                timeout_wait_s=timeout_wait_s,
            )

        choices = getattr(response, "choices", None) or []
        for part in (response, *choices[:1]):
            error = getattr(part, "error", None)
            if error is not None or getattr(part, "finish_reason", None) == "error":
                code = error.get("code") if isinstance(error, dict) else None
                raise failed(
                    "the reply carried an error", status=code if type(code) is int else None
                )
        message = getattr(choices[0], "message", None) if choices else None
        if message is None:
            raise failed("the reply had no content")
        text = getattr(message, "content", None) or ""
        tool_uses: list[ToolUse] = []
        calls: dict[str, str] = {}
        wire_calls: list[dict[str, Any]] = []
        for call in getattr(message, "tool_calls", None) or []:
            function = call.function
            use_id = getattr(call, "id", None) or f"groq-call-{next(self._ids)}"
            try:
                args = json.loads(function.arguments or "{}")
            except ValueError:
                raise failed("a tool call's arguments were not valid JSON") from None
            if not isinstance(args, dict):
                raise failed("a tool call's arguments were not a JSON object")
            calls[use_id] = function.name
            tool_uses.append(ToolUse(use_id, function.name, args))
            wire_calls.append(
                {
                    "id": use_id,
                    "type": "function",
                    "function": {"name": function.name, "arguments": function.arguments or "{}"},
                }
            )
        wire: dict[str, Any] = {"role": "assistant", "content": text or None}
        if wire_calls:
            wire["tool_calls"] = wire_calls
        finish = getattr(choices[0], "finish_reason", None) or "stop"
        return ModelReply(
            text=text,
            tool_uses=tool_uses,
            stop_reason="tool_use" if tool_uses else self._stop_reason(str(finish)),
            usage=self._usage(getattr(response, "usage", None)),
            latency_s=latency_s,
            raw_content=GroqTurn(wire, calls),
            backoff_s=backoff_s,
            attempts=attempts,
            timeouts=timeouts,
            timeout_wait_s=timeout_wait_s,
        )

    @staticmethod
    def _stop_reason(finish: str) -> str:
        return {"stop": "end_turn", "length": "max_tokens"}.get(finish, finish)

    @staticmethod
    def _usage(usage: Any) -> Usage:
        if usage is None:
            return Usage()
        prompt = getattr(usage, "prompt_tokens", None) or 0
        details = getattr(usage, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", None) or 0
        return Usage(
            input_tokens=max(prompt - cached, 0),
            output_tokens=getattr(usage, "completion_tokens", None) or 0,
            cache_read_input_tokens=cached,
        )


# ------------------------------------------------------------------------ the first-call check

CHECK_TOOL = {
    "name": "check_tool",
    "description": "Records that the check ran. Call it once with the word ok.",
    "input_schema": {
        "type": "object",
        "properties": {"word": {"type": "string"}},
        "required": ["word"],
    },
}


@dataclass(frozen=True)
class CheckResult:
    key_works: bool
    tool_call_returned: bool
    round_trip_ok: bool
    tokens: int
    rate_limits: dict[str, str]
    problem: str | None = None

    @property
    def ok(self) -> bool:
        return self.key_works and self.tool_call_returned and self.round_trip_ok


def run_check(model: GroqModel) -> CheckResult:
    """One tiny prompt with one trivial tool, then the tool result sent back: does the key work,
    does a tool call come back, does the history round-trip. Prints and returns nothing
    sensitive: numbers and yes/no only."""
    first = ModelRequest(
        "check",
        "You are a connectivity check. Call check_tool once with the word ok.",
        [CHECK_TOOL],
        [{"role": "user", "content": "Run the check."}],
        max_tokens=256,
    )
    tokens = 0
    try:
        reply = model.create(first)
    except ModelCallFailed as exc:
        return CheckResult(False, False, False, 0, model.last_rate_limits, _short(exc))
    tokens += reply.usage.total
    if not reply.tool_uses:
        return CheckResult(
            True, False, False, tokens, model.last_rate_limits, "no tool call came back"
        )
    use = reply.tool_uses[0]
    history = [
        *first.messages,
        {"role": "assistant", "content": reply.raw_content},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": use.id, "content": '{"ok": true}'}],
        },
    ]
    try:
        second = model.create(
            ModelRequest("check", first.system, [CHECK_TOOL], history, max_tokens=256)
        )
    except ModelCallFailed as exc:
        return CheckResult(True, True, False, tokens, model.last_rate_limits, _short(exc))
    tokens += second.usage.total
    return CheckResult(True, True, True, tokens, model.last_rate_limits)


# ------------------------------------------------------------------------- the --measure call

MEASURE_SYSTEM = "You are a measurement. Reply with the single word ok."
MEASURE_MESSAGE = "Reply now."


@dataclass(frozen=True)
class CallMeasure:
    """One call of the repeated small request: what usage reported, and the rate-limit headers
    seen before and after it ("before" is empty for the first call: nothing was sent yet)."""

    prompt_tokens: int
    cached_tokens: int
    output_tokens: int
    before: dict[str, str]
    after: dict[str, str]


def measure_repeated_request(model: GroqModel, times: int = 2) -> list[CallMeasure]:
    """Send the same small request ``times`` times in a row and record each call's prompt tokens
    and the ``x-ratelimit-remaining-*`` headers around it. It shows whether a repeated prefix is
    counted less. Raises ``ModelCallFailed`` if a call fails: the caller reports it."""
    request = ModelRequest(
        "measure", MEASURE_SYSTEM, [CHECK_TOOL], [{"role": "user", "content": MEASURE_MESSAGE}],
        max_tokens=64,
    )  # fmt: skip
    out: list[CallMeasure] = []
    for _ in range(times):
        before = dict(model.last_rate_limits)
        reply = model.create(request)
        usage = reply.usage
        out.append(
            CallMeasure(
                prompt_tokens=usage.input_tokens + usage.cache_read_input_tokens,
                cached_tokens=usage.cache_read_input_tokens,
                output_tokens=usage.output_tokens,
                before=before,
                after=dict(model.last_rate_limits),
            )
        )
    return out


def _short(exc: BaseException) -> str:
    return str(exc)[:200]
