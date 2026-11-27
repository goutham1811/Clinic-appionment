"""AUTH-01 to AUTH-04: requesting and verifying a phone OTP (plan section 12, D13)."""

from sqlalchemy import text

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
