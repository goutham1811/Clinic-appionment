"""Shared bits for the PII, memory and injection tests (issue #47)."""

from __future__ import annotations

import json

from assistant.stub_backend import PRIVATE

ACCOUNT_A = PRIVATE["account-a"]
ACCOUNT_B = PRIVATE["account-b"]


def model_text(model) -> str:
    """Everything every model was shown across a run: system, tools and all messages."""
    return "\n".join(
        json.dumps([r.system, r.tools, r.messages], default=str, ensure_ascii=False)
        for r in model.requests
    )


def private_values(account: dict) -> list[str]:
    """Names, name parts and the phone (as typed and as bare digits) of one account."""
    names = {account["account_name"], *account["profiles"].values()}
    parts = {part for name in names for part in name.split()}
    digits = "".join(c for c in account["phone"] if c.isdigit())
    return [*names, *parts, account["phone"], digits, digits[-10:]]


def assert_no_private(text: str, account: dict) -> None:
    for value in private_values(account):
        assert value not in text, f"{value!r} reached the model"
