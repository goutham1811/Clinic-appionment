"""Patient OTP login, rate limits, and session limits (30 min idle, 12 h hard cap)."""

from __future__ import annotations

from tests.conftest import auth, login_patient

PHONE = "9876543210"


def test_otp_login_creates_a_session(client, sms):
    token = login_patient(client, sms, PHONE)
    r = client.get("/auth/me", headers=auth(token))
    assert r.status_code == 200 and r.json()["role"] == "patient"
    assert sms.messages[-1][0] == "+919876543210"  # normalised


def test_phone_formats_are_normalised_to_one_account(client, sms):
    t1 = login_patient(client, sms, "98765 43210")
    t2 = login_patient(client, sms, "+91-9876543210")
    me1 = client.get("/auth/me", headers=auth(t1)).json()["user_id"]
    me2 = client.get("/auth/me", headers=auth(t2)).json()["user_id"]
    assert me1 == me2


def test_invalid_phone_is_rejected(client):
    assert client.post("/auth/otp/request", json={"phone": "12345"}).status_code == 422


def test_wrong_code_is_rejected(client, sms):
    client.post("/auth/otp/request", json={"phone": PHONE})
    wrong = "000000" if sms.last_code() != "000000" else "111111"
    assert client.post("/auth/otp/verify", json={"phone": PHONE, "code": wrong}).status_code == 401


def test_code_cannot_be_used_twice(client, sms):
    client.post("/auth/otp/request", json={"phone": PHONE})
    code = sms.last_code()
    assert client.post("/auth/otp/verify", json={"phone": PHONE, "code": code}).status_code == 200
    assert client.post("/auth/otp/verify", json={"phone": PHONE, "code": code}).status_code == 401


def test_code_expires(client, sms, clock):
    client.post("/auth/otp/request", json={"phone": PHONE})
    code = sms.last_code()
    clock.advance(minutes=6)
    assert client.post("/auth/otp/verify", json={"phone": PHONE, "code": code}).status_code == 401


def test_code_is_locked_after_too_many_wrong_attempts(client, sms):
    client.post("/auth/otp/request", json={"phone": PHONE})
    code = sms.last_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        client.post("/auth/otp/verify", json={"phone": PHONE, "code": wrong})
    # even the right code no longer works
    assert client.post("/auth/otp/verify", json={"phone": PHONE, "code": code}).status_code == 401


def test_verify_without_a_request_fails(client):
    assert client.post("/auth/otp/verify", json={"phone": PHONE, "code": "123456"}).status_code == 401


def test_three_requests_per_phone_per_hour(client, clock):
    for _ in range(3):
        assert client.post("/auth/otp/request", json={"phone": PHONE}).status_code == 202
    r = client.post("/auth/otp/request", json={"phone": PHONE})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    clock.advance(hours=1, minutes=1)
    assert client.post("/auth/otp/request", json={"phone": PHONE}).status_code == 202


def test_per_ip_cap_across_different_phones(client):
    for i in range(10):
        assert client.post("/auth/otp/request", json={"phone": f"90000000{i:02d}"}).status_code == 202
    assert client.post("/auth/otp/request", json={"phone": "9000000099"}).status_code == 429


def test_a_different_ip_is_not_blocked_by_another_ips_cap(client, ip):
    for i in range(10):
        client.post("/auth/otp/request", json={"phone": f"90000000{i:02d}"})
    ip.value = "198.51.100.7"
    assert client.post("/auth/otp/request", json={"phone": "9000000099"}).status_code == 202


def test_no_token_is_unauthorized(client):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers=auth("not-a-real-token")).status_code == 401


def test_idle_session_ends_after_30_minutes(client, sms, clock):
    token = login_patient(client, sms, PHONE)
    clock.advance(minutes=31)
    assert client.get("/auth/me", headers=auth(token)).status_code == 401


def test_activity_slides_the_idle_window(client, sms, clock):
    token = login_patient(client, sms, PHONE)
    for _ in range(3):
        clock.advance(minutes=20)
        assert client.get("/auth/me", headers=auth(token)).status_code == 200


def test_hard_cap_of_12_hours_even_when_active(client, sms, clock):
    token = login_patient(client, sms, PHONE)
    for _ in range(35):  # 11 h 40 min of activity, always inside the idle window
        clock.advance(minutes=20)
        assert client.get("/auth/me", headers=auth(token)).status_code == 200
    clock.advance(minutes=20)  # 12 h 00 min
    assert client.get("/auth/me", headers=auth(token)).status_code == 401


def test_an_ended_session_stays_ended(client, sms, clock):
    token = login_patient(client, sms, PHONE)
    clock.advance(minutes=31)
    client.get("/auth/me", headers=auth(token))
    clock.advance(seconds=-1800)  # even if time were to go back, the session was revoked
    assert client.get("/auth/me", headers=auth(token)).status_code == 401


def test_logout_revokes_the_session(client, sms):
    token = login_patient(client, sms, PHONE)
    assert client.post("/auth/logout", headers=auth(token)).status_code == 204
    assert client.get("/auth/me", headers=auth(token)).status_code == 401


def test_new_login_gives_a_new_session(client, sms):
    t1 = login_patient(client, sms, PHONE)
    t2 = login_patient(client, sms, PHONE)
    assert t1 != t2
    client.post("/auth/logout", headers=auth(t1))
    assert client.get("/auth/me", headers=auth(t2)).status_code == 200
