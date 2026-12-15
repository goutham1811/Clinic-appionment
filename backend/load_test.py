"""A load test for the backend: the real app and PostgreSQL, a fake model, fake SMS, a fake clock.

Not part of the product and not part of ``pytest``. Run it from ``backend/`` (see
``docs/load-test.md``)::

    python load_test.py --users 60

It follows ``e2e_server.py``: it rebuilds a scratch database, loads one small synthetic clinic,
scripts the model and the urgency classifier so no model key is needed, and uses the fake SMS
provider, so it spends nothing and sends nothing. It serves the app with uvicorn on a local port
and drives it over HTTP from one thread per simulated patient. Three phases, each with ``--users``
patients at once:

1. availability reads
2. a booking mix: book through the API, hold then discard, book through the assistant turn
   endpoint, and chat only
3. concurrent holds on the same slot (``--contention-rounds`` rounds), to re-prove that one slot
   never gets two holds or two bookings

It exits 0 only if every target is met (p95 latency, error rate) and every correctness check
holds. Only counts, timings and statuses are printed: no message text, no tokens, no phones.
Synthetic data only.
"""

import argparse
import json
import math
import os
import re
import socket
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as day_time
from pathlib import Path

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from assistant.model import ModelReply, say
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.auth.sessions import create_session
from app.clock import FakeClock
from app.config import Settings
from app.db import make_engine
from app.defaults import install_defaults
from app.main import create_app
from app.notifications.sms import FakeSmsProvider
from e2e_server import ENTITIES, _call, _tool_results, _user_text
from tests.factories import (
    make_account,
    make_branch,
    make_doctor,
    make_service,
    make_shift,
    make_specialty,
)

BACKEND_DIR = Path(__file__).resolve().parent
START = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)  # Monday 09:00 in the branch timezone
FIRST_DAY = date(2026, 3, 3)
DOCTORS = 7  # 16 half-hour slots each on the morning shift: 112 slots a day
SLOTS_PER_DAY_USED = 100  # patient i books slot i % 100 of day i // 100 (7 doctors x 14 times)
ASSISTANT_PER_DOCTOR_DAY = 6  # the assistant is shown a doctor's first 6 open times of a day
ASSISTANT_FIRST_DAY = FIRST_DAY + timedelta(days=12)  # its own days, so it never meets the API
CONTENTION_DAY = FIRST_DAY + timedelta(days=30)
MAX_USERS = 1000  # API patients use days 0-9, assistant patients days 12-17, contention day 30
IST = timezone(timedelta(hours=5, minutes=30))

# The captain's placeholder targets, until the clinic gives real volume.
DEFAULT_PEAK_PER_HOUR = 60
DEFAULT_P95_SECONDS = 5.0
DEFAULT_MAX_ERROR_RATE = 0.01


def booking_day(n: int) -> date:
    return FIRST_DAY + timedelta(days=n // SLOTS_PER_DAY_USED)


def api_target(n: int, doctor_ids: list[int]) -> tuple[int, datetime]:
    """The one (doctor, start) patient n books through the API; no two patients share one."""
    s = n % SLOTS_PER_DAY_USED
    first = datetime.combine(booking_day(n), day_time(6, 0), IST)
    start = first + timedelta(minutes=30 * (s // DOCTORS))
    return doctor_ids[s % DOCTORS], start.astimezone(UTC)


def assistant_target(k: int, doctor_ids: list[int]) -> tuple[int, date, str]:
    """The (doctor, day, "HH:MM") the k-th assistant patient books: one of that doctor's first six
    times of the day, which is all the assistant is ever shown."""
    j = k // DOCTORS
    minutes = 6 * 60 + 30 * (j % ASSISTANT_PER_DOCTOR_DAY)
    day = ASSISTANT_FIRST_DAY + timedelta(days=j // ASSISTANT_PER_DOCTOR_DAY)
    return doctor_ids[k % DOCTORS], day, f"{minutes // 60:02d}:{minutes % 60:02d}"


class LoadModel:
    """Books the time that patient k is meant to get when told "book k"; otherwise one line."""

    def __init__(self, branch_id: int, service_id: int, doctor_ids: list[int]):
        self.branch_id, self.service_id, self.doctor_ids = branch_id, service_id, doctor_ids

    def create(self, request) -> ModelReply:
        results = _tool_results(request)
        last = results[-1] if results else {}
        said = _user_text(request)
        if request.role == "orchestrator":
            if results:
                if "error" in last:
                    return say("Please verify your phone number first.")
                return say(
                    "That time is held for you, but it is not booked yet. "
                    "Check the details and press Confirm to book it."
                )
            if "book" in said:
                brief = {"agent": "booking", "intent": "book_appointment", "entities": ENTITIES}
                return _call("delegate", brief, 0)
            return say("Okay.")
        doctor, day, hhmm = assistant_target(int(re.search(r"\d+", said).group()), self.doctor_ids)
        count = len(results)
        if count == 0:
            return _call("list_my_profiles", {}, count)
        if "profiles" in last:
            args = {
                "branch_id": str(self.branch_id),
                "service_id": str(self.service_id),
                "doctor_id": str(doctor),
                "date_from": day.isoformat(),
                "date_to": day.isoformat(),
            }
            return _call("get_availability", args, count)
        if "slots" in last:
            profiles = next(r for r in results if "profiles" in r)["profiles"]
            wanted = [x for x in last["slots"] if f", {hhmm} IST" in x["local_label"]]
            if not wanted:  # the time was taken: say so, the run records a failed booking
                return _call("submit_result", {"status": "failed", "facts": ["No time."]}, count)
            args = {"slot_token": wanted[0]["slot_token"], "profile_id": profiles[0]["profile_id"]}
            return _call("hold_slot", args, count)
        if "hold_id" in last:
            return _call("present_appointment", {"hold_id": last["hold_id"]}, count)
        return _call("submit_result", {"status": "done", "facts": ["The time is held."]}, count)


class NeverUrgent:
    """The urgency classifier stand-in: nothing is urgent, and nothing is remembered."""

    def is_urgent(self, text: str) -> bool:
        return False


# ---- measuring ----


@dataclass
class Sample:
    phase: str
    name: str
    seconds: float
    ok: bool


@dataclass
class Recorder:
    """Every timed request. Appends are atomic, so threads share one list."""

    samples: list[Sample] = field(default_factory=list)
    phase: str = ""

    def timed(self, client: httpx.Client, name: str, method: str, url: str, expect, **kwargs):
        """Send one request. ``expect`` is the set of statuses that count as the right answer."""
        started = time.perf_counter()
        try:
            response = client.request(method, url, **kwargs)
            _ = response.content
            ok = response.status_code in expect
        except httpx.HTTPError:
            response, ok = None, False
        self.samples.append(Sample(self.phase, name, time.perf_counter() - started, ok))
        return response


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile; 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def summarise(samples: list[Sample], wall: float | None = None) -> dict:
    seconds = [s.seconds for s in samples]
    errors = sum(1 for s in samples if not s.ok)
    out = {
        "requests": len(samples),
        "errors": errors,
        "error_rate": errors / len(samples) if samples else 0.0,
        "p50": percentile(seconds, 0.50),
        "p95": percentile(seconds, 0.95),
        "max": max(seconds, default=0.0),
    }
    if wall:
        out["requests_per_second"] = len(samples) / wall
    return out


# ---- the clinic and the server ----


def ensure_database(url: str) -> None:
    """Create the scratch database if it is missing (connects to ``postgres`` to do it)."""
    parsed = make_url(url)
    probe = create_engine(url)
    try:
        with probe.connect():
            return
    except OperationalError:
        pass
    finally:
        probe.dispose()
    admin = create_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    admin.dispose()


def build_clinic(settings: Settings):
    """Rebuild the scratch schema and load one clinic. Returns (engine, branch_id, service_id)."""
    ensure_database(settings.database_url)
    engine = make_engine(settings)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        install_defaults(conn)
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        shift = make_shift(conn, "Morning", day_time(6, 0), day_time(14, 0))
        doctor_ids = []
        for n in range(DOCTORS):
            doctor = make_doctor(
                conn,
                branch_id=branch,
                specialty_id=specialty,
                shift_id=shift,
                service_ids=[service],
                name=f"Dr. Load {n + 1}",
            )
            doctor_ids.append(doctor)
    return engine, branch, service, doctor_ids


@dataclass(frozen=True)
class Patient:
    headers: dict[str, str]
    profile_id: int


def make_patients(engine, clock, base: int, count: int) -> list[Patient]:
    """Synthetic accounts, each with a login session and its own "self" profile."""
    patients = []
    with engine.begin() as conn:
        for n in range(count):
            account_id, profile_id = make_account(conn, f"+91000{base + n:07d}")
            token, _, _ = create_session(conn, account_id, clock.now())
            patients.append(Patient({"Authorization": f"Bearer {token}"}, profile_id))
    return patients


class Server:
    """The app under uvicorn on a free local port, in a thread."""

    def __init__(self, app):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 30
        while not self.server.started:
            if time.time() > deadline or not self.thread.is_alive():
                raise RuntimeError("the load-test server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=10)


# ---- the phases ----


class Run:
    def __init__(
        self, base_url: str, branch: int, service: int, doctors: list[int], recorder: Recorder
    ):
        self.base_url, self.branch, self.service = base_url, branch, service
        self.doctors, self.rec = doctors, recorder

    def client(self, patient: Patient) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, headers=patient.headers, timeout=60)

    def availability(self, client, day: date, limit: int = SLOTS_PER_DAY_USED, name="availability"):
        params = {
            "branch_id": self.branch,
            "service_id": self.service,
            "date_from": day.isoformat(),
            "limit": limit,
        }
        response = self.rec.timed(client, name, "GET", "/availability", {200}, params=params)
        return response.json()["slots"] if response is not None and response.is_success else []

    # phase 1
    def reads(self, patient: Patient, i: int, repeat: int) -> None:
        with self.client(patient) as client:
            for r in range(repeat):
                self.availability(client, booking_day(i + r * SLOTS_PER_DAY_USED))

    # phase 2
    def mix(self, patient: Patient, i: int, confirmed: list[int]) -> None:
        kind = i % 10
        with self.client(patient) as client:
            if kind <= 6:  # 70%: through the API; one in seven discards instead of confirming
                doctor, start = api_target(i, self.doctors)
                slots = self.availability(client, booking_day(i), limit=200)
                token = next(
                    (
                        x["slot_token"]
                        for x in slots
                        if x["doctor_id"] == doctor
                        and datetime.fromisoformat(x["start_at"]) == start
                    ),
                    None,
                )
                if token is None:  # nobody else wants this time, so it must be there
                    self.rec.samples.append(Sample(self.rec.phase, "slot_missing", 0.0, False))
                    return
                body = {"slot_token": token, "profile_id": patient.profile_id}
                response = self.rec.timed(client, "hold", "POST", "/holds", {201}, json=body)
                if response is None or response.status_code != 201:
                    return
                hold_id = response.json()["id"]
                action = "discard" if kind == 6 else "confirm"
                done = self.rec.timed(client, action, "POST", f"/holds/{hold_id}/{action}", {200})
                if action == "confirm" and done is not None and done.status_code == 200:
                    confirmed.append(done.json()["appointment_id"])
            elif kind <= 8:  # 20%: through the assistant, then Confirm
                reply = self.rec.timed(
                    client,
                    "assistant_book",
                    "POST",
                    "/assistant/turn",
                    {200},
                    json={"message": f"book {(i // 10) * 2 + kind - 7}", "branch_id": self.branch},
                )
                if reply is None or reply.status_code != 200:
                    return
                pending = self.rec.timed(client, "pending_action", "GET", "/pending-action", {200})
                hold = pending.json() if pending is not None and pending.is_success else None
                if not hold:
                    self.rec.samples.append(Sample(self.rec.phase, "assistant_hold", 0.0, False))
                    return
                done = self.rec.timed(
                    client, "confirm", "POST", f"/holds/{hold['id']}/confirm", {200}
                )
                if done is not None and done.status_code == 200:
                    confirmed.append(done.json()["appointment_id"])
            else:  # 10%: chat only
                self.rec.timed(
                    client,
                    "assistant_chat",
                    "POST",
                    "/assistant/turn",
                    {200},
                    json={"message": "hello", "branch_id": self.branch},
                )

    # phase 3
    def contend(self, patients: list[Patient], round_no: int, confirmed: list[int]) -> dict:
        """Every patient asks to hold the same slot at the same moment."""
        clients = [self.client(p) for p in patients]
        try:
            tokens, ready = [], []
            for client, patient in zip(clients, patients, strict=True):
                # each patient's own token for slot ``round_no`` that day
                slots = self.availability(client, CONTENTION_DAY, name="contention_setup")
                if round_no < len(slots):  # a failed read is already counted as an error
                    tokens.append(slots[round_no]["slot_token"])
                    ready.append((client, patient))
            clients = [c for c, _ in ready]
            patients = [p for _, p in ready]
            if len(clients) < 2:
                return {"entered": len(clients), "holds": 0, "refused": 0, "late_ok": False}
            barrier = threading.Barrier(len(clients))

            def hold(client, token, patient):
                barrier.wait()
                body = {"slot_token": token, "profile_id": patient.profile_id}
                return self.rec.timed(
                    client, "contended_hold", "POST", "/holds", {201, 409}, json=body
                )

            with ThreadPoolExecutor(len(clients)) as pool:
                responses = list(pool.map(hold, clients, tokens, patients))
            codes = [r.status_code if r is not None else 0 for r in responses]
            winners = [r for r in responses if r is not None and r.status_code == 201]
            if len(winners) == 1:
                index = codes.index(201)
                done = self.rec.timed(
                    clients[index],
                    "confirm",
                    "POST",
                    f"/holds/{winners[0].json()['id']}/confirm",
                    {200},
                )
                if done is not None and done.status_code == 200:
                    confirmed.append(done.json()["appointment_id"])
                # a late hold on the booked time must still be refused
                late = [
                    self.late_hold(c, t, p)
                    for c, t, p in zip(clients, tokens, patients, strict=True)
                ]
            else:
                late = []
            return {
                "entered": len(clients),
                "holds": codes.count(201),
                "refused": codes.count(409),
                "late_ok": all(late),
            }
        finally:
            for client in clients:
                client.close()

    def late_hold(self, client, token, patient: Patient) -> bool:
        body = {"slot_token": token, "profile_id": patient.profile_id}
        response = self.rec.timed(client, "late_hold", "POST", "/holds", {409}, json=body)
        return response is not None and response.status_code == 409


# ---- correctness checks against the database ----


def check_database(engine, confirmed: list[int]) -> list[str]:
    """Return what is wrong; an empty list means the double-booking guarantee held."""
    problems = []
    with engine.connect() as conn:
        overlaps = conn.execute(
            text(
                "SELECT count(*) FROM appointments a JOIN appointments b "
                "ON a.doctor_id = b.doctor_id AND a.id < b.id "
                "AND tstzrange(a.start_at, a.end_at) && tstzrange(b.start_at, b.end_at) "
                "WHERE a.status <> 'cancelled' AND b.status <> 'cancelled'"
            )
        ).scalar_one()
        booked = conn.execute(text("SELECT count(*) FROM appointments")).scalar_one()
        double_pending = conn.execute(
            text(
                "SELECT count(*) FROM (SELECT doctor_id, start_at FROM pending_actions "
                "WHERE status = 'pending' AND type = 'booking' "
                "GROUP BY doctor_id, start_at HAVING count(*) > 1) t"
            )
        ).scalar_one()
        two_holds = conn.execute(
            text(
                "SELECT count(*) FROM (SELECT account_id FROM pending_actions "
                "WHERE status = 'pending' GROUP BY account_id HAVING count(*) > 1) t"
            )
        ).scalar_one()
    if overlaps:
        problems.append(f"{overlaps} pairs of overlapping appointments for one doctor")
    if double_pending:
        problems.append(f"{double_pending} slots with more than one live hold")
    if two_holds:
        problems.append(f"{two_holds} accounts with more than one live hold")
    if booked != len(set(confirmed)) or len(confirmed) != len(set(confirmed)):
        problems.append(
            f"{booked} appointments in the database but {len(confirmed)} confirmations "
            f"({len(set(confirmed))} distinct)"
        )
    return problems


# ---- the run ----


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Load test the clinic backend (fake model/SMS).")
    parser.add_argument(
        "--users",
        type=int,
        default=DEFAULT_PEAK_PER_HOUR,
        help="simulated patients active at once in each phase (default: the peak "
        "per hour, so one hour's patients arrive together)",
    )
    parser.add_argument("--reads", type=int, default=3, help="availability reads per patient")
    parser.add_argument(
        "--contention-rounds",
        type=int,
        default=3,
        help="rounds of everyone holding one slot at once",
    )
    parser.add_argument(
        "--contenders",
        type=int,
        default=None,
        help="patients per contention round (default: --users, at least 2)",
    )
    parser.add_argument(
        "--peak-per-hour",
        type=int,
        default=DEFAULT_PEAK_PER_HOUR,
        help="the target peak; the run fails if --users is below it",
    )
    parser.add_argument(
        "--p95-seconds", type=float, default=DEFAULT_P95_SECONDS, help="p95 response time target"
    )
    parser.add_argument(
        "--max-error-rate",
        type=float,
        default=DEFAULT_MAX_ERROR_RATE,
        help="error rate target, 0.01 = 1%%",
    )
    parser.add_argument("--json", type=Path, default=None, help="write the figures here")
    args = parser.parse_args(argv)
    if not 1 <= args.users <= MAX_USERS:
        parser.error(f"--users must be between 1 and {MAX_USERS}")
    if args.reads < 1 or args.contention_rounds < 0:
        parser.error("--reads must be at least 1 and --contention-rounds at least 0")
    args.contenders = max(2, args.contenders or args.users)
    if args.contention_rounds > 100:
        parser.error("--contention-rounds is at most 100")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    database_url = os.environ.get(
        "LOAD_DATABASE_URL", "postgresql+psycopg://clinic:clinic@localhost:5432/clinic_load"
    )
    if "load" not in (make_url(database_url).database or ""):
        print("refusing to rebuild a database whose name does not contain 'load'")
        return 2
    settings = Settings(
        environment="test",
        database_url=database_url,
        redis_url=os.environ.get("LOAD_REDIS_URL", "redis://localhost:6379/13"),
    )
    engine, branch, service, doctors = build_clinic(settings)
    clock = FakeClock(START)  # never advances: no hold lapses, nothing waits in real time
    app = create_app(
        settings=settings,
        clock=clock,
        sms=FakeSmsProvider(clock),
        assistant_model=LoadModel(branch, service, doctors),
        assistant_classifier=NeverUrgent(),
    )
    users = make_patients(engine, clock, 1_000_000, args.users)
    contenders = make_patients(engine, clock, 2_000_000, args.contenders)
    recorder, confirmed = Recorder(), []
    phases: dict[str, dict] = {}
    contention: list[dict] = []

    with Server(app) as server:
        run = Run(server.url, branch, service, doctors, recorder)

        def phase(name: str, work) -> None:
            recorder.phase = name
            started = time.perf_counter()
            with ThreadPoolExecutor(args.users) as pool:
                list(pool.map(work, range(args.users)))
            phases[name] = {"wall_seconds": time.perf_counter() - started}

        phase("reads", lambda i: run.reads(users[i], i, args.reads))
        phase("booking_mix", lambda i: run.mix(users[i], i, confirmed))
        recorder.phase = "contention"
        started = time.perf_counter()
        for round_no in range(args.contention_rounds):
            contention.append(run.contend(contenders, round_no, confirmed))
        phases["contention"] = {"wall_seconds": time.perf_counter() - started}
    problems = check_database(engine, confirmed)
    engine.dispose()
    for n, result in enumerate(contention, 1):
        if result["holds"] != 1:
            problems.append(
                f"contention round {n}: {result['holds']} holds won, expected exactly 1"
            )
        elif result["refused"] != result["entered"] - 1:
            problems.append(
                f"contention round {n}: {result['entered'] - 1 - result['refused']} "
                "contenders got neither a hold nor a refusal"
            )
        if not result["late_ok"]:
            problems.append(f"contention round {n}: a hold on a booked time was not refused")

    samples = recorder.samples
    overall = summarise(samples)
    figures = {
        "users": args.users,
        "contenders": args.contenders,
        "targets": {
            "peak_per_hour": args.peak_per_hour,
            "p95_seconds": args.p95_seconds,
            "max_error_rate": args.max_error_rate,
        },
        "overall": overall,
        "phases": {
            p: {**summarise([s for s in samples if s.phase == p], v["wall_seconds"]), **v}
            for p, v in phases.items()
        },
        "requests": {},
        "contention": contention,
        "correctness_problems": problems,
    }
    by_name = defaultdict(list)
    for s in samples:
        by_name[s.name].append(s)
    figures["requests"] = {n: summarise(v) for n, v in sorted(by_name.items())}

    failures = list(problems)
    if args.users < args.peak_per_hour:
        failures.append(f"--users {args.users} is below the target peak {args.peak_per_hour}")
    if overall["p95"] > args.p95_seconds:
        failures.append(f"p95 {overall['p95']:.3f}s is over {args.p95_seconds}s")
    if overall["error_rate"] > args.max_error_rate:
        failures.append(f"error rate {overall['error_rate']:.2%} is over {args.max_error_rate:.2%}")
    figures["passed"] = not failures
    figures["failures"] = failures
    report(figures)
    if args.json:
        args.json.write_text(json.dumps(figures, indent=2))
    return 0 if not failures else 1


def report(f: dict) -> None:
    print(f"\nLoad test: {f['users']} patients per phase, {f['contenders']} per contention round")
    print(f"{'request':<20}{'count':>7}{'errors':>8}{'p50 s':>9}{'p95 s':>9}{'max s':>9}")
    for name, r in f["requests"].items():
        print(
            f"{name:<20}{r['requests']:>7}{r['errors']:>8}"
            f"{r['p50']:>9.3f}{r['p95']:>9.3f}{r['max']:>9.3f}"
        )
    for name, p in f["phases"].items():
        print(
            f"phase {name}: {p['requests']} requests in {p['wall_seconds']:.1f}s "
            f"({p['requests'] / max(p['wall_seconds'], 1e-9):.1f}/s), {p['errors']} errors"
        )
    for n, c in enumerate(f["contention"], 1):
        print(f"contention round {n}: {c['holds']} hold won, {c['refused']} refused")
    o, t = f["overall"], f["targets"]
    print(
        f"overall: {o['requests']} requests, p95 {o['p95']:.3f}s (target < {t['p95_seconds']}s), "
        f"errors {o['error_rate']:.2%} (target < {t['max_error_rate']:.2%})"
    )
    print("RESULT: PASS" if f["passed"] else "RESULT: FAIL")
    for failure in f["failures"]:
        print(f"  - {failure}")


if __name__ == "__main__":
    sys.exit(main())
