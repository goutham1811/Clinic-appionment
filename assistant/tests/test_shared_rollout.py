"""The shared rollout state (issue #113): refresh every N seconds, fail safe, no guessing."""

import pytest

from assistant.rollout import (
    CANDIDATES,
    AgentState,
    AgentVersion,
    RolloutRefused,
    RolloutUnavailable,
    SharedRollout,
    apply_change,
)


class Store:
    def __init__(self):
        self.states: dict[str, AgentState] = {}
        self.loads = 0
        self.broken = False

    def load(self):
        self.loads += 1
        if self.broken:
            raise ConnectionError("down")
        return dict(self.states)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def v2(monkeypatch):
    base = CANDIDATES["booking"]["v1"]
    versions = {
        **CANDIDATES["booking"],
        "v2": AgentVersion("v2", base.prompt + "!", base.allowlist),
    }
    monkeypatch.setitem(CANDIDATES, "booking", versions)


def test_a_change_is_seen_after_n_seconds_and_not_before():
    store, clock = Store(), Clock()
    rollout = SharedRollout(store, refresh_seconds=5, now=clock)
    assert not rollout.is_disabled("booking")
    store.states["booking"] = AgentState(disabled=True)
    clock.t = 4.9
    assert not rollout.is_disabled("booking") and store.loads == 1
    clock.t = 5.0
    assert rollout.is_disabled("booking") and store.loads == 2


def test_unreadable_state_raises_and_the_old_copy_is_never_used():
    store, clock = Store(), Clock()
    rollout = SharedRollout(store, refresh_seconds=5, now=clock)
    rollout.disabled  # noqa: B018  (loads and caches)
    store.broken = True
    clock.t = 6
    with pytest.raises(RolloutUnavailable):
        rollout.disabled  # noqa: B018
    with pytest.raises(RolloutUnavailable):  # still unreadable: no stale copy in between
        rollout.resolve("booking", "s1")
    store.broken = False
    assert rollout.resolve("booking", "s1").version == "v1"


def test_an_unknown_stable_version_is_unavailable_not_a_guess():
    store = Store()
    store.states["booking"] = AgentState(stable="v99")
    with pytest.raises(RolloutUnavailable):
        SharedRollout(store).resolve("booking", "s1")


def test_a_canary_buckets_sessions_and_an_unknown_canary_falls_back_to_stable():
    store = Store()
    store.states["booking"] = AgentState(canary="v2", percent=100)
    assert SharedRollout(store).resolve("booking", "s1").version == "v2"
    store.states["booking"] = AgentState(canary="v77", percent=100)
    assert SharedRollout(store).resolve("booking", "s1").version == "v1"


def test_the_transition_rules():
    s = AgentState()
    s = apply_change(s, "canary", version="v2", percent=10)
    assert (s.canary, s.percent) == ("v2", 10)
    s = apply_change(s, "promote")
    assert (s.stable, s.previous, s.canary) == ("v2", "v1", None)
    s = apply_change(s, "rollback")
    assert (s.stable, s.previous) == ("v1", None)
    for action in ("promote", "rollback"):
        with pytest.raises(RolloutRefused):
            apply_change(s, action)
    assert apply_change(s, "disable").disabled and not apply_change(s, "enable").disabled
