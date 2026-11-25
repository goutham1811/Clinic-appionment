from __future__ import annotations

import re


def normalize_phone(raw: str) -> str:
    """Return an Indian mobile number as +91XXXXXXXXXX, or raise ValueError."""
    digits = re.sub(r"[\s\-()]", "", raw or "")
    if digits.startswith("+91"):
        digits = digits[3:]
    elif digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        raise ValueError("invalid phone number")
    return "+91" + digits
