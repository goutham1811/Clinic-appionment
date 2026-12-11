"""MSG91 adapter behind ``SmsProvider`` (issue #54). Sends DLT-approved templates through the
MSG91 flow API.

Credentials come from ``Settings`` (environment) only. Nothing here logs or raises a phone number,
message text, variable value or credential: failures carry a status code or a template key, and
the log records the outcome plus MSG91's opaque request id.
"""

import logging

import httpx

from app.config import Settings
from app.notifications.templates import TemplatedText

log = logging.getLogger(__name__)

FLOW_URL = "https://control.msg91.com/api/v5/flow"
TIMEOUT_SECONDS = 10.0


class SmsRefused(Exception):
    """The body did not come from the template catalog, so DLT would reject it. Nothing was sent."""


class SmsDeliveryError(Exception):
    """MSG91 did not accept the message. The text carries no number, message or credential."""


class Msg91SmsProvider:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self._auth_key = settings.msg91_auth_key.get_secret_value()  # type: ignore[union-attr]
        self._sender = settings.msg91_sender_id
        self._template_ids = dict(settings.msg91_template_ids)
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    def send(self, to: str, body: str) -> None:
        if not isinstance(body, TemplatedText):
            raise SmsRefused("sms body has no template key; build it with templates.render")
        key = body.template_key
        payload = {
            "template_id": self._template_ids[key],
            "sender": self._sender,
            "recipients": [{"mobiles": to.lstrip("+"), **body.variables}],
        }
        try:
            response = self._client.post(
                FLOW_URL, json=payload, headers={"authkey": self._auth_key}
            )
        except httpx.HTTPError:
            log.warning("sms send failed: template=%s outcome=network_error", key)
            raise SmsDeliveryError("sms provider unreachable") from None
        result = _json(response)
        if response.status_code >= 400 or result.get("type") != "success":
            log.warning(
                "sms send failed: template=%s outcome=rejected status=%s", key, response.status_code
            )
            raise SmsDeliveryError(
                f"sms provider rejected the message (HTTP {response.status_code})"
            )
        log.info("sms sent: template=%s outcome=sent request_id=%s", key, result.get("message"))


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
