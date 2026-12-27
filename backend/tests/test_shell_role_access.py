"""The unified app shell (issue #217, decision 59) hides menu entries by role. Hiding is
presentation only: these tests prove the API itself refuses every screen of another role's menu.

The routes come from the OpenAPI schema, so a new staff or admin route is covered on the day it is
added.
"""

import re

import pytest

from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.staff_helpers import bearer, login, make_staff

METHODS = {"get", "post", "put", "patch", "delete"}
# Under /staff but not front-desk screens: sign-in, and account routes with their own role tests.
NOT_FRONT_DESK = ("/staff/auth/", "/staff/users/", "/staff/alerts")
FORBIDDEN = {"detail": {"code": "forbidden", "message": "Your role cannot do this."}}


def routes(client, prefix: str) -> list[tuple[str, str]]:
    """Every (method, path) under a prefix, with 1 in place of each path parameter."""
    found = [
        (method.upper(), re.sub(r"\{\w+\}", "1", path))
        for path, operations in client.app.openapi()["paths"].items()
        if path.startswith(prefix) and not path.startswith(NOT_FRONT_DESK)
        for method in operations
        if method in METHODS
    ]
    assert found, f"no routes under {prefix}"
    return found


def call(client, method: str, path: str, headers: dict):
    body = {} if method in {"POST", "PUT", "PATCH"} else None
    return client.request(method, path, json=body, headers=headers)


# STF-05: a front-desk account gets nothing from any admin screen.
# STF-08: an admin gets no patient-level data from any front-desk screen.
@pytest.mark.parametrize(("role", "prefix"), [("staff", "/admin/"), ("admin", "/staff/")])
def test_every_route_behind_another_roles_menu_is_refused(
    client, db, settings, clock, role, prefix
):
    headers = bearer(login(client, clock, make_staff(db, settings, role=role)))
    for method, path in routes(client, prefix):
        response = call(client, method, path, headers)
        assert (response.status_code, response.json()) == (403, FORBIDDEN), f"{method} {path}"


@pytest.mark.parametrize("prefix", ["/admin/", "/staff/"])
def test_patients_and_visitors_are_refused_every_portal_route(client, sms, prefix):
    patient = patient_bearer(patient_login(client, sms, phone(217)))
    for headers in (patient, {}):
        for method, path in routes(client, prefix):
            response = call(client, method, path, headers)
            assert response.status_code == 401, f"{method} {path}: {response.text}"


@pytest.mark.parametrize("role", ["staff", "admin"])
def test_a_portal_session_is_not_a_patient_session(client, db, settings, clock, role):
    headers = bearer(login(client, clock, make_staff(db, settings, role=role)))
    for method, path in routes(client, "/account/"):
        response = call(client, method, path, headers)
        assert response.status_code == 401, f"{method} {path}: {response.text}"
