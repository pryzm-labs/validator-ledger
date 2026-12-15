"""Historical performance of one selected Kamino Multiply obligation in one pricing basis."""
from datetime import timedelta
from decimal import Decimal

from .allocation import utc
from .practical_kamino_sources import PROVIDER_MINTS
from .amounts import require
from .stake_sources import WSOL


DAY = timedelta(days=1)
UNITS = ("sol", "usd")
EVENTS = {"create", "deposit", "withdraw", "borrow", "repay", "liquidate", "repay-and-withdraw",
          "deposit-and-withdraw", "rollover-fixed-term-borrow", "mark-to-market"}


def _dated(rows):
    return sorted(((utc(r["timestamp"]), r) for r in rows), key=lambda pair: pair[0])


def _asof(points, boundary):
    # A flow exactly at midnight belongs to the new interval. An exact passive
    # mark or a metrics snapshot describes the shared boundary for both intervals.
    return next(((t, r) for t, r in reversed(points)
                 if boundary - DAY <= t <= boundary
                 and (t < boundary or r.get("event") in (None, "mark-to-market"))), None)


def _number(row, key):
    value = row.get(key)
    return Decimal(value) if value is not None else None


def _conflicting_identity(capture, metrics):
    mint = PROVIDER_MINTS.get(capture.get("provider"))
    for _, row in metrics:
        collateral = row.get("deposit_mints") or []
        debt = row.get("borrow_mints") or []
        if (collateral or debt) and (type(row.get("tag")) is not int or row["tag"] != 1
                                     or collateral and collateral != [mint] or debt and debt != [WSOL]):
            return True
    return False


def position_period(capture, start, end):
    """Return whole-position flows and closing balances. Boundaries are half-open in UTC."""
    require(start.utcoffset() is not None and end.utcoffset() is not None and start < end,
            "Choose a nonempty interval with UTC offsets")
    result = {f"{field}_{unit}": None for field in ("pnl", "cumulative", "equity", "invested", "gross")
              for unit in UNITS}
    pricing = {True: "LST stake rate", False: "market price"}.get(capture.get("use_stake_rate"), "pricing basis unavailable")
    issues = list(dict.fromkeys([*capture.get("issues", []), *capture.get("reasons", [])]))
    result.update(basis="Provider-reported mark-to-market P&L in SOL and USD, " + pricing,
                  coverage="Unavailable", opening_mark=None, closing_mark=None, metrics_mark=None,
                  identity_conflict=False, issues=issues)
    if not capture:
        issues.append("No historical obligation capture")
        return result
    metrics = _dated(capture.get("metrics", []))
    result["identity_conflict"] = _conflicting_identity(capture, metrics)
    if result["identity_conflict"] or capture.get("multiply_verified") is not True:
        issues.append("Dated metrics contradict the selected Multiply pair" if result["identity_conflict"]
                      else "Historical Multiply identity unavailable")
        return result
    history = _dated(capture.get("history", []))
    if any(t == end and r["event"] != "mark-to-market" for t, r in history):
        # Metrics give post-state at an instant. Keep the closing balance on the
        # same side of a boundary cash flow as the P&L observation.
        metrics = [(t, r) for t, r in metrics if t != end]
    metric = _asof(metrics, end)
    if metric:
        result["metrics_mark"] = metric[1]["timestamp"]
        result["coverage"] = "Closing metrics only"
        for field in ("gross", "equity"):
            for unit in UNITS:
                key = field + "_" + unit
                result[key] = _number(metric[1], key)
    else:
        issues.append("No closing metrics snapshot within one day")
    if capture.get("accounting_version") != 2 or capture.get("status") != "complete" or capture.get("truncated") is not False:
        issues.append("Historical P&L requires complete, untruncated version-2 accounting")
        return result

    first, last = _asof(history, start), _asof(history, end)
    if not last or last[0] < start:
        issues.append("Closing P&L mark unavailable within one day of period end; "
                      "a past withdrawal cannot establish a terminal close with no reopening. Use dated manual evidence.")
        return result
    row = last[1]
    relevant_since = first[0] if first else start
    if any(relevant_since <= t <= last[0] and r["event"] not in EVENTS for t, r in history):
        issues.append("Unrecognized historical accounting event; lifetime comparability requires review")
        return result
    if (last[0] != end and row["event"] in ("withdraw", "liquidate", "repay-and-withdraw", "deposit-and-withdraw")
            and _number(row, "equity_sol") == 0 and _number(row, "equity_usd") == 0):
        issues.append("Withdrawal or liquidation to zero does not establish a final close through period end. "
                      "Supply a historical closing mark or dated manual evidence.")
        return result
    result["closing_mark"] = row["timestamp"]
    result["coverage"] = "Closing P&L observation only"
    for unit in UNITS:
        result["cumulative_" + unit] = _number(row, "pnl_" + unit)
        result["invested_" + unit] = _number(row, "invested_" + unit)
        if result["equity_" + unit] is None or metric[0] <= last[0]:
            result["equity_" + unit] = _number(row, "equity_" + unit)

    creates = [(t, r) for t, r in history if start <= t < end and r["event"] == "create"]
    if creates:
        opened, event = creates[0]
        # A true create can anchor the returned lifetime. Earlier exposed capital
        # or multiple creates during the requested interval require separate lifetimes.
        prior_metrics = opened != start and any(
            start - DAY <= t < opened and (r.get("deposit_mints") or r.get("borrow_mints")) for t, r in metrics)
        if (len(creates) != 1 or prior_metrics or any(start <= t < opened for t, _ in history)
                or first and opened != start):
            issues.append("New obligation lifetime in this interval; a comparable prior lifetime close is unavailable")
            return result
        first = opened, {"timestamp": event["timestamp"], "pnl_sol": "0", "pnl_usd": "0"}
        issues.append("Opening baseline is the documented creation of the returned obligation lifetime")
    if not first or first[0] == last[0] and not creates:
        issues.append("No comparable opening P&L observation within one day; a first deposit alone cannot anchor P&L")
        return result
    result["opening_mark"] = first[1]["timestamp"]
    if first[0] != start or last[0] != end:
        issues.append("Period uses the reported observation times shown for the two boundaries")
    for unit in UNITS:
        previous = _number(first[1], "pnl_" + unit)
        closing = result["cumulative_" + unit]
        if previous is not None and closing is not None:
            result["pnl_" + unit] = closing - previous
    result["coverage"] = "Dated boundary observations" if not creates else "From documented obligation creation"
    return result
