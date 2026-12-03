"""SMS consent (plan section 12, PRV-11). Giving and withdrawing are each one call, and both are
audited. The flag lives in ``patient_accounts.consent_flags``; no SMS goes out without it."""

from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, text

from app.audit import write_audit


def consents_to_sms(notification_channel: str, consent_flags: dict[str, Any]) -> bool:
    return notification_channel == "sms" and consent_flags.get("sms") is True


def sms_consent(conn: Connection, account_id: int) -> bool:
    row = conn.execute(
        text("SELECT notification_channel, consent_flags FROM patient_accounts WHERE id = :a"),
        {"a": account_id},
    ).one()
    return consents_to_sms(row.notification_channel, row.consent_flags)


def set_sms_consent(engine: Engine, account_id: int, given: bool, now: datetime) -> bool:
    """Record the patient's choice. Locks the account row, like every account-level write."""
    with engine.begin() as conn:
        before = conn.execute(
            text("SELECT consent_flags FROM patient_accounts WHERE id = :a FOR UPDATE"),
            {"a": account_id},
        ).scalar_one()
        if before.get("sms") is given:
            return given
        conn.execute(
            text(
                "UPDATE patient_accounts SET consent_flags = "
                "jsonb_set(consent_flags, '{sms}', CAST(:v AS jsonb)) WHERE id = :a"
            ),
            {"v": "true" if given else "false", "a": account_id},
        )
        write_audit(
            conn,
            actor=f"account:{account_id}",
            action="consent.sms_given" if given else "consent.sms_withdrawn",
            entity="patient_account",
            entity_id=account_id,
            at=now,
            before={"sms": before.get("sms") is True},
            after={"sms": given},
        )
    return given
