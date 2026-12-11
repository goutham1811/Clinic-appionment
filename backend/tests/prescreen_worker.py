"""A separate worker process for the shared pre-screen state (issue #118, rule 9).

Usage: python -m tests.prescreen_worker <redis_url> <database_url> <session> <failures>

It builds a PreScreen on the shared Redis and PostgreSQL, fails the classifier ``failures``
times for ``session`` (which opens the breaker and shows that session the full card), prints one
JSON line, and exits. The test then checks that another process sees the same state.
"""

import json
import sys
from datetime import UTC, datetime

from assistant.clock import FakeClock
from assistant.prescreen import BranchContact, PreScreen, PrescreenConfig, ScriptedClassifier

from app.config import Settings
from app.db import make_engine
from app.prescreen_storage import SharedPrescreenStorage

NOW = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)


def main() -> None:
    redis_url, database_url, session, failures = sys.argv[1:5]
    settings = Settings(environment="test", database_url=database_url, redis_url=redis_url)
    storage = SharedPrescreenStorage.create(settings, make_engine(settings))
    contacts = [BranchContact("branch-1", "Test Branch", "000")]
    classifier = ScriptedClassifier([ConnectionError("down")] * int(failures))
    screen = PreScreen(
        classifier,
        FakeClock(NOW),
        contacts,
        storage=storage,
        config=PrescreenConfig(),
        hash_session=lambda s: f"h:{s}",
    )
    cards = [
        screen.screen("what are your timings", session_id=session).card
        for _ in range(int(failures))
    ]
    storage.flush()
    print(json.dumps({"cards": cards}), flush=True)


if __name__ == "__main__":
    main()
