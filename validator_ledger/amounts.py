"""Exact amounts: integer base units per currency, Decimal values and fixed-precision SOL text."""
import json
import re
from datetime import date
from decimal import Decimal
from fractions import Fraction

SCALE = {"SOL": 9, "USD": 2, "EUR": 2, "GBP": 2, "CHF": 2, "CAD": 2, "AUD": 2, "JPY": 0}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def day(value):
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value, "Use YYYY-MM-DD dates")
    return parsed


def units(value, currency):
    require(currency in SCALE and re.fullmatch(r"-?\d{1,20}(?:\.\d{1,9})?", value), "Invalid currency or decimal amount")
    factor = 10 ** SCALE[currency]
    scaled = Fraction(value) * factor
    require(scaled.denominator == 1, "Fractional base units")
    return int(scaled)


def amount(n, asset):
    return Decimal(n).scaleb(-SCALE[asset])


def sol(units):
    sign = "-" if units < 0 else ""
    whole, fraction = divmod(abs(units), 10**9)
    return f"{sign}{whole}.{fraction:09d}"


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
