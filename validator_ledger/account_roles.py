"""Dated operator declarations matched to observed validator accounts in UTC."""
from datetime import date

from .allocation import utc
from .claims import public_key
from .evidence import check_text

ROLES = ("Validator identity", "Reward recipient", "Reward collector", "Operating payer")


def validate(row, prior):
    role = row["role"]
    if role not in ROLES:
        raise ValueError("Select an account role.")
    key = public_key(row["account"].strip())
    start = date.fromisoformat(row["start_date"]).isoformat()
    end = date.fromisoformat(row["end_date"]).isoformat() if row.get("end_date") else ""
    if end and end <= start:
        raise ValueError("Enter an effective end date after the start.")
    source = row["source"].strip()
    if not source or len(source) > 250 or any(ord(char) < 32 for char in source):
        raise ValueError("Supply a single-line evidence reference for the mapping.")
    check_text(source.encode())
    for old in prior:
        if old["role"] == role and (role == "Validator identity" or old["account"] == key):
            if (not end or old["start_date"] < end) and (not old["end_date"] or start < old["end_date"]):
                raise ValueError("The effective dates overlap an existing mapping. Correct that interval first.")
    return dict(role=role, account=key, start_date=start, end_date=end, source=source)


def normalized(rows):
    if not isinstance(rows, (list, tuple)):
        raise ValueError("Expected a list of dated account mappings")
    result = []
    for row in rows:
        try:
            result.append(validate(row, result))
        except (KeyError, TypeError, AttributeError):
            raise ValueError("Incomplete dated account mapping") from None
    return sorted(result, key=lambda row: (row["role"], row["start_date"], row["account"]))


def effective(mapping, instant):
    day = utc(instant).date().isoformat()
    return mapping["start_date"] <= day and (not mapping["end_date"] or day < mapping["end_date"])
