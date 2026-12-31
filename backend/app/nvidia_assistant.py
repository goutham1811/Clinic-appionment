"""The real model for a local backend: ``ASSISTANT_MODE=nvidia`` (issue #211, plan D56).

It joins the assistant package's NVIDIA settings and its OpenAI-compatible adapter to the two
places the backend needs a model: the agents, and the classifier of the urgent pre-screen. What
it adds is what a server needs and a one-at-a-time measuring run does not: patients are answered
at the same time, nobody waits through long retries, and every failure is a ``ModelCallFailed``,
which the callers already handle. The turn endpoint answers with the clinic phone, except that a
specialist's timeout becomes an error result, which can lead to a retry offer or a staff handoff.
A classifier failure shows the emergency guidance. Each failed call logs one warning that says why.

Patient text must not go to this endpoint until NVIDIA's terms are approved (plan D55, D56), so
Settings refuses this mode outside ENVIRONMENT=local. Lifting that needs the owner's approval.
"""

import logging
from collections.abc import Callable
from time import perf_counter
from typing import Any

import httpx
import openai
from assistant import nvidia
from assistant.groq import GroqModel
from assistant.model import ModelCallFailed, ModelReply, ModelRequest
from assistant.prescreen.classifier import CLASSIFIER_ROLE, ModelClassifier
from assistant.prescreen.screen import PrescreenConfig

CHAT_TIMEOUT_S = 30.0  # one model call; what a timeout leads to is in the module docstring
MAX_OUTPUT_TOKENS = 2048  # the model reasons before it answers, and reasoning counts

log = logging.getLogger(__name__)

# At debug level the SDK logs whole requests, and those hold the patient's message.
logging.getLogger("openai").setLevel(logging.WARNING)


def _failure_type(exc: Exception) -> str:
    """Why a call failed, from the status number and the kind of error only. The error's text is
    never used: it can hold the provider's words, part of the message or the key."""
    if isinstance(exc, ModelCallFailed):
        if exc.status:
            return f"http_{exc.status}"
        if exc.timed_out:
            return "timeout"
        if exc.retryable:  # no status and no timeout: the connection failed
            return "connection_error"
    return type(exc).__name__


def _log_failure(request: ModelRequest, exc: Exception, started: float) -> None:
    caller = "classifier" if request.role == CLASSIFIER_ROLE else request.role
    log.warning(
        "model_call_failed caller=%s failure=%s elapsed_s=%.1f",
        caller,
        _failure_type(exc),
        perf_counter() - started,
    )


def _cut_off_empty(reply: ModelReply) -> bool:
    return reply.stop_reason == "max_tokens" and not reply.text and not reply.tool_uses


class NvidiaModel:
    """The ``Model`` seam for concurrent turns: one attempt per call, and it never waits.

    ``GroqModel`` takes one request at a time, so each call gets its own; they share the client's
    connections.
    """

    def __init__(self, new_adapter: Callable[[], GroqModel]):
        self._new_adapter = new_adapter

    def create(self, request: ModelRequest) -> ModelReply:
        started = perf_counter()
        try:
            reply = self._new_adapter().create(request)
            if _cut_off_empty(reply):
                # Not a finished answer: the output limit ran out before any text or tool call,
                # so the turn would otherwise show the "Sorry" line with nothing logged.
                raise ModelCallFailed("the reply ran out of output tokens with no answer")
            return reply
        except ModelCallFailed as exc:
            _log_failure(request, exc, started)
            raise
        except Exception as exc:  # noqa: BLE001  (such as a reply that is not JSON)
            _log_failure(request, exc, started)
            # The type only: the text of an unexpected error could hold part of the message.
            raise ModelCallFailed(f"model call failed: {type(exc).__name__}") from None


def build(
    key: str,
    *,
    base_url: str = nvidia.NVIDIA_BASE_URL,
    model_name: str = nvidia.DEFAULT_NVIDIA_MODEL,
    extra_body: dict[str, Any] | None = None,
    chat_timeout_s: float = CHAT_TIMEOUT_S,
    http_client: httpx.Client | None = None,
) -> tuple[NvidiaModel, ModelClassifier]:
    """The agents' model and the pre-screen's classifier. Nothing is sent here.

    ``app/openrouter_assistant.py`` and ``app/ollama_assistant.py`` pass their own settings.
    """
    client = openai.OpenAI(api_key=key, base_url=base_url, max_retries=0, http_client=http_client)

    def model(timeout_s: float) -> NvidiaModel:
        settings: dict[str, Any] = {
            "reasoning_effort": None,
            "hide_reasoning": False,
            "max_attempts": 1,
            "max_request_tokens": nvidia.MAX_REQUEST_TOKENS,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "timeout_s": timeout_s,
            "secrets": [key],
            "extra_body": extra_body,
        }
        return NvidiaModel(lambda: GroqModel(client, model_name, **settings))

    # The pre-screen gives up on the classifier after this long (D50), so its request does too.
    return model(chat_timeout_s), ModelClassifier(model(PrescreenConfig().classifier_timeout_s))
