from datetime import UTC, datetime

from app.anonymous_caps import AnonymousCaps

NOW = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)


def test_memory_fallback_is_bounded_and_still_counts_per_session(settings):
    caps = AnonymousCaps(settings, None, max_memory_keys=50)
    for i in range(500):
        caps.check(session_id=f"forged-{i}", ip="203.0.113.7", now=NOW)
    assert len(caps._memory) <= 50

    limit = settings.anonymous_messages_per_session
    verdicts = [
        caps.check(session_id="steady", ip="203.0.113.8", now=NOW) for _ in range(limit + 1)
    ]
    assert verdicts[-1] == "session"
