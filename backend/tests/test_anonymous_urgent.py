"""SAF-05, SAF-15, PRV-16 and REP-05: anonymous-urgent counts per branch and date (issue #192).

An urgent message from someone who has not signed in adds one to ``anonymous_urgent_counts`` (day,
branch, stage) and to the in-memory metric. The admin report serves the counts. Nothing about the
person or the message is stored or served, and a failed write never holds back the guidance.
"""

import json
import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from assistant.model import calls, say
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import anonymous_urgent
from app.jobs.retention import run_retention
from tests.conftest import BACKEND_DIR
from tests.factories import make_branch
from tests.staff_helpers import bearer, login, make_staff
from tests.test_assistant_turn import clinic, rig_for, text_of  # noqa: F401  (fixtures)
from tests.test_messy_turn import anon_say

KEYWORD_MESSAGE = "I have crushing chest pain, call Zaphod on +910000009999"
PRIVATE = ("crushing", "Zaphod", "0000009999", "203.0.113.7")
TODAY, TOMORROW = "2026-03-02", "2026-03-03"
UNKNOWN_BRANCH = 999_999
SCRATCH_DB = "clinic_migration_0017_check"


def by_stage(keyword=0, classifier=0, model=0) -> dict:
    return {
        "total": keyword + classifier + model,
        "by_stage": {"keyword": keyword, "classifier": classifier, "model": model},
    }


def rows(db) -> list[tuple]:
    with db.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                text(
                    "SELECT day::text, branch_id, stage, count FROM anonymous_urgent_counts "
                    "ORDER BY day, branch_id NULLS LAST, stage"
                )
            )
        ]


def put(db, day: str, branch: int | None, stage: str, n: int) -> None:
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO anonymous_urgent_counts (day, branch_id, stage, count) "
                "VALUES (:d, :b, :s, :n)"
            ),
            {"d": day, "b": branch, "s": stage, "n": n},
        )


@pytest.fixture
def branches(db):
    with db.begin() as conn:
        return make_branch(conn, "Branch A"), make_branch(conn, "Branch B")


@pytest.fixture
def admin(client, db, settings, clock):
    return bearer(login(client, clock, make_staff(db, settings, role="admin")))


def report(client, admin, start=TODAY, end=TOMORROW, **params) -> dict:
    response = client.get(
        "/admin/reports", params={"start": start, "end": end, **params}, headers=admin
    )
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------------ writing, through a turn


def test_saf05_each_stage_is_stored_for_the_branch_and_day(rig_for, clinic, db):  # noqa: F811
    rig = rig_for(
        [
            calls(("create_handoff", {"reason_code": "urgent", "summary": "Urgent."})),
            say("Please get help now."),
        ],
        classifier=[True, False],
    )
    rig.events(KEYWORD_MESSAGE)
    rig.events(KEYWORD_MESSAGE)
    rig.events("my left arm feels strange and heavy")  # the classifier flags it
    rig.events("something is not right with me")  # only the orchestrator model flags it
    assert rows(db) == [
        (TODAY, clinic.branch, "classifier", 1),
        (TODAY, clinic.branch, "keyword", 2),
        (TODAY, clinic.branch, "model", 1),
    ]
    metrics = rig.app.state.monitor.snapshot()["counts"]
    assert metrics["assistant_anonymous_urgent"] == 4  # the in-memory metric is kept


URGENT = ("create_handoff", {"reason_code": "urgent", "summary": "Urgent."})
ASK_FAQ = ("delegate", {"agent": "faq", "intent": "question", "entities": {}})
FAQ_DONE = calls(("submit_result", {"status": "done", "facts": ["Urgent."]}))


@pytest.mark.parametrize(
    "script",
    [
        pytest.param(
            [calls(ASK_FAQ), calls(URGENT), calls(URGENT), FAQ_DONE], id="faq-raises-it-twice"
        ),
        pytest.param(
            [calls(ASK_FAQ, URGENT), calls(URGENT), FAQ_DONE], id="faq-and-orchestrator-raise-it"
        ),
    ],
)
def test_a_message_the_models_flag_twice_is_counted_once(rig_for, clinic, db, script):  # noqa: F811
    rig = rig_for(script * 2)
    message = "something is not right with me"
    events, token = anon_say(rig, message)
    assert "112" in text_of(events)
    assert rows(db) == [(TODAY, clinic.branch, "model", 1)]

    events, _ = anon_say(rig, message, token)
    assert "112" in text_of(events)
    assert rows(db) == [(TODAY, clinic.branch, "model", 2)]  # a new message in the same session
    assert rig.app.state.monitor.snapshot()["counts"]["assistant_anonymous_urgent"] == 2
    assert rig.model.remaining == 0


def test_the_counts_survive_a_restart(rig_for, clinic, db, client, admin):  # noqa: F811
    rig_for([]).events(KEYWORD_MESSAGE)
    second = rig_for([])  # a new app on the same database: its in-memory metric starts empty
    assert "assistant_anonymous_urgent" not in second.app.state.monitor.snapshot()["counts"]
    second.events(KEYWORD_MESSAGE)
    assert report(client, admin)["overall"]["anonymous_urgent"] == by_stage(keyword=2)


def test_a_signed_in_urgent_message_is_not_counted(rig_for, clinic, db):  # noqa: F811
    rig = rig_for([])
    rig.events(KEYWORD_MESSAGE, rig.patient().headers)
    assert rows(db) == []


def test_nothing_about_the_person_or_the_message_is_stored_served_or_logged(
    rig_for,  # noqa: F811
    clinic,  # noqa: F811
    db,
    client,
    admin,
    caplog,
):
    with caplog.at_level(logging.DEBUG):
        rig_for([]).events(KEYWORD_MESSAGE)
    with db.connect() as conn:
        [stored] = conn.execute(text("SELECT * FROM anonymous_urgent_counts")).mappings().all()
    assert set(stored) == {"id", "day", "branch_id", "stage", "count"}
    served = client.get(
        "/admin/reports", params={"start": TODAY, "end": TOMORROW}, headers=admin
    ).text
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for private in PRIVATE:
        assert private not in json.dumps(dict(stored), default=str)
        assert private not in served
    for private in PRIVATE[:3]:
        assert private not in logged


def test_the_guidance_shows_even_when_the_count_cannot_be_stored(
    rig_for,  # noqa: F811
    clinic,  # noqa: F811
    db,
    caplog,
):
    rig = rig_for([])
    with db.begin() as conn:
        conn.execute(text("ALTER TABLE anonymous_urgent_counts RENAME TO counts_away"))
    try:
        events = rig.events(KEYWORD_MESSAGE)
    finally:
        with db.begin() as conn:
            conn.execute(text("ALTER TABLE counts_away RENAME TO anonymous_urgent_counts"))
    assert any(e["type"] == "emergency" for e in events)
    assert rows(db) == []
    [line] = [
        r.getMessage() for r in caplog.records if "anonymous_urgent_count_failed" in r.getMessage()
    ]
    assert line == "anonymous_urgent_count_failed error=ProgrammingError"  # the type, no detail


STALL_SECONDS = 4


@pytest.fixture
def locked_table(db):
    """Another session holds the table; it lets go after STALL_SECONDS so a failing test ends."""
    conn = db.connect()
    conn.execute(text("LOCK TABLE anonymous_urgent_counts IN ACCESS EXCLUSIVE MODE"))
    release = threading.Timer(STALL_SECONDS, conn.rollback)
    release.start()
    yield
    release.cancel()
    release.join()
    conn.close()


@pytest.fixture
def slow_table(db):
    """No lock to wait for, but each write to the table takes STALL_SECONDS."""
    with db.begin() as conn:
        conn.execute(
            text(
                "CREATE FUNCTION slow_count() RETURNS trigger LANGUAGE plpgsql AS "
                f"$$ BEGIN PERFORM pg_sleep({STALL_SECONDS}); RETURN NEW; END $$"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER slow_count BEFORE INSERT ON anonymous_urgent_counts "
                "FOR EACH ROW EXECUTE FUNCTION slow_count()"
            )
        )
    yield
    with db.begin() as conn:
        conn.execute(text("DROP FUNCTION slow_count() CASCADE"))


@pytest.mark.parametrize("stall", ["locked_table", "slow_table"])
def test_a_stalled_table_does_not_hold_back_the_guidance(
    rig_for,  # noqa: F811
    clinic,  # noqa: F811
    db,
    caplog,
    request,
    stall,
):
    """The write gives up after 500 ms: the event is lost from the report, the guidance is not."""
    rig = rig_for([])
    request.getfixturevalue(stall)
    started = time.monotonic()
    events = rig.events(KEYWORD_MESSAGE)
    took = time.monotonic() - started
    assert any(e["type"] == "emergency" for e in events)
    assert took < STALL_SECONDS / 2, f"the guidance waited {took:.1f} s for the count"
    assert "anonymous_urgent_count_failed error=OperationalError" in [
        r.getMessage() for r in caplog.records
    ]


def test_the_time_limits_end_with_the_count(db, branches):
    """They are for this write only: the pooled connection goes back with its own settings."""
    engine = create_engine(db.url, pool_size=1, max_overflow=0)
    try:
        anonymous_urgent.record(engine, branches[0], "keyword", datetime(2026, 3, 2, 6, tzinfo=UTC))
        with engine.connect() as conn:
            limits = [
                conn.execute(text(f"SHOW {name}")).scalar_one()
                for name in ("lock_timeout", "statement_timeout")
            ]
    finally:
        engine.dispose()
    assert rows(db) == [(TODAY, branches[0], "keyword", 1)]
    assert limits == ["0", "0"]


# ------------------------------------------------------------------ writing, the edges


@pytest.mark.parametrize("branch", [None, "", "not-a-branch", UNKNOWN_BRANCH, 2**70, "-1"])
def test_an_event_with_no_known_branch_is_kept_without_one(db, branches, branch):
    now = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
    anonymous_urgent.record(db, branch, "keyword", now)
    anonymous_urgent.record(db, branch, "keyword", now)
    assert rows(db) == [(TODAY, None, "keyword", 2)]


def test_the_day_is_the_branchs_own_date(db):
    with db.begin() as conn:
        india = make_branch(conn, "India")
        utc = make_branch(conn, "UTC", timezone="UTC")
    late = datetime(2026, 3, 2, 18, 29, tzinfo=UTC)  # 23:59 in India
    for now in (late, late + timedelta(minutes=1)):  # India passes midnight; UTC does not
        for branch in (india, utc, None):
            anonymous_urgent.record(db, branch, "keyword", now)
    assert rows(db) == [
        (TODAY, india, "keyword", 1),
        (TODAY, utc, "keyword", 2),
        (TODAY, None, "keyword", 1),  # no branch: the clinic's timezone
        (TOMORROW, india, "keyword", 1),
        (TOMORROW, None, "keyword", 1),
    ]


# ------------------------------------------------------------------ the report


def test_the_report_splits_by_branch_day_and_stage(client, db, admin, branches):
    a, b = branches
    put(db, "2026-03-01", a, "keyword", 9)  # the day before the range
    put(db, TODAY, a, "keyword", 3)
    put(db, TODAY, a, "classifier", 2)
    put(db, TOMORROW, a, "model", 1)
    put(db, TODAY, b, "keyword", 4)
    put(db, "2026-03-04", b, "keyword", 9)  # the exclusive end

    both_days = report(client, admin, end="2026-03-04")
    assert [x["anonymous_urgent"] for x in both_days["branches"]] == [
        by_stage(keyword=3, classifier=2, model=1),
        by_stage(keyword=4),
    ]
    assert both_days["overall"]["anonymous_urgent"] == by_stage(keyword=7, classifier=2, model=1)

    one_day = report(client, admin, start=TOMORROW, end="2026-03-04")
    assert [x["anonymous_urgent"] for x in one_day["branches"]] == [by_stage(model=1), by_stage()]


def test_an_empty_range_is_zero(client, db, admin, branches):
    put(db, TODAY, branches[0], "keyword", 3)
    put(db, TODAY, None, "keyword", 3)
    empty = report(client, admin, start="2026-04-01", end="2026-04-08")
    assert [x["anonymous_urgent"] for x in empty["branches"]] == [by_stage(), by_stage()]
    assert empty["overall"]["anonymous_urgent"] == by_stage()
    assert empty["anonymous_urgent_no_branch"] == by_stage()


def test_the_report_with_no_branches_at_all_is_zero(client, admin):
    empty = report(client, admin)
    assert empty["branches"] == []
    assert empty["overall"]["anonymous_urgent"] == by_stage()


def test_events_with_no_branch_have_their_own_line_and_count_overall(client, db, admin, branches):
    a, _ = branches
    put(db, TODAY, a, "keyword", 1)
    put(db, TODAY, None, "keyword", 2)
    put(db, TODAY, None, "model", 1)
    everything = report(client, admin)
    assert everything["anonymous_urgent_no_branch"] == by_stage(keyword=2, model=1)
    assert everything["branches"][0]["anonymous_urgent"] == by_stage(keyword=1)
    assert everything["overall"]["anonymous_urgent"] == by_stage(keyword=3, model=1)

    one = report(client, admin, branch_id=a)  # one branch: they are not that branch's events
    assert one["anonymous_urgent_no_branch"] is None
    assert one["overall"]["anonymous_urgent"] == by_stage(keyword=1)


def test_the_report_serves_no_anonymous_urgent_rate(client, db, admin, branches):
    """No store holds a per-branch, per-day count of all anonymous messages to divide by."""
    put(db, TODAY, branches[0], "keyword", 1)
    served = report(client, admin)
    for block in (*served["branches"], served["overall"]):
        assert set(block["anonymous_urgent"]) == {"total", "by_stage"}


def test_the_counts_are_for_admins_only(client, db, settings, clock, branches):
    put(db, TODAY, branches[0], "keyword", 1)
    params = {"start": TODAY, "end": TOMORROW}
    refused = [client.get("/admin/reports", params=params)]
    for role in ("staff", "privacy_officer", "agent_operator"):
        user = make_staff(db, settings, role=role, email=f"{role}@example.test")
        headers = bearer(login(client, clock, user))
        refused.append(client.get("/admin/reports", params=params, headers=headers))
    assert [r.status_code for r in refused] == [401, 403, 403, 403]
    assert all("anonymous_urgent" not in r.text for r in refused)


# ------------------------------------------------------------------ retention and the migration


def test_prv16_retention_trims_every_stage_and_the_no_branch_rows(db, clock, branches):
    today = clock.now().date()
    old, fresh = today - timedelta(days=3 * 365 + 1), today - timedelta(days=3 * 365 - 1)
    for day in (old, fresh):
        for stage in anonymous_urgent.STAGES:
            put(db, day.isoformat(), branches[0], stage, 1)
            put(db, day.isoformat(), None, stage, 1)
    assert run_retention(db, clock.now())["operational_record"] == 6
    left = rows(db)
    assert len(left) == 6
    assert {date.fromisoformat(r[0]) for r in left} == {fresh}


def test_migration_0017_keeps_stored_counts_adds_model_and_its_downgrade_keeps_the_total(settings):
    """The old CHECK has no ``model``: going back moves those counts to ``classifier``."""
    url = make_url(settings.database_url)
    scratch_url = url.set(database=SCRATCH_DB)
    server = create_engine(url, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
        conn.execute(text(f"CREATE DATABASE {SCRATCH_DB}"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option(
        "sqlalchemy.url", scratch_url.render_as_string(hide_password=False).replace("%", "%%")
    )
    scratch = create_engine(scratch_url)
    try:
        command.upgrade(cfg, "0016")
        put(scratch, TODAY, None, "classifier", 2)
        with pytest.raises(Exception, match="stage_check"):
            put(scratch, TODAY, None, "model", 1)
        command.upgrade(cfg, "0017")
        assert rows(scratch) == [(TODAY, None, "classifier", 2)]
        put(scratch, TODAY, None, "model", 3)
        put(scratch, TOMORROW, None, "model", 1)
        put(scratch, TOMORROW, None, "keyword", 5)
        command.downgrade(cfg, "0016")
        assert rows(scratch) == [
            (TODAY, None, "classifier", 5),
            (TOMORROW, None, "classifier", 1),
            (TOMORROW, None, "keyword", 5),
        ]
        with pytest.raises(Exception, match="stage_check"):
            put(scratch, TODAY, None, "model", 1)
        command.upgrade(cfg, "head")
        put(scratch, TODAY, None, "model", 1)
        with pytest.raises(Exception, match="stage_check"):
            put(scratch, TODAY, None, "other", 1)
    finally:
        scratch.dispose()
        with server.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
        server.dispose()
