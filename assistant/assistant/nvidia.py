"""The NVIDIA adapter settings behind the ``Model`` seam (issue #42, the stand-in model run).

NVIDIA's hosted catalogue (build.nvidia.com) serves an OpenAI-compatible API with tool calling
at ``https://integrate.api.nvidia.com/v1``. It speaks the same wire shapes as Groq, so this
module adds only what differs and reuses ``groq.GroqModel`` for the rest (retry, pacing window,
timeouts, redaction, tool-call mapping):

- the key: ``NVIDIA_API_KEY``, else the file ``~/.config/clinic-spike/nvidia_api_key``;
- the pace: under about 40 requests a minute, with 429 backed off by the adapter;
- no Groq-only request fields (``include_reasoning``, ``reasoning_effort``);
- the free credits, not a daily token count, are the limit: HTTP 402 stops the run cleanly.

The key is never printed, logged or put in a message; callers only learn that it exists.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from .groq import GroqKeyMissing, GroqKeyUnusable

NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_KEY_ENV = "NVIDIA_API_KEY"
NVIDIA_KEY_FILE = Path("~/.config/clinic-spike/nvidia_api_key").expanduser()
# The newest MiniMax model that the endpoint lists (checked live on 2026-12-15: M2.x are not
# listed, this is the only MiniMax one).
DEFAULT_NVIDIA_MODEL = "minimaxai/minimax-m3.1-flash"
RPM_SAFE = 38  # the adapter's own window: under the brief's "about 40 a minute"
MAX_REQUEST_TOKENS = 100_000  # no per-minute token limit is published; a sanity bound only
NO_DAILY_LIMIT = 10**9  # budgets are not the limit here: the free credits are
MAX_KEY_LENGTH = 256


def load_nvidia_key(env: Mapping[str, str] | None = None, key_file: Path = NVIDIA_KEY_FILE) -> str:
    """The key from ``NVIDIA_API_KEY``, else from the key file; never an empty one."""
    env = os.environ if env is None else env
    key = (env.get(NVIDIA_KEY_ENV) or "").strip()
    where = f"${NVIDIA_KEY_ENV}"
    if not key:
        where = str(key_file)
        try:
            key = key_file.read_text().strip()
            mode = key_file.stat().st_mode
        except OSError:
            key, mode = "", 0
        if not key:
            raise GroqKeyMissing(
                f"No NVIDIA API key found: set {NVIDIA_KEY_ENV} or put the key in {key_file} "
                "(chmod 600). Never paste a key into a chat, a ticket or a repository file."
            )
        if mode & 0o077:
            raise GroqKeyUnusable(
                f"The key file {key_file} can be read by other users (mode {mode & 0o777:03o}). "
                f"Run: chmod 600 {key_file}. Nothing was sent."
            )
    if len(key) > MAX_KEY_LENGTH or any(ch.isspace() for ch in key):
        raise GroqKeyUnusable(
            f"The NVIDIA key in {where} does not look like a single API key (it must be only "
            "the key, on one line, with no spaces). Nothing was sent."
        )
    return key
