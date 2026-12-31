"""Catalog reads: branches, services, doctors, prices and policies (plan section 7).

These are the read methods every agent shares (``list_branches``, ``search_services``,
``get_service_details``, ``search_doctors``, ``get_doctor``, ``get_policy``,
``get_branch_info``). Prices and policy text come back exactly as stored; nothing here
paraphrases them. The price shown for a doctor is resolved in one place, ``resolve_price``.
"""

import re
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

MAX_RESULTS = 25  # result counts are clamped (plan 8.5 gate 9)
CURRENCY = "INR"  # no tax logic (D17)


class NotFoundError(LookupError):
    """The record does not exist, is inactive, or is not offered in the requested way."""


def money(value: Decimal) -> str:
    """Prices travel as strings so no client rounds them: ``"700.00"``."""
    return f"{value:.2f}"


def _specialty_spelling(value: str) -> str:
    """A patient says "neurologist" for the "Neurology" specialty: the catalog spells the
    specialty with "-ology", so a "-ologist" word is searched as its "-ology" name."""
    return re.sub(r"ologists?\b", "ology", value, flags=re.IGNORECASE)


def _like(value: str) -> str:
    """A ``LIKE`` pattern for 'contains value', with the user's wildcards made literal."""
    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


# ---- branches ----


def list_branches(conn: Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        text("SELECT id, name, address, phone, timezone FROM branches WHERE active ORDER BY name")
    ).mappings()
    return [dict(row) for row in rows]


def get_branch_info(conn: Connection, branch_id: int) -> dict[str, Any]:
    row = (
        conn.execute(
            text(
                "SELECT id, name, address, phone, emergency_contact, timezone, staffed_hours "
                "FROM branches WHERE id = :id AND active"
            ),
            {"id": branch_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"branch {branch_id}")
    return dict(row)


# ---- prices ----


def resolve_price(conn: Connection, service_id: int, doctor_id: int | None = None) -> Decimal:
    """The price of a service: the doctor's override when set, else the service price.

    With no doctor this is the service price itself (shown as a "from" price, no override
    applied). Every price the backend shows goes through this function (D17).
    """
    if doctor_id is None:
        sql = "SELECT s.price FROM services s WHERE s.id = :s AND s.active"
    else:
        sql = (
            "SELECT COALESCE(ds.price_override, s.price) FROM services s "
            "JOIN doctor_services ds ON ds.service_id = s.id AND ds.doctor_id = :d "
            "JOIN doctors d ON d.id = ds.doctor_id AND d.active "
            "JOIN branches b ON b.id = d.branch_id AND b.active "
            "WHERE s.id = :s AND s.active"
        )
    price = conn.execute(text(sql), {"s": service_id, "d": doctor_id}).scalar_one_or_none()
    if price is None:
        raise NotFoundError(f"service {service_id}")
    return price


# ---- services ----


def search_services(
    conn: Connection, query: str | None = None, specialty: str | None = None
) -> list[dict[str, Any]]:
    sql = (
        "SELECT s.id, s.name, sp.name AS specialty, s.appointment_type, s.duration_min, "
        "s.price FROM services s JOIN specialties sp ON sp.id = s.specialty_id WHERE s.active"
    )
    params: dict[str, Any] = {"limit": MAX_RESULTS}
    if query:
        sql += " AND (s.name ILIKE :q ESCAPE '!' OR sp.name ILIKE :q ESCAPE '!')"
        params["q"] = _like(_specialty_spelling(query.strip()))
    if specialty:
        sql += " AND lower(sp.name) = lower(:specialty)"
        params["specialty"] = specialty.strip()
    sql += " ORDER BY s.name, s.id LIMIT :limit"
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "specialty": row["specialty"],
            "appointment_type": row["appointment_type"],
            "duration_min": row["duration_min"],
            "price": money(row["price"]),
            "price_kind": "from",
            "currency": CURRENCY,
        }
        for row in conn.execute(text(sql), params).mappings()
    ]


def get_service_details(
    conn: Connection, service_id: int, doctor_id: int | None = None
) -> dict[str, Any]:
    """Duration, preparation and price. With a doctor the price is theirs (``price_kind``
    ``"doctor"``); without one it is the "from" price and no override is applied."""
    row = (
        conn.execute(
            text(
                "SELECT s.id, s.name, sp.name AS specialty, s.appointment_type, s.duration_min, "
                "s.prep_instructions FROM services s JOIN specialties sp ON sp.id = s.specialty_id "
                "WHERE s.id = :id AND s.active"
            ),
            {"id": service_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"service {service_id}")
    price = resolve_price(conn, service_id, doctor_id)  # 404s a doctor who does not offer it
    return {
        **row,
        "price": money(price),
        "price_kind": "from" if doctor_id is None else "doctor",
        "currency": CURRENCY,
        "doctor_id": doctor_id,
    }


# ---- doctors ----


def search_doctors(
    conn: Connection,
    branch_id: int,
    specialty: str | None = None,
    service_id: int | None = None,
    name: str | None = None,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT d.id, d.display_name, d.branch_id, sp.name AS specialty, d.bio "
        "FROM doctors d JOIN specialties sp ON sp.id = d.specialty_id "
        "JOIN branches b ON b.id = d.branch_id AND b.active "
        "WHERE d.active AND d.branch_id = :branch"
    )
    params: dict[str, Any] = {"branch": branch_id, "limit": MAX_RESULTS}
    if specialty:
        sql += " AND lower(sp.name) = lower(:specialty)"
        params["specialty"] = specialty.strip()
    if service_id is not None:
        sql += (
            " AND EXISTS (SELECT 1 FROM doctor_services ds JOIN services s ON s.id = ds.service_id"
            " WHERE ds.doctor_id = d.id AND ds.service_id = :service AND s.active)"
        )
        params["service"] = service_id
    if name:
        sql += " AND d.display_name ILIKE :name ESCAPE '!'"
        params["name"] = _like(name.strip())
    sql += " ORDER BY d.display_name, d.id LIMIT :limit"
    return [dict(row) for row in conn.execute(text(sql), params).mappings()]


def get_doctor(conn: Connection, doctor_id: int) -> dict[str, Any]:
    row = (
        conn.execute(
            text(
                "SELECT d.id, d.display_name, d.branch_id, sp.name AS specialty, d.bio "
                "FROM doctors d JOIN specialties sp ON sp.id = d.specialty_id "
                "JOIN branches b ON b.id = d.branch_id AND b.active "
                "WHERE d.id = :id AND d.active"
            ),
            {"id": doctor_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"doctor {doctor_id}")
    services = conn.execute(
        text(
            "SELECT s.id, s.name, s.duration_min FROM doctor_services ds "
            "JOIN services s ON s.id = ds.service_id AND s.active "
            "WHERE ds.doctor_id = :d ORDER BY s.name, s.id"
        ),
        {"d": doctor_id},
    ).mappings()
    return {
        **row,
        "services": [
            {
                "id": s["id"],
                "name": s["name"],
                "duration_min": s["duration_min"],
                "price": money(resolve_price(conn, s["id"], doctor_id)),
                "currency": CURRENCY,
            }
            for s in services
        ],
    }


# ---- policies ----


def get_policy(conn: Connection, key: str) -> dict[str, Any]:
    row = (
        conn.execute(
            text("SELECT key, title, body, value, version FROM policies WHERE key = :k"),
            {"k": key},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"policy {key}")
    return dict(row)


def policy_value(conn: Connection, key: str) -> Any:
    """The typed value of a policy (for example ``60`` for ``booking_window_days``)."""
    value = get_policy(conn, key)["value"]
    if value is None:
        raise NotFoundError(f"policy {key} has no value")
    return value
