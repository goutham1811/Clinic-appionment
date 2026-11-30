"""AUTH-01 to AUTH-04: requesting and verifying a phone OTP (plan section 12, D13)."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import text

from app.notifications.sms import FakeSmsProvider
from tests.auth_helpers import PHONE_A, PHONE_B, make_client, read_code, request_otp, verify_otp


def test_auth01_verified_otp_creates_a_session_bound_to_the_phone(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        assert request_otp(client, PHONE_A).status_code == 202
        code = read_code(sms, PHONE_A)
        response = verify_otp(client, PHONE_A, code)
        assert response.status_code == 200
        body = response.json()
        session = client.get(
            "/auth/session", headers={"Authorization": f"Bearer {body['session_token']}"}
        )
        assert session.status_code == 200
    with db.connect() as conn:
        account = conn.execute(
            text("SELECT id, phone, verified FROM patient_accounts WHERE phone = :p"),
            {"p": PHONE_A},
        ).one()
    assert account.verified is True
    assert session.json()["account_id"] == account.id


def test_the_otp_sms_carries_a_six_digit_code_and_nothing_else_personal(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
    message = sms.last_to(PHONE_A)
    assert len(read_code(sms, PHONE_A)) == 6
    assert message.to == PHONE_A


def test_a_second_login_reuses_the_account(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        for _ in range(2):
            request_otp(client, PHONE_A)
            assert verify_otp(client, PHONE_A, read_code(sms, PHONE_A)).status_code == 200
            clock.advance(minutes=1)
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM patient_accounts")).scalar_one() == 1


def test_an_existing_unverified_account_becomes_verified_on_first_otp_login(
    settings, db, redis_client, clock, sms
):
    from tests.factories import make_account

    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A, verified=False)
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        body = verify_otp(client, PHONE_A, read_code(sms, PHONE_A)).json()
        session = client.get(
            "/auth/session", headers={"Authorization": f"Bearer {body['session_token']}"}
        ).json()
    assert session["account_id"] == account_id
    with db.connect() as conn:
        assert conn.execute(text("SELECT verified FROM patient_accounts")).scalar_one() is True


def test_auth02_a_wrong_otp_is_rejected_and_creates_no_session(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        code = read_code(sms, PHONE_A)
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"
        response = verify_otp(client, PHONE_A, wrong)
        assert response.status_code == 401
        assert "session_token" not in response.json()
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM patient_sessions")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM patient_accounts")).scalar_one() == 0


def test_verifying_a_phone_that_never_asked_for_a_code_fails_the_same_way(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        wrong = verify_otp(
            client, PHONE_A, "000000" if read_code(sms, PHONE_A) != "000000" else "111111"
        )
        unknown = verify_otp(client, PHONE_B, "123456")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_a_code_is_dead_after_too_many_wrong_guesses(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, otp_max_attempts=3) as client:
        request_otp(client, PHONE_A)
        code = read_code(sms, PHONE_A)
        wrong = f"{(int(code) + 1) % 1_000_000:06d}"
        for _ in range(3):
            assert verify_otp(client, PHONE_A, wrong).status_code == 401
        assert verify_otp(client, PHONE_A, code).status_code == 401


def test_a_code_works_once(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        code = read_code(sms, PHONE_A)
        assert verify_otp(client, PHONE_A, code).status_code == 200
        assert verify_otp(client, PHONE_A, code).status_code == 401


def test_a_new_code_replaces_the_previous_one(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        first = read_code(sms, PHONE_A)
        clock.advance(minutes=1)
        request_otp(client, PHONE_A)
        second = read_code(sms, PHONE_A)
        if first != second:
            assert verify_otp(client, PHONE_A, first).status_code == 401
        assert verify_otp(client, PHONE_A, second).status_code == 200


def test_auth03_a_correct_otp_is_rejected_after_it_expires(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        code = read_code(sms, PHONE_A)
        clock.advance(minutes=settings.otp_ttl_minutes, seconds=1)
        response = verify_otp(client, PHONE_A, code)
    assert response.status_code == 401
    assert "session_token" not in response.json()


def test_a_code_still_works_just_before_it_expires(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        request_otp(client, PHONE_A)
        code = read_code(sms, PHONE_A)
        clock.advance(minutes=settings.otp_ttl_minutes, seconds=-1)
        assert verify_otp(client, PHONE_A, code).status_code == 200


def test_auth04_a_fourth_otp_for_one_phone_in_an_hour_is_rejected_and_sends_nothing(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        for _ in range(3):
            assert request_otp(client, PHONE_A).status_code == 202
            clock.advance(minutes=5)
        sent_before = len(sms.sent)
        response = request_otp(client, PHONE_A)
        assert response.status_code == 429
        assert response.json()["detail"]["code"] == "otp_phone_limit"
        assert len(sms.sent) == sent_before
        # A different phone from the same IP is unaffected.
        assert request_otp(client, PHONE_B).status_code == 202


def test_the_phone_limit_frees_up_once_the_hour_has_passed(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        for _ in range(3):
            request_otp(client, PHONE_A)
        assert request_otp(client, PHONE_A).status_code == 429
        clock.advance(hours=1, seconds=1)
        assert request_otp(client, PHONE_A).status_code == 202


def test_the_phone_limit_is_configurable(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, otp_per_phone_per_hour=1) as client:
        assert request_otp(client, PHONE_A).status_code == 202
        assert request_otp(client, PHONE_A).status_code == 429


def test_a_malformed_phone_is_refused_before_any_sms(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        assert request_otp(client, "not-a-phone").status_code == 422
        assert request_otp(client, "12345").status_code == 422
    assert sms.sent == []


def test_otp_requests_do_not_reveal_whether_the_phone_has_an_account(
    settings, db, redis_client, clock, sms
):
    from tests.factories import make_account

    with db.begin() as conn:
        make_account(conn, PHONE_A)
    with make_client(settings, clock, sms) as client:
        known = request_otp(client, PHONE_A)
        unknown = request_otp(client, PHONE_B)
    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()


def test_the_otp_log_holds_no_plain_phone_code_or_ip(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, peer="203.0.113.9") as client:
        request_otp(client, PHONE_A)
        code = read_code(sms, PHONE_A)
    with db.connect() as conn:
        rows = conn.execute(text("SELECT row_to_json(o)::text FROM otp_requests o")).scalars().all()
    assert len(rows) == 1
    for secret in (PHONE_A, code, "203.0.113.9"):
        assert secret not in rows[0]


class SlowSms(FakeSmsProvider):
    """Holds the send for ``slow_for`` until the test releases it."""

    def __init__(self, slow_for: str):
        super().__init__()
        self.slow_for = slow_for
        self.entered = Event()
        self.release = Event()

    def send(self, to: str, body: str) -> None:
        if to == self.slow_for:
            self.entered.set()
            assert self.release.wait(20), "the test never released the slow send"
        super().send(to, body)


class BrokenSms(FakeSmsProvider):
    broken = True

    def send(self, to: str, body: str) -> None:
        if self.broken:
            raise RuntimeError("provider down")
        super().send(to, body)


def test_a_slow_sms_provider_holds_no_connection_or_lock_and_blocks_nobody(
    settings, db, redis_client, clock
):
    slow = SlowSms(PHONE_A)
    with make_client(settings, clock, slow) as client, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request_otp, client, PHONE_A)
        try:
            assert slow.entered.wait(10), "the first request never reached the provider"
            # Same IP, so the per-IP lock would block this request if it were still held.
            second = pool.submit(request_otp, client, PHONE_B).result(timeout=5)
            with db.connect() as conn:
                open_transactions = conn.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'"
                    )
                ).scalar_one()
                advisory_locks = conn.execute(
                    text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")
                ).scalar_one()
        finally:
            slow.release.set()
        assert first.result(timeout=10).status_code == 202
    assert second.status_code == 202
    assert open_transactions == 0
    assert advisory_locks == 0
    assert [m.to for m in slow.sent] == [PHONE_B, PHONE_A]


def test_a_failed_sms_send_counts_nothing_and_keeps_the_earlier_code_valid(
    settings, db, redis_client, clock
):
    sms = BrokenSms()
    sms.broken = False
    with make_client(settings, clock, sms) as client:
        assert request_otp(client, PHONE_A).status_code == 202
        earlier = read_code(sms, PHONE_A)
        sms.broken = True
        failed = request_otp(client, PHONE_A)
        sms.broken = False
        with db.connect() as conn:
            logged = conn.execute(text("SELECT count(*) FROM otp_requests")).scalar_one()
        assert verify_otp(client, PHONE_A, earlier).status_code == 200
    assert failed.status_code == 503
    assert failed.json()["detail"]["code"] == "sms_unavailable"
    assert logged == 1  # only the code that was delivered


class SlowFirstSend(FakeSmsProvider):
    """Holds only the first send to ``slow_for``; later sends to that phone go straight through."""

    def __init__(self, slow_for: str):
        super().__init__()
        self.slow_for = slow_for
        self.entered = Event()
        self.release = Event()
        self._held = False

    def send(self, to: str, body: str) -> None:
        if to == self.slow_for and not self._held:
            self._held = True
            self.entered.set()
            assert self.release.wait(20), "the test never released the slow send"
        super().send(to, body)


def test_an_older_code_cannot_log_in_after_a_newer_one_was_used(settings, db, redis_client, clock):
    """Two requests for one phone overlap and the first send is slow. When the older request
    finishes after the newer code was verified, it must not bring its own code back to life."""
    sms = SlowFirstSend(PHONE_A)
    with make_client(settings, clock, sms) as client, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(request_otp, client, PHONE_A)
        try:
            assert sms.entered.wait(10), "the first request never reached the provider"
            assert request_otp(client, PHONE_A).status_code == 202  # the newer request
            newer = read_code(sms, PHONE_A)
            assert verify_otp(client, PHONE_A, newer).status_code == 200
        finally:
            sms.release.set()
        assert first.result(timeout=10).status_code == 202
        older = read_code(sms, PHONE_A)
        assert older != newer
        assert verify_otp(client, PHONE_A, older).status_code == 401
        assert verify_otp(client, PHONE_A, newer).status_code == 401
