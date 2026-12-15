"""Effective-dated stake observations. All active weights and targets are lamports."""
from fractions import Fraction

from .amounts import require


def integer(value):
    require(type(value) is int and value >= 0, "Expected nonnegative integer base units")
    return value


def split(total, weights):
    """Largest remainder, stable input order for ties. Never round a source posting twice."""
    denominator = sum(weights.values())
    if not denominator:
        require(total == 0, "Positive amount without allocation weights")
        return dict.fromkeys(weights, 0)
    shares = {k: Fraction(total * w, denominator) for k, w in weights.items()}
    result = {k: int(v) for k, v in shares.items()}
    for key in sorted(weights, key=lambda k: result[k] - shares[k])[:total - sum(result.values())]:
        result[key] += 1
    return result


def unique(rows, key):
    values = {}
    for row in rows:
        identity = row[key]
        require(identity not in values, "Duplicate " + key)
        values[identity] = row
    return values


def lifetimes(rows, key):
    result = {}
    for row in sorted(rows, key=lambda r: integer(r["start_slot"])):
        start, end = row["start_slot"], row["end_slot"]
        require(end is None or start < integer(end), "Invalid slot interval")
        history = result.setdefault(row[key], [])
        require(not history or history[-1]["end_slot"] is not None and history[-1]["end_slot"] <= start,
                "Overlapping " + key + " lifetimes")
        history.append(row)
    return result


def at(index, key, slot):
    return next((r for r in index.get(key, ()) if r["start_slot"] <= slot
                 and (r["end_slot"] is None or slot < r["end_slot"])), None)


def leaders(rows, vote, removed, places):
    """Verified fixed-award cohort. A tie across the counterfactual cutoff stays open."""
    indexed = unique(rows, "vote")
    require(vote in indexed and 0 < integer(places) <= len(rows), "Incomplete leaders cohort")
    for row in rows:
        integer(row["directed"])
        integer(row["award"])
    target = indexed[vote]
    require(0 <= removed <= target["directed"], "Wallet direction exceeds ranked total")
    ordered = sorted(rows, key=lambda r: -r["directed"])
    cutoff = ordered[places-1]["directed"]
    awards = {r["award"] for r in rows if r["award"]}
    require(len(awards) == 1 and sum(bool(r["award"]) for r in rows) == places and
            all(r["directed"] >= cutoff if r["award"] else r["directed"] <= cutoff for r in rows),
            "Historical awards differ from fixed-award ranking rule")
    competitors = [r["directed"] for r in rows if r["vote"] != vote]
    remaining = target["directed"] - removed
    first = 1 + sum(n > remaining for n in competitors)
    last = first + competitors.count(remaining)
    loss = None if first <= places < last else target["award"] if first > places else 0
    if not removed or not target["award"]:
        loss = 0
    return dict(rank=1 + sum(n > target["directed"] for n in competitors), cutoff=cutoff,
                remaining_directed=remaining, rank_without=first, rank_without_last=last,
                bonus_target=target["award"], dependent_target=loss)


