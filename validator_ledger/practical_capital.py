"""Optional economics of the selected Multiply obligations, alongside the earned validator statement."""
import json
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from . import practical_statement as model
from .allocation import month_start, next_month, utc
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .practical_multi_stake import DEFAULT_SELECTION
from .practical_stake_sources import folder, freeze
from .amounts import amount, day, require, units

SOL = Decimal(10**9)
PNL = ("pnl_sol", "pnl_usd")
BALANCES = ("invested_sol", "invested_usd", "equity_sol", "equity_usd", "gross_sol", "gross_usd")
STAKE = {"direct_active_sol": "selected_direct_lamports", "pool_matching_sol": "selected_pool_match_lamports",
         "sfdp_matching_sol": "selected_sfdp_lamports"}
FLOWS = (*PNL, "allocated_pnl_sol", "allocated_pnl_usd", "attributable_revenue_sol", "attributable_revenue_usd",
         "avoidable_expenses_usd", "capital_contribution_usd", "combined_return_usd", "without_capital_return_usd",
         "operating_surplus_sol", "economic_profit_sol", "combined_return_sol")
EXPORT_FIELDS = (*(f"position_{k}" for k in BALANCES), *STAKE, *FLOWS, "capital_valuation", "capital_coverage")


def _manual(root, vote, key, record=None):
    raw = folder(root, vote, "raw")
    pointer = child(folder(root, vote, "capital-inputs"), key + ".json")
    if record is not None:
        record = dict(record, key=key, vote=vote, saved_at=datetime.now(timezone.utc).isoformat())
        pin = freeze(raw, json.dumps(record, sort_keys=True).encode(), {})["sha256"]
        save_json(pointer, {"sha256": pin})
    if not pointer.exists():
        return {}
    pin = json.loads(pointer.read_bytes())["sha256"]
    result = json.loads(checked_blob(raw, None, pin))
    require((result["key"], result["vote"]) == (key, vote), "Capital input reference mismatch")
    return dict(result, evidence_digest=pin)


def _override_key(obligation, start, end, rate):
    return f"{obligation}-{start}-{end}-{'stake' if rate else 'oracle'}"


def save_override(root, vote, position, row, rate):
    start, end = day(row["start_date"]), day(row["end_date"])
    month = month_start(start.strftime("%Y-%m"))
    require(any((lo.date(), hi.date()) == (start, end) for lo, hi, _ in intervals(position, month, next_month(month))),
            "Choose a selected allocation interval within one reporting month")
    source = row.get("evidence", "").strip()
    require(bool(source), "Describe the dated P&L evidence or correction")
    record = dict(obligation=position["obligation"], market=position["market"], wallet=position["wallet"],
                  start_date=str(start), end_date=str(end), use_stake_rate=rate, evidence=source)
    for k in PNL:
        if row.get(k, "").strip():
            currency = k[-3:].upper()
            record[k] = str(amount(units(row[k].strip(), currency), currency))
    return _manual(root, vote, _override_key(position["obligation"], start, end, rate), record)


def save_cost(root, vote, row, actual_expenses, selection):
    month = month_start(row["month"]).strftime("%Y-%m")
    usd = row.get("avoidable_expenses_usd", "").strip()
    if usd:
        usd = amount(units(usd, "USD"), "USD")
        require(0 <= usd <= actual_expenses, "Avoidable expenses must fit within recorded monthly invoices")
    require(bool(row.get("evidence", "").strip()), "Describe the expense basis or correction")
    return _manual(root, vote, "expenses-" + month, dict(month=month, selection=selection, evidence=row["evidence"].strip(),
                   avoidable_expenses_usd=str(usd) if usd != "" else None))


def intervals(position, start, end):
    for allocation in position["allocations"]:
        lo = max(start, utc(allocation["start_date"] + "T00:00:00Z"))
        last = allocation.get("end_date")
        hi = min(end, utc(last + "T00:00:00Z")) if last else end
        if lo < hi:
            yield lo, hi, allocation


def _stake_means(history, reports, lo, hi):
    seconds = (hi - lo).total_seconds()
    sums = dict.fromkeys(STAKE, Decimal(0))
    cursor = lo
    for e in sorted(history["epochs"], key=lambda e: e["start"]):
        start, end = max(lo, utc(e["start"])), min(hi, utc(e["end"]))
        if start >= end:
            continue
        if start != cursor:
            return dict.fromkeys(STAKE)
        duration = Decimal(str((end - start).total_seconds()))
        cursor = end
        for key, field in STAKE.items():
            value = reports[e["epoch"]][field]
            sums[key] = sums[key] + value * duration if value is not None and sums[key] is not None else None
    return {k: v / Decimal(str(seconds)) / SOL if cursor == hi and v is not None else None for k, v in sums.items()}


def _position_slices(root, vote, selected, captures, lo, hi, rate):
    from .practical_position_pnl import position_period
    details = []
    for position in selected:
        obligation = position["obligation"]
        capture = captures[obligation]
        for start, end, allocation in intervals(position, lo, hi):
            data = position_period(capture, start, end)
            override = _manual(root, vote, _override_key(obligation, start.date(), end.date(), rate))
            detail = dict(data, wallet=position["wallet"], provider=position["provider"], obligation=obligation,
                          market=position["market"], start=str(start.date()), end=str(end.date()), allocation=allocation,
                          capture_evidence=capture.get("evidence"), manual=override)
            owned = allocation.get("ownership_covered", True)
            if not owned:
                effective_lo = allocation.get("effective_start_date")
                effective_hi = allocation.get("effective_end_date")
                owned = bool(allocation.get("ownership_overlap") and effective_lo and effective_lo <= str(start.date())
                             and (not effective_hi or str(end.date()) <= effective_hi))
            allowed = owned and not data.get("identity_conflict")
            if not owned:
                detail["issues"] = [*detail.get("issues", []), "Current ownership declaration does not cover this interval"]
            if not allowed:
                detail.update(dict.fromkeys((*BALANCES, *PNL, "cumulative_usd", "cumulative_sol")))
            detail["manual_applied"] = [k for k in PNL if allowed and override.get(k) is not None]
            fraction = Decimal(allocation["allocation_pct"]) / 100
            for k in PNL:
                if k in detail["manual_applied"]:
                    detail[k] = Decimal(override[k])
                n = detail.get(k)
                if fraction == 0:
                    detail["allocated_" + k] = Decimal(0)
                else:
                    detail["allocated_" + k] = n * fraction if n is not None else None
            details.append(detail)
    return details


def _month_fixings(history):
    """Use the last daily fixing in each UTC month, or the last dated epoch fixing."""
    market = history.get("market_prices")
    if market is not None:
        return {month: dict(date=datetime.fromtimestamp(mark["observed_at"], timezone.utc).date().isoformat(),
                            usd_per_sol=Decimal(mark["price"]), source="Birdeye SOL/USD " + mark["method"].lower())
                for month, quotes in market["checkpoints"].items()
                if (mark := quotes.get("SOL")) and mark["status"] in ("observed", "carried")}
    daily, epoch = {}, {}
    for row in history["epochs"]:
        for date, price in row.get("daily_prices", {}).items():
            daily[date] = (date, Decimal(price))
        fixing = row.get("epoch_price")
        if fixing:
            stamp = utc(fixing["time"]).astimezone(timezone.utc).isoformat()
            epoch[stamp] = (stamp[:10], Decimal(fixing["price"]))
    result = {}
    for marks in (epoch, daily):
        for when in sorted(marks):
            date, price = marks[when]
            if price > 0:
                result[date[:7]] = dict(date=date, usd_per_sol=price,
                                        source="Daily SOL/USD" if marks is daily else "SVT epoch close")
    return result


def _validator_returns_sol(actual, fixing, kamino, bond_lamports=0):
    """SOL figures at the month's rate. A deposit taken from a Phase bond counts the bond's own lamports instead, so a
    bond refunded at another price costs only what the wallet really lost."""
    rate = (fixing or {}).get("usd_per_sol")
    net = Decimal(actual["net"]) / SOL if actual["net"] is not None else None
    expenses = actual["known_expenses_usd"] if not actual["missing_expenses"] else None
    labor = actual["labor_value_usd"]
    def sol_cost(cost):
        if cost == 0:
            return Decimal(0)
        return cost / rate if cost is not None and rate is not None else None
    if actual.get("deposit_source") == "bond":
        others = [k for k in actual["missing_expenses"] if k != "deposits_usd"]
        rest = None if others else actual["known_expenses_usd"] - (actual["deposits_usd"] or 0)
        bond = None if bond_lamports is None else Decimal(bond_lamports) / SOL
        cost = model.complete_sum((sol_cost(rest), bond))
    else:
        cost = sol_cost(expenses)
    operating = model.subtract(net, cost)
    economic = model.subtract(operating, sol_cost(labor))
    return dict(operating_surplus_sol=operating, economic_profit_sol=economic,
                combined_return_sol=model.complete_sum((economic, kamino)), cost_fixing=fixing)


def _current_summary(capture):
    keys = ("summary", "current_totals", "evidence", "coverage", "issues", "accounting_version",
            "status", "truncated", "multiply_verified", "sources")
    summary = capture.get("summary", {})
    trusted = (summary.get("status") == "complete" and summary.get("accounting_version") == 2
               and not summary.get("truncated") and capture.get("multiply_verified"))
    return dict({key: capture.get(key) for key in keys},
                latest_pnl_sol=model.decimal_or_none(summary.get("pnl_sol")) if trusted else None,
                latest_pnl_at=capture.get("sources", {}).get("summary", {}).get("utc") if trusted else None)


def _bond_lamports(root, profile):
    """Confirmed Phase bonds' lamports per month; none when a saved bond file can't be read (the statement names it)."""
    from .practical_phase_bonds import DamagedSave, bond_lamports_by_month
    try:
        return bond_lamports_by_month(root, profile)
    except DamagedSave:
        return {}


def performance(root, profile, history, *, reports=None, baseline=None, include_attribution=True):
    """Report each monthly cash flow once and value balances only at the closing boundary."""
    from .practical_kamino_positions import positions
    from .practical_kamino_sources import read_position
    selected = positions(root, profile["vote"])
    vote, rate = profile["vote"], profile.get("kamino_stake_rate", False)
    captures = {p["obligation"]: read_position(root, vote, p, rate) for p in selected}
    baseline = model.statement(root, profile, history) if baseline is None else baseline
    adjusted = {}
    if include_attribution:
        if reports is None:
            reports = model.stake_history(root, profile, history)
        adjusted = {r["month"]: r for r in model.statement(root, profile, history, "E", reports)}
    selection = profile.get("stake_selection", DEFAULT_SELECTION)
    fixings = _month_fixings(history)
    bond_lamports = _bond_lamports(root, profile)
    rows, details = [], []
    for actual in baseline:
        month = actual["month"]
        lo = month_start(month)
        hi = next_month(lo)
        parts = _position_slices(root, vote, selected, captures, lo, hi, rate)
        details.extend(parts)
        closing = [d for d in parts if d["end"] == str(hi.date())]
        row = dict(month=month, days=(hi - lo).days, operating_surplus_usd=actual["operating_surplus_usd"],
                   economic_profit_usd=actual["economic_profit_usd"])
        # An empty explicitly dated scope contributes nothing. No position configuration means unknown coverage.
        for k in (*PNL, "allocated_pnl_sol", "allocated_pnl_usd", *BALANCES):
            group = closing if k in BALANCES else parts
            row[k] = model.complete_sum(d.get(k) for d in group) if group or not selected else Decimal(0)
        row.update(_validator_returns_sol(actual, fixings.get(month), row["allocated_pnl_sol"],
                                          bond_lamports.get(month, 0)))
        rows.append(row)
        if not include_attribution:
            continue
        without = adjusted[month]
        row.update(_stake_means(history, reports, lo, hi))
        difference = model.subtract(actual["net"], without["net"])
        row["attributable_revenue_sol"] = None if difference is None else Decimal(difference) / SOL
        row["attributable_revenue_usd"] = model.subtract(actual["net_usd"], without["net_usd"])
        issues = []
        if not selected:
            issues.append("No obligations selected")
        elif not parts:
            issues.append("Outside the selected allocation dates")
        issues.extend(dict.fromkeys(d["coverage"] for d in parts if d.get("coverage")))
        if any(d.get("identity_conflict") for d in parts):
            issues.append("Conflicting historical Multiply identity")
        if any("Current ownership declaration does not cover this interval" in d["issues"] for d in parts):
            issues.append("Interval outside declared wallet ownership")
        if parts and any(row[k] is None for k in PNL):
            issues.append("Incomplete position P&L")
        if any(d["manual_applied"] for d in parts):
            issues.append("Includes manual P&L")
        costs = _manual(root, vote, "expenses-" + month)
        cost = model.decimal_or_none(costs.get("avoidable_expenses_usd"))
        if cost is not None and costs.get("selection") != selection:
            cost = None
            issues.append("Expense allocation refers to a different stake selection")
        if cost is not None and cost > actual["actual_expenses_usd"]:
            cost = None
            issues.append("Avoidable expenses exceed current invoices")
        if cost is None:
            issues.append("Avoidable expenses unconfirmed")
        row.update(avoidable_expenses_usd=cost, cost_input=costs)
        aligned = selection["direct"] and all(d["provider"] in selection["providers"] for d in parts
                                              if Decimal(d["allocation"]["allocation_pct"]) > 0)
        if not aligned:
            issues.append("Include direct stake and each allocated provider for the capital comparison")
        pnl = row["allocated_pnl_usd"]
        row["combined_return_usd"] = (model.complete_sum((actual["economic_profit_usd"], pnl))
                                      if profile.get("capital_performance") else actual["economic_profit_usd"])
        row["without_capital_return_usd"] = model.complete_sum((without["economic_profit_usd"], cost)) if aligned else None
        row["capital_contribution_usd"] = model.subtract(model.complete_sum((row["attributable_revenue_usd"], pnl)), cost) if aligned else None
        row["capital_coverage"] = " · ".join(issues) or "Selected positions covered"
    summaries = {key: _current_summary(cap) for key, cap in captures.items()}
    return dict(months=rows, periods=details, positions=selected, current=summaries, use_stake_rate=rate,
                selection=selection, includes_investment_pnl=profile.get("capital_performance", False))


def rollup(rows):
    """Selected period. Sum flows, day-weight monthly mean active stake, retain closing balances."""
    if not rows:
        return {}
    out = {k: model.complete_sum(r[k] for r in rows) for k in (*FLOWS, "operating_surplus_usd", "economic_profit_usd")}
    days = sum(r["days"] for r in rows)
    for key in STAKE:
        out[key] = (sum(r[key] * r["days"] for r in rows) / days if all(r[key] is not None for r in rows) else None)
    out.update({k: rows[-1][k] for k in BALANCES})
    out["capital_coverage"] = " | ".join(dict.fromkeys(r["capital_coverage"] for r in rows))
    return out


def attach_to_report(rows, result, annual):
    groups = defaultdict(list)
    for month in result["months"]:
        groups[month["month"][:4] if annual else month["month"]].append(month)
    for row in rows:
        metrics = rollup(groups[row["month"]]) if annual else groups[row["month"]][0]
        row.update({"position_" + k: metrics[k] for k in BALANCES})
        row.update({k: metrics[k] for k in (*STAKE, *FLOWS, "capital_coverage")})
        row["capital_valuation"] = "LST stake rate" if result["use_stake_rate"] else "Market prices"
