"""Earned-basis statement shared by the dashboard, CSV and print."""
from collections import defaultdict
from decimal import Decimal
import hashlib
import json
import re

from .allocation import months
from .evidence import _publish_blob, check_text, child, private_root
from .amounts import json_bytes
from . import practical_finance as finance

MODES = {"A": "All revenue", "B": "Exclude your direct stake",
         "C": "Exclude your stake and pool matching", "D": "Exclude selected pools",
         "E": "Selected personal stake and matching"}
DEPENDENT = ("inflation", "jito", "leader")
NATIVE = ("inflation", "jito", "leader", "subsidy", "shared", "vote_cost", "vat", "claim_cost",
          "gross", "network_cost", "net")
MONEY = ("gross_usd", "network_cost_usd", "net_usd", "available_net_usd", *finance.EXPENSE_FIELDS, finance.DEPOSIT_FIELD,
         "management_cost_usd", "known_expenses_usd", "operating_surplus_usd",
         "labor_value_usd", "economic_profit_usd", "actual_expenses_usd", "operating_subtotal_usd")


# Revenue reports name missing streams by their field; statements say it in words.
STREAM_NAMES = dict(inflation="Inflation commission", jito="MEV commission", leader="Leader revenue", subsidy="Subsidies",
                    shared="Shared rewards", vote_cost="Vote fees", vat="Admission tickets", claim_cost="Claim fees")


def gap_text(item):
    if item in STREAM_NAMES:
        return f"{STREAM_NAMES[item]} not known for every epoch"
    return {"historical SOL/USD": "No historical SOL/USD price for some epochs",
            "epoch calendar coverage": "Epoch boundaries do not cover the whole month"}.get(item, item)


def publish(root, profile):
    from .practical_revenue import revenue_report
    from .practical_market_prices import snapshot
    market = (None if profile.get("public_example") else
              snapshot(root, profile["start_month"], profile["end_month"]))
    result = revenue_report(root, profile["vote"], profile["start_month"], profile["end_month"],
                            captures=profile.get("captures", []), public_example=profile.get("public_example", False),
                            price_bundle=profile.get("price_bundle"), threshold_pct=profile.get("threshold_pct", "5"),
                            threshold_usd=profile.get("threshold_usd", "250"),
                            cost_responsibility=profile.get("cost_responsibility"), mappings=profile.get("mappings", ()),
                            market=market)
    body = json_bytes(result)
    check_text(body)
    digest = hashlib.sha256(body).hexdigest()
    directory = private_root(child(root, "practical-statements"))
    _publish_blob(child(directory, digest), body)
    profile["revenue_digest"] = digest


def revenue(root, profile):
    digest = profile.get("revenue_digest")
    if not digest:
        rows = [dict(month=m, streams={}, missing=["Historical revenue has not been retrieved."], warnings=[])
                for m in months(profile["start_month"], profile["end_month"])]
        return dict(months=rows, epochs=[], comparisons=[], limitations=[], evidence=[])
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid statement reference")
    body = child(child(root, "practical-statements"), digest).read_bytes()
    if hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("Historical statement digest mismatch")
    return json.loads(body)


def decimal_or_none(value):
    return None if value is None or value == "" else Decimal(str(value))


def complete_sum(values):
    values = list(values)
    return sum(values) if values and all(v is not None for v in values) else None


def vault_estimate_enabled(profile):
    return profile.get("vault_estimate_period") == [profile.get("start_month"), profile.get("end_month")]


def stake_history(root, profile, history, *, include_holdings=True, covered_only=True):
    from .practical_stake import stake_report
    estimate = vault_estimate_enabled(profile)
    from .practical_multi_stake import combined_history
    reports = {e["epoch"]: stake_report(root, profile["vote"], e["epoch"], e["start"], e["end"],
                                      e.get("active_stake_lamports"), profile.get("selected_pools", []),
                                      estimate_vault_targets=estimate, include_holdings=include_holdings)
            for e in history["epochs"]}
    return combined_history(root, profile, history, reports, covered_only=covered_only)


def _weight(report, mode):
    if mode in ("B", "C") and report.get("scenarios"):
        return report["scenarios"][mode]["lamports"]
    return report["combined_active_lamports"] if mode == "E" else report.get("excluded_pool_lamports")


def reductions(history, attribution, mode, *, covered_only=False):
    from .practical_revenue import adjusted_allocations
    from .practical_stake import scenario_amounts
    result = defaultdict(list)
    for e in history["epochs"]:
        report = attribution[e["epoch"]]
        if covered_only and (not report["validator_active_lamports"] or _weight(report, mode) is None):
            # Keep this epoch in the recorded baseline when its stake weight cannot be used.
            adjustments = e["streams"]
        else:
            adjustments = scenario_amounts(e["streams"], report, mode)
        lost = {k: (e["streams"][k] - adjustments[k] if e["streams"].get(k) is not None and
                     adjustments.get(k) is not None else None) for k in DEPENDENT}
        unknown = any(e["streams"].get(k) not in (0, None) and lost[k] is None for k in DEPENDENT)
        # Reallocate the remaining earnings with the same daily fixings and integer rounding as A.
        parts = {p["month"]: p for p in adjusted_allocations(e, adjustments)}
        for original in e["allocations"]:
            month = original["month"]
            part = parts[month]
            units, usd = {}, []
            for stream in DEPENDENT:
                base = original["streams"].get(stream)
                after = part["streams"].get(stream)
                # Unobserved earnings never entered A. An unmeasurable reduction of observed earnings is unknown.
                units[stream] = 0 if base is None else subtract(base, after)
                if base is None or base == 0:
                    usd.append(Decimal(0))
                else:
                    a = decimal_or_none(original["stream_usd"].get(stream))
                    b = decimal_or_none(part["stream_usd"].get(stream))
                    usd.append(Decimal(0) if a is None and units[stream] == 0 else subtract(a, b))
            result[month].append((units, None if unknown else sum(x for x in units.values() if x is not None),
                                  None if unknown else complete_sum(usd) if usd else Decimal(0), e["epoch"]))
    return result


def subtract(value, loss):
    return value - loss if value is not None and loss is not None else None


def _gap_notes(attribution, mode, epochs):
    notes = []
    relevant = set(epochs)
    if mode == "E":
        for epoch in epochs:
            report = attribution[epoch]
            if report["selection"]["sfdp"] and report["sfdp"]["active_basis"].startswith("modeled"):
                lag = report["sfdp_input"].get("active_target_epoch")
                if lag in attribution:
                    relevant.add(lag)
    for epoch in sorted(relevant):
        report = attribution[epoch]
        selection = report.get("selection", {})
        if (mode == "E" and epoch in epochs and selection.get("sfdp") and report.get("sfdp", {}).get("estimated")
                and report.get("selected_sfdp_lamports") is not None):
            notes.append("SFDP matching estimated from the saved JPool breakdown and the published schedule")
        for name, provider in report.get("providers", {}).items():
            traced = provider.get("traced_estimate")
            if (traced and epoch in epochs and name in selection.get("providers", ())
                    and (mode in {"B", "C"} or mode == "E" and selection.get("direct"))):
                notes.append(f"{name} direct stake estimated from wallet history and snapshots"
                             + (", capped at the provider's observed stake on the validator" if traced["capped"] else ""))
            estimate = provider.get("gap_estimate")
            if not estimate:
                continue
            if mode in {"B", "C"}:
                if name not in selection.get("providers", ()):
                    continue
                fields = ["direct_active"]
                if mode == "C":
                    fields.append("matching_active")
            elif mode == "D":
                fields = ["pool_total"] if name.casefold() in {p.casefold() for p in report["selected_pools"]} else []
            else:
                fields = [key for key, enabled in (("direct_active", selection.get("direct")),
                                                  ("matching_active", selection.get("pool_matching")))
                          if enabled and name in selection.get("providers", ())]
            if set(fields).intersection(estimate["fields"]):
                if name == "Vault" and "following_epoch" in estimate:
                    before, after = estimate["epoch"], estimate["following_epoch"]
                    notes.append(f"Vault bonus stake for covered epochs {before + 1}–{after - 1} estimated from "
                                 f"epoch {before} with epoch {after} as the later boundary")
                else:
                    notes.append(f"{name} stake for epoch {epoch} estimated from epoch {estimate['epoch']}")
    return list(dict.fromkeys(notes))


def _missing_providers(report):
    selection = report["selection"]
    return [name for name in selection["providers"]
            if ((selection["direct"] and report["providers"][name]["direct_active"] is None)
                or (selection["pool_matching"] and report["providers"][name]["matching_active"] is None))]


def _missing_stake_sources(attribution, epochs, *, covered_only=False, mode="E"):
    missing = {}
    for epoch in epochs:
        report = attribution[epoch]
        if mode in ("B", "C"):
            missing.update(dict.fromkeys(report.get("scenarios", {}).get(mode, {}).get("uncovered", ())))
            if covered_only and not report["validator_active_lamports"]:
                missing["validator active stake"] = None
            continue
        missing.update(dict.fromkeys(_missing_providers(report)))
        if report["selected_sfdp_lamports"] is None:
            missing["SFDP matching"] = None
        if report.get("selected_marinade_lamports", 0) is None:
            missing["Marinade matching"] = None
        if covered_only:
            if not report["validator_active_lamports"]:
                missing["validator active stake"] = None
            elif report["combined_active_lamports"] is None:
                missing["reconciled active stake"] = None
            if report["sfdp"]["active_basis"].startswith("modeled"):
                source_epoch = report["sfdp_input"]["active_target_epoch"]
                prior_gaps = _missing_providers(attribution[source_epoch])
                if prior_gaps:
                    missing.update(dict.fromkeys([*prior_gaps, "SFDP matching"]))
    return list(missing)


def _bond_usd(root, profile):
    """Confirmed Phase bonds' USD per month, valued at the saved hourly SOL/USD closes, and a warning or None."""
    from .practical_market_prices import snapshot
    from .practical_phase_bonds import DamagedSave, bond_usd_by_month, bonds, saved
    try:
        if not saved(root, profile["vote"]) or all(b["status"] != "confirmed" for b in bonds(root, profile["vote"])):
            return {}, None   # nothing to count: no folder made and no prices read
        market = None if profile.get("public_example") else snapshot(root, profile["start_month"], profile["end_month"])
        return bond_usd_by_month(root, profile, (market or {}).get("hourly", {})), None
    except DamagedSave as exc:   # named on every month; no bond figure counts
        return {}, f"{exc}, so Phase bonds aren’t counted."


def statement(root, profile, history, mode="A", attribution=None, *, covered_only=None):
    if mode not in MODES:
        raise ValueError("Unknown statement view")
    # Personal stake views use whatever stake is known and list the rest; D excludes whole pools.
    covered_only = mode in ("B", "C", "E") if covered_only is None else covered_only
    offsets = {} if mode == "A" else reductions(history, attribution, mode, covered_only=covered_only)
    inputs = finance.read_months(root)
    recurring = finance.read_recurring(root)
    bond_usd, bond_warning = _bond_usd(root, profile)
    rows = []
    for period in history["months"]:
        month = period["month"]
        row = dict(month=month, mode=mode)
        row.update({s: period.get("streams", {}).get(s) for s in NATIVE})
        row.update({k: period.get(k + "_lamports") for k in ("gross", "network_cost", "net")})
        row.update({k: decimal_or_none(period.get(k)) for k in ("gross_usd", "network_cost_usd", "net_usd")})
        row["available_net_usd"] = decimal_or_none(period.get("available_net_usd"))
        gaps = [gap_text(item) for item in period.get("missing", [])]
        if not period.get("complete_calendar"):
            gaps.append("Incomplete calendar coverage")
        warnings = list(period.get("warnings", [])) + ([bond_warning] if bond_warning else [])
        base_gross = row["gross_usd"]
        if mode != "A":
            changes = offsets.get(month, [])
            epochs = [c[3] for c in changes]
            loss = complete_sum(c[1] for c in changes)
            loss_usd = complete_sum(c[2] for c in changes)
            uncovered = _missing_stake_sources(attribution, epochs, covered_only=True, mode=mode) if covered_only else []
            if uncovered and loss == 0:
                # With gaps and no supported deduction, there is no useful adjusted figure.
                loss = loss_usd = None
            partial = bool(uncovered) and loss is not None
            for k in DEPENDENT:
                deduction = None if uncovered and loss is None else complete_sum(c[0][k] for c in changes)
                row[k] = subtract(row[k], deduction)
            for k in ("gross", "net"):
                row[k] = subtract(row[k], loss)
                row[k + "_usd"] = subtract(row[k + "_usd"], loss_usd)
            if loss is None:
                gaps.append("Historical stake or active tranche unavailable for this view")
            if partial:
                row["partial_stake_adjustment"] = True
                gaps.append("Stake adjustment uses covered amounts. Missing coverage includes " + ", ".join(uncovered))
            gap_estimates = _gap_notes(attribution, mode, epochs)
            if gap_estimates:
                row["stake_gap_estimates"] = gap_estimates
                warnings.extend(gap_estimates)
            if mode in {"B", "C", "E"}:
                blocked_epochs = [change[3] for change in changes if change[1] is None]
                row["stake_gap_epochs"] = blocked_epochs
                row["stake_gap_sources"] = (uncovered if covered_only else
                                            _missing_stake_sources(attribution, blocked_epochs, mode=mode))
                if mode in {"B", "C"}:
                    # With known stake counted, an epoch whose Vault stake is unknown is not blocked; name it anyway.
                    vault_unknown = [e for e in epochs if "Vault" in attribution[e].get("scenarios", {}).get(mode, {}).get("uncovered", ())]
                    row["vault_gap_epochs"] = [epoch for epoch in dict.fromkeys([*blocked_epochs, *vault_unknown])
                                               if attribution[epoch].get("target_slot") is None]
                    if mode == "C":
                        row["bonus_gap_epochs"] = [epoch for epoch in blocked_epochs
                                                   if attribution[epoch]["bonus_active_lamports"] is None]
            row["available_net_usd"] = row["net_usd"]
        own = inputs.get(month, finance.default_month(month))
        # A month without its own entry follows the recurring values; the labels say which inputs did.
        manual, used = finance.effective_month(own, recurring)
        cost = finance.calculate_month(manual, row["net_usd"], gross_usd=base_gross, bond_usd=bond_usd.get(month, finance.ZERO))
        if month in bond_usd and cost["deposit_source"] != "entered":
            cost["deposit_source"] = "bond"   # a bond month that nets to 0, or whose value is unknown, still names it
        row.update(cost)
        row.update({k: decimal_or_none(manual.get(k)) for k in finance.EXPENSE_FIELDS})
        # The invoice column holds only an invoice entered for this month.
        row["management_usd"] = decimal_or_none(own.get("management_usd"))
        if "management" in used and manual["management_usd"] != "":
            row["management_status"] = "recurring"
        entered = [k for k in finance.INPUT_LABELS if k not in used and (
            finance.own_time(own) if k == "operator_time" else
            own["management_usd"] != "" or own["management_estimate_pct"] != "" if k == "management" else own[k] != "")]
        row.update(recurring_inputs=[finance.INPUT_LABELS[k] for k in used],
                   entered_inputs=[finance.INPUT_LABELS[k] for k in entered],
                   # Anything typed for the month, notes and one-off hours included; the ledger shows it as begun.
                   own_entry=own != finance.default_month(month))
        gaps.extend(cost["gaps"])
        if any(c.get("month") == month and c.get("warning") for c in history.get("comparisons", [])):
            warnings.append("Provider difference exceeds the review threshold")
        profit = row.get("economic_profit_usd")
        if profit is not None:
            deltas = [abs(Decimal(str(c["difference_usd"]))) for c in history.get("comparisons", [])
                      if c.get("month") == month and c.get("difference_usd") is not None]
            if any(d >= abs(profit) and d > 0 for d in deltas):
                warnings.append("A reported provider difference could change the sign of economic profit")
            if gaps or warnings:
                warnings.append("Unresolved amounts could change the sign of economic profit")
        row.update(gaps=list(dict.fromkeys(gaps)), warnings=list(dict.fromkeys(warnings)),
                   status="Conditional estimate" if gaps or warnings else "Estimate", evidence_id=profile.get("revenue_digest", ""))
        rows.append(row)
    return rows


def rollup(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    result = []
    for period, group in groups.items():
        out = {k: complete_sum(r.get(k) for r in group) for k in (*NATIVE, *MONEY)}
        following = sum(bool(r.get("recurring_inputs")) for r in group)
        out["recurring_inputs"] = f"Used in {following} of {len(group)} months" if following else ""
        gaps = list(dict.fromkeys(g for r in group for g in r["gaps"]))
        out.update(month=period, mode=group[0]["mode"], start=group[0]["month"], end=group[-1]["month"],
                   gaps=gaps, warnings=list(dict.fromkeys(g for r in group for g in r["warnings"])),
                   status="Conditional estimate" if any(r["status"] == "Conditional estimate" for r in group) else "Estimate",
                   evidence_id=group[0]["evidence_id"])
        result.append(out)
    return result
