"""Tests never read ``backend/.env``.

A developer's local ``.env`` (for example ``ASSISTANT_MODE=local-scripted`` from
``docs/running-locally.md``) must not change what the suite sees. This package is imported by
pytest and by the ``python -m tests.*`` worker subprocesses, so the guard covers both. Environment
variables set on purpose (``TEST_DATABASE_URL`` and the like) still apply.
"""

from app.config import Settings

Settings.model_config["env_file"] = None
