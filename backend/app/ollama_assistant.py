"""A model on the developer's own computer: ``ASSISTANT_MODE=ollama``.

Ollama serves an OpenAI-compatible API with tool calling, so this is the NVIDIA mode
(``app/nvidia_assistant.py``) with another address and model: the same single attempt, the same
failures and the same one log line for each failed call. No key is needed or sent.

It is not the production model (plan D56) and no launch gate uses it. Settings refuses it outside
ENVIRONMENT=local and refuses Ollama's "cloud" models, which run on Ollama's servers.
"""

import openai
from assistant.prescreen.classifier import ModelClassifier

from app import nvidia_assistant

OLLAMA_BASE_URL = "http://localhost:11434/v1"
# A laptop without a GPU reads the agents' prompts slowly, and the first call also loads the model.
CHAT_TIMEOUT_S = 180.0


def build(model: str) -> tuple[nvidia_assistant.NvidiaModel, ModelClassifier]:
    """The agents' model and the pre-screen's classifier. Nothing is sent here."""
    return nvidia_assistant.build(
        "ollama",  # the SDK insists on a key; Ollama ignores it
        base_url=OLLAMA_BASE_URL,
        model_name=model,
        extra_body={"reasoning_effort": "none"},
        chat_timeout_s=CHAT_TIMEOUT_S,
        # A proxy set in the shell would otherwise carry the patient's words off this computer.
        http_client=openai.DefaultHttpxClient(trust_env=False),
    )
