"""Catalog read endpoints: branches, services, doctors, service details and policies.

Open to anonymous visitors: the FAQ Agent serves anonymous sessions from these reads.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Connection

from app import catalog
from app.api.deps import db_conn, not_found

router = APIRouter(tags=["catalog"])
Conn = Annotated[Connection, Depends(db_conn)]


@router.get("/branches")
def list_branches(conn: Conn) -> dict[str, Any]:
    return {"branches": catalog.list_branches(conn)}


@router.get("/branches/{branch_id}")
def get_branch_info(branch_id: int, conn: Conn) -> dict[str, Any]:
    try:
        return catalog.get_branch_info(conn, branch_id)
    except catalog.NotFoundError as error:
        raise not_found(error) from None


@router.get("/services")
def search_services(
    conn: Conn,
    query: Annotated[str | None, Query(max_length=100)] = None,
    specialty: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    return {"services": catalog.search_services(conn, query, specialty)}


@router.get("/services/{service_id}")
def get_service_details(
    service_id: int, conn: Conn, doctor_id: Annotated[int | None, Query()] = None
) -> dict[str, Any]:
    try:
        return catalog.get_service_details(conn, service_id, doctor_id)
    except catalog.NotFoundError as error:
        raise not_found(error) from None


@router.get("/doctors")
def search_doctors(
    conn: Conn,
    branch_id: Annotated[int, Query()],
    specialty: Annotated[str | None, Query(max_length=100)] = None,
    service_id: Annotated[int | None, Query()] = None,
    name: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    return {"doctors": catalog.search_doctors(conn, branch_id, specialty, service_id, name)}


@router.get("/doctors/{doctor_id}")
def get_doctor(doctor_id: int, conn: Conn) -> dict[str, Any]:
    try:
        return catalog.get_doctor(conn, doctor_id)
    except catalog.NotFoundError as error:
        raise not_found(error) from None


@router.get("/policies/{key}")
def get_policy(key: str, conn: Conn) -> dict[str, Any]:
    try:
        return catalog.get_policy(conn, key)
    except catalog.NotFoundError as error:
        raise not_found(error) from None
