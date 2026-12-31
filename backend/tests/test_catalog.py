"""Catalog reads and prices (plan section 7; AVL-16, AVL-17).

Prices and policy text come back exactly as set; nothing is paraphrased.
"""

from datetime import time

import pytest
from sqlalchemy import text

from app.catalog import NotFoundError, resolve_price, search_services
from tests.factories import make_branch, make_doctor, make_service, make_shift, make_specialty


@pytest.fixture
def clinic(db):
    with db.begin() as conn:
        branch = make_branch(conn, "Riverside Test")
        other_branch = make_branch(conn, "Hillcrest Test")
        derm = make_specialty(conn, "Dermatology")
        gen = make_specialty(conn, "General Medicine")
        shift = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        skin = make_service(
            conn,
            derm,
            name="Skin consultation",
            duration_min=30,
            price="700.00",
            prep="Come with a clean face. Bring a list of current skin products.",
        )
        general = make_service(conn, gen, name="General consultation", price="500.00")
        plain = make_doctor(
            conn, branch_id=branch, specialty_id=derm, shift_id=shift, service_ids=[skin],
            name="Dr. Plain",
        )  # fmt: skip
        special = make_doctor(
            conn, branch_id=branch, specialty_id=derm, shift_id=shift, service_ids=[skin],
            name="Dr. Special", price_override="950.00",
        )  # fmt: skip
        elsewhere = make_doctor(
            conn, branch_id=other_branch, specialty_id=gen, shift_id=shift,
            service_ids=[general], name="Dr. Elsewhere",
        )  # fmt: skip
    return {
        "branch": branch,
        "other_branch": other_branch,
        "derm": derm,
        "skin": skin,
        "general": general,
        "plain": plain,
        "special": special,
        "elsewhere": elsewhere,
    }


def test_116_a_doctor_price_is_not_resolved_for_an_inactive_branch(clinic, db):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE branches SET active = false WHERE id = :b"), {"b": clinic["branch"]}
        )
    with db.connect() as conn:
        with pytest.raises(NotFoundError):
            resolve_price(conn, clinic["skin"], clinic["special"])
        assert str(resolve_price(conn, clinic["skin"])) == "700.00"  # no doctor: service price


def test_avl_16_a_per_doctor_override_is_the_price_for_that_doctor(client, clinic, db):
    details = client.get(
        f"/services/{clinic['skin']}", params={"doctor_id": clinic["special"]}
    ).json()
    assert details["price"] == "950.00"
    assert details["price_kind"] == "doctor"
    assert details["doctor_id"] == clinic["special"]
    # A doctor without an override gets the service price.
    plain = client.get(f"/services/{clinic['skin']}", params={"doctor_id": clinic["plain"]}).json()
    assert plain["price"] == "700.00"
    assert plain["price_kind"] == "doctor"
    # One function resolves the price for both.
    with db.connect() as conn:
        assert str(resolve_price(conn, clinic["skin"], clinic["special"])) == "950.00"
        assert str(resolve_price(conn, clinic["skin"], clinic["plain"])) == "700.00"


def test_avl_17_without_a_doctor_the_price_is_a_from_price_with_no_override(client, clinic):
    details = client.get(f"/services/{clinic['skin']}").json()
    assert details["price"] == "700.00"
    assert details["price_kind"] == "from"
    assert details["doctor_id"] is None


def test_service_details_carry_preparation_type_duration_and_price(client, clinic):
    details = client.get(f"/services/{clinic['skin']}").json()
    assert details["name"] == "Skin consultation"
    assert details["appointment_type"] == "consultation"
    assert details["duration_min"] == 30
    assert details["specialty"] == "Dermatology"
    assert details["currency"] == "INR"
    assert details["prep_instructions"] == (
        "Come with a clean face. Bring a list of current skin products."
    )


def test_service_details_reject_a_doctor_who_does_not_offer_the_service(client, clinic):
    response = client.get(f"/services/{clinic['skin']}", params={"doctor_id": clinic["elsewhere"]})
    assert response.status_code == 404
    assert client.get("/services/999999").status_code == 404


def test_inactive_services_are_not_listed_or_readable(client, clinic, db):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE services SET active = false WHERE id = :s"), {"s": clinic["skin"]}
        )
    assert client.get(f"/services/{clinic['skin']}").status_code == 404
    names = [s["name"] for s in client.get("/services").json()["services"]]
    assert "Skin consultation" not in names


def test_search_services_by_text_and_specialty(client, clinic):
    found = client.get("/services", params={"query": "skin"}).json()["services"]
    assert [s["name"] for s in found] == ["Skin consultation"]
    by_specialty = client.get("/services", params={"specialty": "general medicine"}).json()
    assert [s["name"] for s in by_specialty["services"]] == ["General consultation"]
    # The specialty name is searchable too.
    by_name = client.get("/services", params={"query": "dermat"}).json()["services"]
    assert [s["name"] for s in by_name] == ["Skin consultation"]
    everything = client.get("/services").json()["services"]
    assert {s["name"] for s in everything} == {"Skin consultation", "General consultation"}
    assert client.get("/services", params={"query": "zzz"}).json()["services"] == []


def test_search_treats_wildcard_characters_literally(client, clinic):
    assert client.get("/services", params={"query": "%"}).json()["services"] == []
    assert client.get("/services", params={"query": "_kin"}).json()["services"] == []


def test_list_branches_and_branch_info(client, clinic):
    branches = client.get("/branches").json()["branches"]
    assert [b["name"] for b in branches] == ["Hillcrest Test", "Riverside Test"]
    info = client.get(f"/branches/{clinic['branch']}").json()
    assert info == {
        "id": clinic["branch"],
        "name": "Riverside Test",
        "address": "1 Test Road",
        "phone": "+91 00000 00009",
        "emergency_contact": "+91 00000 00109",
        "timezone": "Asia/Kolkata",
        "staffed_hours": {},
    }
    assert client.get("/branches/999999").status_code == 404


def test_inactive_branches_are_hidden(client, clinic, db):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE branches SET active = false WHERE id = :b"), {"b": clinic["other_branch"]}
        )
    assert [b["name"] for b in client.get("/branches").json()["branches"]] == ["Riverside Test"]
    assert client.get(f"/branches/{clinic['other_branch']}").status_code == 404


def test_search_doctors_by_branch_specialty_service_and_name(client, clinic):
    def names(**params):
        response = client.get("/doctors", params=params)
        assert response.status_code == 200
        return [d["display_name"] for d in response.json()["doctors"]]

    assert names(branch_id=clinic["branch"]) == ["Dr. Plain", "Dr. Special"]
    assert names(branch_id=clinic["other_branch"]) == ["Dr. Elsewhere"]
    assert names(branch_id=clinic["branch"], specialty="Dermatology") == [
        "Dr. Plain",
        "Dr. Special",
    ]
    assert names(branch_id=clinic["branch"], specialty="General Medicine") == []
    assert names(branch_id=clinic["branch"], service_id=clinic["skin"]) == [
        "Dr. Plain",
        "Dr. Special",
    ]
    assert names(branch_id=clinic["branch"], service_id=clinic["general"]) == []
    assert names(branch_id=clinic["branch"], name="spec") == ["Dr. Special"]
    assert client.get("/doctors").status_code == 422  # a branch is required


def test_get_doctor_returns_the_doctor_and_their_services(client, clinic):
    doctor = client.get(f"/doctors/{clinic['special']}").json()
    assert doctor["display_name"] == "Dr. Special"
    assert doctor["branch_id"] == clinic["branch"]
    assert doctor["specialty"] == "Dermatology"
    assert [s["id"] for s in doctor["services"]] == [clinic["skin"]]
    assert doctor["services"][0]["price"] == "950.00"
    assert client.get("/doctors/999999").status_code == 404


def test_policies_come_back_exactly_as_set(client, db):
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO policies (key, title, body, version) "
                "VALUES ('cancellation', 'Cancellation', 'Cancel any time before the start.', 3)"
            )
        )
    policy = client.get("/policies/cancellation").json()
    assert policy == {
        "key": "cancellation",
        "title": "Cancellation",
        "body": "Cancel any time before the start.",
        "value": None,
        "version": 3,
    }
    window = client.get("/policies/booking_window_days").json()
    assert window["value"] == 60
    assert window["title"] == "Booking window (days ahead)"
    assert client.get("/policies/no_such_policy").status_code == 404


def test_prices_are_not_rounded_or_reformatted(client, clinic, db):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE services SET price = 1234.50 WHERE id = :s"), {"s": clinic["skin"]}
        )
    assert client.get(f"/services/{clinic['skin']}").json()["price"] == "1234.50"


def test_catalog_reads_are_open_to_anonymous_visitors(client, clinic):
    # No session header: the FAQ Agent serves anonymous sessions from these reads.
    assert client.get("/branches").status_code == 200
    assert client.get("/services").status_code == 200
    assert client.get(f"/doctors?branch_id={clinic['branch']}").status_code == 200


@pytest.mark.parametrize("query", ["neurologist", "neurology"])
def test_a_service_search_for_a_neurologist_finds_the_neurology_service(clinic, db, query):
    # A patient says "neurologist", the specialty is named "Neurology".
    with db.begin() as conn:
        neuro = make_specialty(conn, "Neurology")
        headache = make_service(conn, neuro, name="Neurology consultation", price="1000.00")
    with db.connect() as conn:
        found = search_services(conn, query)
    assert [s["id"] for s in found] == [headache]
