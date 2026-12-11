"""Routes that exist only on a developer's machine (issue #125).

``register_dev_routes`` is called from ``create_app`` only when ``dev_routes_enabled`` is true:
ENVIRONMENT=local and the fake SMS provider. In every other setting the routes are not registered,
so a request meets no handler. Nothing here logs a phone number or a message body.
"""

import re
from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel

from app.config import Settings
from app.notifications.sms import FakeSmsProvider


class LastSmsRequest(BaseModel):
    to: str


CODE = re.compile(r"\b\d{4,8}\b")


def dev_routes_enabled(settings: Settings, sms: Any) -> bool:
    return (
        settings.environment == "local"
        and settings.sms_provider == "fake"
        and isinstance(sms, FakeSmsProvider)
    )


def register_dev_routes(app: FastAPI) -> None:
    @app.post("/__dev/last-sms", include_in_schema=False)
    def last_sms(body: LastSmsRequest, request: Request) -> dict[str, Any]:
        """The latest fake SMS to a phone and the code in it: how a local login reads its OTP.

        A POST body, not a query string, so the phone never lands in an access log.
        """
        to = body.to
        sent = request.app.state.sms.last_to(to)
        if sent is None:
            return {"to": to, "body": None, "code": None}
        found = CODE.search(sent.body)
        return {"to": to, "body": sent.body, "code": found.group(0) if found else None}
