"""Allocate original signed units before selecting calendar months."""
from datetime import datetime, timedelta, timezone
import re


def month_start(month, zone=timezone.utc):
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Expected a calendar month YYYY-MM")
    return datetime.fromisoformat(month + "-01").replace(tzinfo=zone)


def next_month(start):
    return start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1, day=1)


def last_completed_utc_month():
    first_of_month = datetime.now(timezone.utc).date().replace(day=1)
    return (first_of_month - timedelta(days=1)).isoformat()[:7]


def months(first, last):
    at, end = month_start(first), month_start(last)
    if at > end:
        raise ValueError("Start month follows end month")
    result = []
    while at <= end:
        result.append(at.strftime("%Y-%m"))
        at = next_month(at)
    return result


def utc(iso):
    instant = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if instant.utcoffset() is None:
        raise ValueError("Expected an offset-aware time")
    return instant.astimezone(timezone.utc)


def apportion(units, start, end, zone, daily=False):
    """Split an interval by elapsed UTC microseconds and restore its sign."""
    if type(units) is not int or start >= end:
        raise ValueError("Expected integer units and a nonempty interval")
    tick = timedelta(microseconds=1)
    at = start.astimezone(timezone.utc)
    end = end.astimezone(timezone.utc)
    duration = (end - at) // tick
    amounts, remainders = {}, []
    while at < end:
        local = at.astimezone(zone)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        boundary = midnight + timedelta(days=1) if daily else next_month(midnight)
        stop = min(boundary.astimezone(timezone.utc), end)
        key = local.strftime("%Y-%m-%d" if daily else "%Y-%m")
        amounts[key], remainder = divmod(abs(units) * ((stop - at) // tick), duration)
        remainders.append((-remainder, key))
        at = stop
    for _, key in sorted(remainders)[:abs(units) - sum(amounts.values())]:
        amounts[key] += 1
    return {key: -n if units < 0 else n for key, n in amounts.items()}


def allocate(units, start, end, zone=timezone.utc):
    return apportion(units, utc(start), utc(end), zone)
