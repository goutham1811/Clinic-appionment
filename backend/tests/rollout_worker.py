"""A separate worker process for NFR-21. It reads the shared rollout state the way a second
API worker would and prints one JSON line when it first sees the awaited change.

Usage: python -m tests.rollout_worker <database_url> <refresh_seconds> <agent> <what>
``what`` is ``disabled`` (wait until the agent is disabled) or ``stable-v1`` (wait until a
canary for the agent is gone for session ``probe-0``).
"""

import json
import sys
import time

from assistant.rollout import CANDIDATES, AgentVersion, SharedRollout

from app.config import Settings
from app.db import make_engine
from app.rollout_store import PgRolloutStore


def main() -> None:
    url, refresh, agent, what = sys.argv[1], float(sys.argv[2]), sys.argv[3], sys.argv[4]
    base = CANDIDATES[agent]["v1"]
    CANDIDATES[agent]["v2"] = AgentVersion("v2", base.prompt + " (v2)", base.allowlist)
    engine = make_engine(Settings(environment="test", database_url=url))
    rollout = SharedRollout(PgRolloutStore(engine), refresh_seconds=refresh)

    def seen() -> bool:
        if what == "disabled":
            return agent in rollout.disabled
        return rollout.resolve(agent, "probe-0").version == "v1"

    def on_canary() -> bool:  # canary at 100%: every session sees v2 until it is rolled back
        return rollout.resolve(agent, "probe-0").version == "v2"

    if what == "stable-v1":  # wait for the canary to appear, then for it to go
        while not on_canary():
            time.sleep(0.05)
    seen()  # the first read loads and caches the state, so a later change must be refreshed
    print(json.dumps({"ready": True}), flush=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if seen():
            print(json.dumps({"seen": True, "at": time.time()}), flush=True)
            return
        time.sleep(0.05)
    print(json.dumps({"seen": False}), flush=True)


if __name__ == "__main__":
    main()
