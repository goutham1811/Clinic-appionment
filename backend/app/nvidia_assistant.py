"""The real model for a running backend: ``ASSISTANT_MODE=nvidia`` (issue #211, plan D56).

It joins the assistant package's NVIDIA settings and its OpenAI-compatible adapter to the two
places the backend needs a model: the agents, and the classifier of the urgent pre-screen. What
it adds is what a server needs and a one-at-a-time measuring run does not: patients are answered
at the same time, nobody waits through long retries, and every failure is a ``ModelCallFailed``,
which the turn endpoint already answers with the clinic phone.

Patient text must not go to this endpoint until the legal terms are approved (plan D55, D56).
"""

import logging
import time
from collections import deque
from collections.abc import Callable
from threading import Lock
from typing import Any

import openai
from assistant import nvidia
from assistant.groq import GroqModel
from assistant.model import ModelCallFailed, ModelReply, ModelRequest
from assistant.prescreen.classifier import ModelClassifier
from assistant.prescreen.screen import PrescreenConfig

CHAT_TIMEOUT_S = 30.0  # one model call; then the patient gets the clinic phone
MAX_OUTPUT_TOKENS = 2048  # the model reasons before it answers, and reasoning counts

# At debug level the SDK logs whole requests, and those hold the patient's message.
logging.getLogger("openai").setLevel(logging.WARNING)


class RequestWindow:
    """This process's requests in the last minute, shared by the model and the classifier."""

    def __init__(self, limit: int, clock: Callable[[], float]):
        self._limit = limit
        self._clock = clock
        self._sent: deque[float] = deque()
        self._lock = Lock()

    def take(self) -> bool:
        with self._lock:
            now = self._clock()
            while self._sent and now - self._sent[0] >= 60.0:
                self._sent.popleft()
            if len(self._sent) >= self._limit:
                return False
            self._sent.append(now)
            return True


class NvidiaModel:
    """The ``Model`` seam for concurrent turns: one attempt per call, and it never waits.

    ``GroqModel`` takes one request at a time, so each call gets its own; they share the client's
    connections and the request window.
    """

    def __init__(self, new_adapter: Callable[[], GroqModel], window: RequestWindow):
        self._new_adapter = new_adapter
        self._window = window

    def create(self, request: ModelRequest) -> ModelReply:
        if not self._window.take():
            raise ModelCallFailed(
                "not sent: this server is at its requests-per-minute limit", attempts=0
            )
        try:
            return self._new_adapter().create(request)
        except ModelCallFailed:
            raise
        except Exception as exc:  # noqa: BLE001  (such as a reply that is not JSON)
            # The type only: the text of an unexpected error could hold part of the message.
            raise ModelCallFailed(f"model call failed: {type(exc).__name__}") from None


def build(
    key: str, clock: Callable[[], float] = time.monotonic
) -> tuple[NvidiaModel, ModelClassifier]:
    """The agents' model and the pre-screen's classifier. Nothing is sent here."""
    client = openai.OpenAI(api_key=key, base_url=nvidia.NVIDIA_BASE_URL, max_retries=0)
    window = RequestWindow(nvidia.RPM_SAFE, clock)

    def model(timeout_s: float) -> NvidiaModel:
        settings: dict[str, Any] = {
            "reasoning_effort": None,
            "hide_reasoning": False,
            "max_attempts": 1,
            "max_request_tokens": nvidia.MAX_REQUEST_TOKENS,
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "timeout_s": timeout_s,
            "secrets": [key],
        }
        return NvidiaModel(
            lambda: GroqModel(client, nvidia.DEFAULT_NVIDIA_MODEL, **settings), window
        )

    # The pre-screen gives up on the classifier after this long (D50), so its request does too.
    return model(CHAT_TIMEOUT_S), ModelClassifier(model(PrescreenConfig().classifier_timeout_s))
