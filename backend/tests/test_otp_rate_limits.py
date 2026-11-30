"""AUTH-05, AUTH-28 to AUTH-30: per-IP OTP limits and the trusted proxy hop (D40, D48)."""

import pytest
from starlette.datastructures import Headers

from app.auth.client_ip import client_ip
from tests.auth_helpers import make_client, phone, request_otp


class FakeRequest:
    def __init__(self, peer, forwarded=None):
        class _Client:
            host = peer

        self.client = _Client() if peer else None
        lines = [forwarded] if isinstance(forwarded, str) else (forwarded or [])
        self.headers = Headers(raw=[(b"x-forwarded-for", line.encode()) for line in lines])


def test_auth05_the_eleventh_otp_from_one_ip_is_rejected_and_the_metric_counts_volume(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        for n in range(10):
            assert request_otp(client, phone(n)).status_code == 202
        response = request_otp(client, phone(10))
        metrics = client.app.state.metrics
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "otp_ip_limit"
    assert len(sms.sent) == 10
    assert metrics.get("otp_requests") == 10
    assert metrics.get("otp_rate_limited_ip") == 1


def test_the_ip_cap_is_configurable(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, otp_per_ip_per_hour=2) as client:
        assert request_otp(client, phone(1)).status_code == 202
        assert request_otp(client, phone(2)).status_code == 202
        assert request_otp(client, phone(3)).status_code == 429


def test_the_ip_cap_frees_up_after_an_hour(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        for n in range(10):
            request_otp(client, phone(n))
        assert request_otp(client, phone(10)).status_code == 429
        clock.advance(hours=1, seconds=1)
        assert request_otp(client, phone(10)).status_code == 202


def test_each_ip_has_its_own_budget(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, peer="203.0.113.1") as one:
        for n in range(10):
            request_otp(one, phone(n))
        assert request_otp(one, phone(10)).status_code == 429
    with make_client(settings, clock, sms, peer="203.0.113.2") as other:
        assert request_otp(other, phone(10)).status_code == 202


def test_auth28_a_spoofed_forwarded_for_header_is_ignored(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:  # no trusted proxy configured
        for n in range(10):
            response = request_otp(client, phone(n), headers={"X-Forwarded-For": f"198.51.100.{n}"})
            assert response.status_code == 202
        spoofed = request_otp(client, phone(10), headers={"X-Forwarded-For": "198.51.100.99"})
    assert spoofed.status_code == 429


def test_auth28_behind_a_trusted_proxy_only_the_proxy_appended_hop_counts(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms, trusted_proxy_hops=1) as client:
        for n in range(10):
            # The client claims a different address each time; the proxy appends the real one.
            forwarded = f"198.51.100.{n}, 192.0.2.50"
            assert (
                request_otp(client, phone(n), headers={"X-Forwarded-For": forwarded}).status_code
                == 202
            )
        spoofed = request_otp(
            client, phone(10), headers={"X-Forwarded-For": "198.51.100.77, 192.0.2.50"}
        )
        other = request_otp(client, phone(11), headers={"X-Forwarded-For": "192.0.2.51"})
    assert spoofed.status_code == 429
    assert other.status_code == 202


@pytest.mark.parametrize(
    ("peer", "forwarded", "hops", "expected"),
    [
        ("10.0.0.1", "1.2.3.4", 0, "10.0.0.1"),  # no proxy: the header is never read
        ("10.0.0.1", "1.2.3.4", 1, "1.2.3.4"),
        ("10.0.0.1", "6.6.6.6, 1.2.3.4", 1, "1.2.3.4"),  # a client-supplied prefix is ignored
        ("10.0.0.1", "6.6.6.6, 1.2.3.4, 10.0.0.2", 2, "1.2.3.4"),  # two trusted hops
        ("10.0.0.1", None, 1, "10.0.0.1"),  # request did not come through the proxy
        ("10.0.0.1", "1.2.3.4", 2, "10.0.0.1"),  # fewer entries than trusted hops
        ("10.0.0.1", "not-an-ip", 1, "10.0.0.1"),  # garbage is never used as a key
        ("10.0.0.1", "", 1, "10.0.0.1"),
        ("2001:db8::1", "2001:db8::7", 1, "2001:db8::7"),
        # Several header lines read as one list, in order: the proxy's entry is still last.
        ("10.0.0.1", ["6.6.6.6", "1.2.3.4"], 1, "1.2.3.4"),
        ("10.0.0.1", ["6.6.6.6, 7.7.7.7", "1.2.3.4"], 1, "1.2.3.4"),
        ("10.0.0.1", ["6.6.6.6", "1.2.3.4", "10.0.0.2"], 2, "1.2.3.4"),
        ("10.0.0.1", ["6.6.6.6", ""], 1, "10.0.0.1"),  # an empty last line is not a client
        (None, "1.2.3.4", 0, "unknown"),
    ],
)
def test_client_ip_comes_only_from_the_trusted_proxy_hop(peer, forwarded, hops, expected):
    assert client_ip(FakeRequest(peer, forwarded), hops) == expected


def test_extra_and_forged_forwarded_for_lines_cannot_dodge_the_ip_cap(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms, trusted_proxy_hops=1) as client:
        for n in range(10):
            # The client sends its own lines; the proxy adds the real address as the last one.
            lines = [
                ("X-Forwarded-For", f"198.51.100.{n}"),
                ("X-Forwarded-For", f"198.51.100.{n + 100}, 203.0.113.{n}"),
                ("X-Forwarded-For", "192.0.2.50"),
            ]
            assert request_otp(client, phone(n), headers=lines).status_code == 202
        forged = [("X-Forwarded-For", "198.51.100.200"), ("X-Forwarded-For", "192.0.2.50")]
        spoofed = request_otp(client, phone(10), headers=forged)
        other = request_otp(client, phone(11), headers=[("X-Forwarded-For", "192.0.2.51")])
    assert spoofed.status_code == 429
    assert other.status_code == 202


def test_auth29_the_ip_cap_and_the_phone_cap_show_different_messages(
    settings, seeded_db, redis_client, clock, sms
):
    with seeded_db.connect() as conn:
        from sqlalchemy import text

        branch_phone = conn.execute(
            text("SELECT phone FROM branches ORDER BY id LIMIT 1")
        ).scalar_one()
    with make_client(settings, clock, sms, otp_per_ip_per_hour=3) as client:
        for n in range(3):
            request_otp(client, phone(n))
        by_ip = request_otp(client, phone(50))
    with make_client(settings, clock, sms, peer="203.0.113.99") as client:
        for _ in range(3):
            request_otp(client, phone(70))
        by_phone = request_otp(client, phone(70))
    assert by_ip.status_code == by_phone.status_code == 429
    ip_detail, phone_detail = by_ip.json()["detail"], by_phone.json()["detail"]
    assert ip_detail["code"] == "otp_ip_limit"
    assert phone_detail["code"] == "otp_phone_limit"
    assert ip_detail["message"] != phone_detail["message"]
    assert "network" in ip_detail["message"].lower()
    assert branch_phone in ip_detail["message"]
    assert "network" not in phone_detail["message"].lower()


def test_the_ip_cap_message_still_works_when_no_branch_exists_yet(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms, otp_per_ip_per_hour=1) as client:
        request_otp(client, phone(1))
        response = request_otp(client, phone(2))
    assert response.status_code == 429
    assert response.json()["detail"]["message"]


def test_rate_limit_responses_say_when_to_retry(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, otp_per_phone_per_hour=1) as client:
        request_otp(client, phone(1))
        clock.advance(minutes=20)
        response = request_otp(client, phone(1))
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) == 40 * 60


def test_auth30_an_allow_listed_branch_ip_gets_a_ceiling_of_50_an_hour(
    settings, db, redis_client, clock, sms
):
    allow = ["198.51.100.0/24"]
    with make_client(
        settings, clock, sms, trusted_proxy_hops=1, otp_branch_ip_allowlist=allow
    ) as client:
        branch = {"X-Forwarded-For": "198.51.100.20"}
        for n in range(50):
            assert request_otp(client, phone(n), headers=branch).status_code == 202
        assert request_otp(client, phone(50), headers=branch).status_code == 429
        # A non-listed IP keeps the 10 per hour cap.
        outside = {"X-Forwarded-For": "203.0.113.20"}
        for n in range(100, 110):
            assert request_otp(client, phone(n), headers=outside).status_code == 202
        assert request_otp(client, phone(110), headers=outside).status_code == 429


def test_the_allow_listed_ceiling_is_configurable_and_accepts_single_addresses(
    settings, db, redis_client, clock, sms
):
    with make_client(
        settings,
        clock,
        sms,
        trusted_proxy_hops=1,
        otp_branch_ip_allowlist=["198.51.100.20"],
        otp_per_allowlisted_ip_per_hour=12,
    ) as client:
        branch = {"X-Forwarded-For": "198.51.100.20"}
        for n in range(12):
            assert request_otp(client, phone(n), headers=branch).status_code == 202
        assert request_otp(client, phone(12), headers=branch).status_code == 429


def test_spoofing_an_allow_listed_address_does_not_raise_the_ceiling(
    settings, db, redis_client, clock, sms
):
    with make_client(
        settings, clock, sms, trusted_proxy_hops=1, otp_branch_ip_allowlist=["198.51.100.20"]
    ) as client:
        spoof = {"X-Forwarded-For": "198.51.100.20, 203.0.113.20"}
        for n in range(10):
            assert request_otp(client, phone(n), headers=spoof).status_code == 202
        assert request_otp(client, phone(10), headers=spoof).status_code == 429


def test_defaults_match_the_plan(settings):
    assert settings.otp_per_phone_per_hour == 3
    assert settings.otp_per_ip_per_hour == 10
    assert settings.otp_per_allowlisted_ip_per_hour == 50
    assert settings.otp_branch_ip_allowlist == []
    assert settings.trusted_proxy_hops == 0


def test_simultaneous_requests_cannot_slip_past_the_cap(settings, db, redis_client, clock, sms):
    from concurrent.futures import ThreadPoolExecutor

    with make_client(settings, clock, sms) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(
                pool.map(lambda n: request_otp(client, phone(n)).status_code, range(20))
            )
    assert statuses.count(202) == 10
    assert statuses.count(429) == 10
    assert len(sms.sent) == 10
