"""Free models for testing the chat on a local backend: ``ASSISTANT_MODE=openrouter`` (issue #215).

OpenRouter serves an OpenAI-compatible API with tool calling, so this is the NVIDIA mode
(``app/nvidia_assistant.py``) with another address and model: the same timeouts, the same single
attempt, the same failures and the same one log line for each failed call.

It is not the production model (plan D56) and no launch gate uses it. Settings refuses it outside
ENVIRONMENT=local and refuses a model id that is not one of OpenRouter's ``:free`` ones. The request
names one model and no plugin, because a paid fallback or a plugin is charged even on a free model.
"""

from assistant.prescreen.classifier import ModelClassifier

from app import nvidia_assistant

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def build(key: str, model: str) -> tuple[nvidia_assistant.NvidiaModel, ModelClassifier]:
    """The agents' model and the pre-screen's classifier. Nothing is sent here.

    The free model reasons before it answers, and its reasoning uses the same output limit as the
    answer, so reasoning is switched off here. The NVIDIA mode keeps its own settings.
    """
    return nvidia_assistant.build(
        key,
        base_url=OPENROUTER_BASE_URL,
        model_name=model,
        extra_body={"reasoning": {"enabled": False}},
    )
