"""One historical observation per wallet, provider and epoch in the private stake workspace."""
import json
from datetime import datetime, timezone

from .allocation import utc
from .claims import public_key
from .dashboard_html import sol_text
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .investments import integer, split
from .practical_stake import _ratio, wallets
from .practical_stake_sources import folder, freeze
from .amounts import require

PROVIDERS = ("Vault", "Native", "SolBlaze", "JPool", "Definity", "Marinade bond", "Validator LST")
MANUAL_PROVIDERS = PROVIDERS[1:]
UNMATCHED = {"Native": "Native stake has no pool allocation or pool matching",
             "Marinade bond": "A bond has no pool or pool matching", "Validator LST": "An LST has no pool matching"}
AMOUNTS = ("exposure", "direct_active", "pool_total", "matching_target", "matching_active")
COVERAGE = ("manual estimate", "historical record", "confirmed absent", "missing history",
            "retrieval failed", "unsupported integration")
DEFAULT_SELECTION = dict(providers=["Vault"], direct=True, pool_matching=False, sfdp=False, marinade=False)
ALL_STAKE_SELECTION = dict(providers=PROVIDERS, direct=True, pool_matching=True, sfdp=True, marinade=True)
# The archived awards in this period could not be reproduced from the published flags alone.
VAULT_LEADERS_GAP = range(1001, 1052)
TRACED = "wallet estimate"
SOL = 1_000_000_000
_DEPOSITS = ("Tagged deposits held for the whole epoch, in SOL",)
_POOL_CAP = ("Capped at the pool’s stake on this validator",)
ESTIMATE_BASIS = {
    "Definity": (*_DEPOSITS, *_POOL_CAP, "Fully checked wallets count as zero before their first tagged deposit",
                 "Deposits before the checked period aren’t seen"),
    "SolBlaze": (*_DEPOSITS, "Plus bSOL in included Kamino Multiply positions, up to the wallet’s current CLS target",
                 *_POOL_CAP, "No CLS target and no SolBlaze history counts as zero"),
    "JPool": ("No JSOL directed here and no JPool history counts as zero",),
    "Native": ("Stake accounts you control today, dated by activation and deactivation",
               "Today’s amount, so earlier epochs include later rewards", "Accounts closed earlier aren’t seen"),
    "Validator LST": ("Tokens held in your wallets for the whole epoch",
                      "Valued at the pool’s SOL-per-token rate, interpolated between readable epochs",
                      *_POOL_CAP, "Tokens outside your wallets aren’t seen"),
}


def _records(root, vote, epoch):
    path = child(folder(root, vote, "provider-epochs"), str(integer(epoch)) + ".json")
    if not path.exists():
        return []
    raw = folder(root, vote, "raw")
    records = []
    for pin in json.loads(path.read_bytes()):
        entry = json.loads(checked_blob(raw, None, pin))
        require((entry["vote"], entry["epoch"]) == (vote, epoch), "Historical wallet observation scope mismatch")
        records.append(dict(entry, receipt=pin))
    return records


def save_observation(root, vote, row):
    """Replace a wallet's reconciled epoch total. Binding and portfolio legs share underlying position IDs."""
    provider, epoch = row["provider"], integer(row["epoch"])
    require(provider in MANUAL_PROVIDERS, "Select a supported manual provider")
    # The bond belongs to the vote account: its records use the "validator" key and need no wallet.
    bond = provider == "Marinade bond"
    wallet = row["wallet"] if bond else public_key(row["wallet"])
    require(wallet == "validator" or not bond, "Record the bond for the validator, not a wallet")
    require(bond or wallet in {w["address"] for w in wallets(root, vote)}, "Register this wallet first")
    coverage = row["coverage"]
    require(coverage in COVERAGE, "Choose historical coverage")
    evidence = row.get("evidence", "").strip()
    require(bool(evidence), "Describe the dated direction, activation evidence or gap")
    raw_ids = row.get("position_ids", [])
    require(isinstance(raw_ids, list), "Supply a list of underlying position references")
    ids = [str(k).strip() for k in raw_ids]
    require(all(ids) and len(ids) == len(set(ids)), "Count each underlying position only once")
    amounts = {k: integer(row[k]) if row.get(k) is not None else None for k in AMOUNTS}
    if coverage in COVERAGE[3:]:
        require(all(v is None for v in amounts.values()), "Leave unavailable historical amounts blank")
    elif coverage == "confirmed absent":
        require(not any(amounts[k] for k in AMOUNTS if k != "pool_total"),
                "Confirmed whole-epoch absence requires zero attributable tranches")
        amounts.update(dict.fromkeys(("exposure", "direct_active", "matching_target", "matching_active"), 0))
    else:
        require(bool(ids), "Supply the underlying stake account or position identifiers")
        require(any(v is not None for v in amounts.values()), "Enter a supported historical amount")
    if provider in UNMATCHED:
        require(not amounts["matching_target"] and not amounts["matching_active"]
                and (provider == "Validator LST" or amounts["pool_total"] is None), UNMATCHED[provider])
        amounts.update(matching_target=0, matching_active=0)
    require(amounts["pool_total"] is None or sum(amounts[k] or 0 for k in ("direct_active", "matching_active"))
            <= amounts["pool_total"], "Attributed active stake exceeds the pool delegation")
    observed_at = row.get("observed_at") or None
    if observed_at:
        observed_at = utc(observed_at).isoformat()
    records = [r for r in _records(root, vote, epoch) if (r["provider"], r["wallet"]) != (provider, wallet)]
    other_ids = {k for r in records for k in r["position_ids"]}
    require(not other_ids.intersection(ids), "An underlying position already belongs to another wallet or provider")
    entry = dict(epoch=epoch, vote=vote, provider=provider, wallet=wallet, coverage=coverage, evidence=evidence,
                 observed_at=observed_at, recorded_at=datetime.now(timezone.utc).isoformat(),
                 position_ids=ids, **amounts)
    entry["receipt"] = freeze(folder(root, vote, "raw"), json.dumps(entry, sort_keys=True).encode(), {})["sha256"]
    save_json(child(folder(root, vote, "provider-epochs"), str(epoch) + ".json"), [r["receipt"] for r in [*records, entry]])
    return entry


def _sum(values):
    return None if any(v is None for v in values) else sum(values)


def _one_total(values):
    """Separate observations of one pool's stake on the vote agree within 1 SOL or 0.01%."""
    if not values:
        return None
    first = values[0]
    return first if all(abs(v - first) <= max(SOL, first // 10_000) for v in values) else None


def provider_report(name, records, stake, start, end, allocation=None, traced=None):
    """Provider totals share the same fields. Unknown wallet coverage propagates to the affected tranche.

    ``traced`` maps wallets to estimated direct stake. It fills only wallets without a saved record.
    Pool estimates also need the provider's observed stake on this validator, which caps them."""
    pool = stake["pools"].get(name, stake["pools"].get(name.lower()))
    if name == "Vault":
        # A manual cohort amount can have an unknown wallet split. Only allocate the
        # historical target-share estimate when the covered wallet weights are known.
        personal = stake["personal_active_lamports"]
        weights = {w["address"]: w["directed_lamports"] for w in stake["wallets"]
                   if w["ownership_status"] == "operator-declared for the whole epoch"}
        shares = {}
        if (personal is not None and stake["personal_basis"].startswith("personal share of the historical")
                and all(v is not None for v in weights.values()) and (sum(weights.values()) or personal == 0)):
            shares = split(personal, weights)
        wallet_rows = [dict(w, wallet=w["address"], exposure=w["directed_lamports"],
                            direct_active=shares.get(w["address"]), matching_active=None)
                       for w in stake["wallets"]]
        return dict(provider=name, exposure=stake["personal_directed_lamports"], direct_active=stake["personal_active_lamports"],
                    pool_total=pool, matching_target=stake["dependent_target"], matching_active=stake["bonus_active_lamports"],
                    coverage=stake.get("vault_coverage", {}), confidence=stake["personal_basis"], matching_basis=stake["bonus_basis"],
                    wallets=wallet_rows, evidence=stake["evidence"], target_slot=stake["target_slot"])
    by_wallet = {r["wallet"]: r for r in records if r["provider"] == name}
    rows, included, totals, issues = [], [], [], []
    traced = traced if pool is not None or name == "Native" else {}
    if pool is not None:
        totals.append(pool)
    if allocation and allocation.get("pool_active_lamports") is not None:
        totals.append(allocation["pool_active_lamports"])
    for registration in stake["wallets"]:
        address = registration["address"]
        ownership = registration["ownership_status"]
        row = dict(by_wallet.get(address, dict(wallet=address, coverage="missing history", **dict.fromkeys(AMOUNTS))))
        row["ownership_status"] = ownership
        row.setdefault("label", registration.get("label") or address)
        if traced and address in traced and row["coverage"] == "missing history":
            row.update(coverage=TRACED, direct_active=traced[address])
        rows.append(row)
        if ownership == "outside declared period":
            continue
        if row.get("observed_at") and not start <= utc(row["observed_at"]) < end:
            issues.append("Observation timestamp outside earning epoch")
            row["coverage"] = "timestamp outside epoch"
        if row.get("pool_total") is not None and row["coverage"] != "timestamp outside epoch":
            totals.append(row["pool_total"])
        if ownership != "operator-declared for the whole epoch" or row["coverage"] == "timestamp outside epoch":
            included.append(dict.fromkeys(AMOUNTS))
        else:
            included.append(row)
    summary = {k: _sum([r.get(k) for r in included]) if rows else None for k in AMOUNTS if k != "pool_total"}
    if name in UNMATCHED:
        summary.update(matching_target=0, matching_active=0)
    pool = _one_total(totals)
    conflict = bool(totals) and pool is None
    known_active = sum(r.get(k) or 0 for r in included for k in ("direct_active", "matching_active"))
    estimated = any(r.get("coverage") == TRACED for r in included)
    capped = False
    if estimated and pool is not None and known_active > pool and summary["direct_active"] is not None:
        # Directed principal is not necessarily all active. Never attribute more than the pool holds.
        capped = True
        summary["direct_active"] = max(0, pool - sum(r.get("matching_active") or 0 for r in included))
        known_active = summary["direct_active"] + (summary["matching_active"] or 0)
    if conflict or pool is not None and known_active > pool:
        issues.append("Conflicting pool total or attributed tranches exceed it")
        summary.update(direct_active=None, matching_active=None)
    statuses = sorted({r["coverage"] for r in rows if r["ownership_status"] != "outside declared period"})
    coverage = ", ".join(statuses) or ("outside declared period" if rows else "no registered wallets")
    if any(r["ownership_status"] == "historical coverage unresolved" for r in rows):
        coverage += " · ownership incomplete"
    result = dict(provider=name, pool_total=pool, coverage=coverage, confidence="; ".join(issues) or coverage,
                  wallets=rows, issues=issues, allocation=allocation, **summary)
    if estimated and summary["direct_active"] is not None:
        result["traced_estimate"] = dict(basis=ESTIMATE_BASIS[name], capped=capped)
    return result


def kamino_bsol_positions(root, profile):
    """Each wallet's bSOL Multiply positions: included or only discovered, with dated collateral when verified."""
    from decimal import Decimal
    from .practical_kamino_positions import candidates, positions
    from .practical_kamino_sources import PROVIDER_MINTS, read_position
    vote, rate = profile["vote"], profile.get("kamino_stake_rate", False)
    mint = PROVIDER_MINTS["SolBlaze"]
    by_wallet = {}
    included = set()
    for position in positions(root, vote):
        if position["provider"] != "SolBlaze" or not position["allocations"]:
            continue
        included.add(position["obligation"])
        capture = read_position(root, vote, position, rate) or read_position(root, vote, position, not rate)
        marks = []
        for row in capture.get("metrics", ()) if capture.get("multiply_verified") else ():
            if row["deposit_mints"] == []:
                marks.append((utc(row["timestamp"]), 0))
            elif row["deposit_mints"] == [mint] and row["gross_sol"] is not None:
                marks.append((utc(row["timestamp"]), int(Decimal(row["gross_sol"]) * SOL)))
        windows = [(utc(a["effective_start_date"] + "T00:00:00Z"),
                    utc(a["effective_end_date"] + "T00:00:00Z") if a["effective_end_date"] else None)
                   for a in position["allocations"] if a["ownership_covered"]]
        by_wallet.setdefault(position["wallet"], []).append(dict(
            obligation=position["obligation"], included=True, captured=bool(capture),
            verified=bool(capture.get("multiply_verified")), marks=sorted(marks), windows=windows))
    for row in candidates(root, vote):
        if row["provider"] == "SolBlaze" and row["obligation"] not in included:
            by_wallet.setdefault(row["wallet"], []).append(dict(
                obligation=row["obligation"], included=False, captured=False, verified=False, marks=[], windows=[]))
    return by_wallet


def _kamino_bsol_holdings(root, profile):
    """Dated SOL value of bSOL collateral per wallet across its included, verified Multiply positions."""
    return {wallet: [(p["marks"], p["windows"]) for p in items if p["verified"]]
            for wallet, items in kamino_bsol_positions(root, profile).items() if any(p["verified"] for p in items)}


def latest_cls_targets(root, vote):
    """Wallet → (CLS target lamports to this vote, observation time) from the latest current SolBlaze snapshot."""
    from .practical_pool_sources import _observation_envelopes
    latest = {}
    for _, envelope in _observation_envelopes(root, vote):
        summary = envelope["summary"]
        if summary["provider"] == "SolBlaze" and summary["coverage"] == "current only" and (
                envelope["wallet"] not in latest or summary["observed_at"] > latest[envelope["wallet"]][1]):
            latest[envelope["wallet"]] = (envelope["facts"].get("direct_target_lamports"), summary["observed_at"])
    return {wallet: (target, utc(observed)) for wallet, (target, observed) in latest.items()}


def kamino_bsol_note(items, target, observed, start, end):
    """Plain reason why a wallet's Kamino bSOL is or is not counted for an epoch."""
    if target is None:
        return "no SolBlaze check yet, use Fetch new data"
    if not target:
        return "SolBlaze reports no CLS target to this validator (checked " + observed.date().isoformat() + ")"
    if not any(p["included"] for p in items):
        return "position found but not included"
    if not any(p["captured"] for p in items if p["included"]):
        return "history not fetched, use Fetch new data"
    series = [(p["marks"], p["windows"]) for p in items if p["verified"]]
    if not series:
        return "not confirmed as bSOL Multiply"
    first = _kamino_run_start(series, observed)
    if first is None:
        return "no bSOL collateral before the SolBlaze check"
    if start < first:
        return "counted from " + first.date().isoformat()
    held = _held_in_epoch(series, start, end)
    if held is None:
        return "not included for the whole epoch"
    return sol_text(held / SOL) + " SOL counted"


def _held_in_epoch(series, start, end):
    """Lowest collateral across the epoch in the positions included for the whole epoch.

    A position without a mark at the epoch start held nothing for the whole epoch. None when no
    included position covers the epoch."""
    total, covered = 0, False
    for marks, windows in series:
        if not any(lo <= start and (hi is None or end <= hi) for lo, hi in windows):
            continue
        covered = True
        opening = [amount for when, amount in marks if when <= start]
        if opening:
            total += min([opening[-1], *(amount for when, amount in marks if start < when < end)])
    return total if covered else None


def _kamino_run_start(series, snapshot_time):
    """Earliest time of the unbroken run of positive combined holdings that reaches the snapshot."""
    times = sorted({when for marks, _ in series for when, _ in marks if when <= snapshot_time})
    start = None
    for when in reversed(times):
        held = sum(next((a for t, a in reversed(marks) if t <= when), 0) for marks, _ in series)
        if held <= 0:
            break
        start = when
    return start


def wallet_stake_estimates(root, profile, history):
    """Estimated direct stake by epoch, provider and wallet from saved wallet history and snapshots."""
    from .practical_directed_estimates import DEPOSITS, wallet_estimates
    from .practical_directed_history import _scan_complete, saved_wallet_history
    from .practical_pool_sources import _observation_envelopes
    vote = profile["vote"]
    registry = wallets(root, vote)
    scans = saved_wallet_history(root, profile, registry)
    result = {}

    def put(epoch, provider, wallet, amount):
        result.setdefault(epoch, {}).setdefault(provider, {}).setdefault(wallet, amount)

    for epoch, providers in wallet_estimates(root, vote, scans, history["epochs"], registry=registry).items():
        for provider, items in providers.items():
            amounts = result.setdefault(epoch, {}).setdefault(provider, {})
            for item in items:
                amounts[item["wallet"]] = amounts.get(item["wallet"], 0) + item["estimated_principal_lamports"]
    latest = {}
    for _, envelope in _observation_envelopes(root, vote):
        key = (envelope["wallet"], envelope["summary"]["provider"])
        if envelope["summary"]["coverage"] == "current only" and (
                key not in latest or envelope["summary"]["observed_at"] > latest[key]["summary"]["observed_at"]):
            latest[key] = envelope
    for (wallet, provider), envelope in latest.items():
        facts = envelope["facts"]
        if provider != "Native" or "observation_epoch" not in facts:
            continue
        accounts = [p for p in facts["positions"] if "staker" in p["authority_roles"]]
        for entry in history["epochs"]:
            epoch = entry["epoch"]
            if epoch <= facts["observation_epoch"]:
                put(epoch, "Native", wallet, sum(p["delegated_lamports"] for p in accounts
                                                if p["activation_epoch"] < epoch <= p["deactivation_epoch"]))
    holdings = _kamino_bsol_holdings(root, profile)
    for wallet, series in holdings.items():
        snapshot = latest.get((wallet, "SolBlaze"))
        target = snapshot["facts"].get("direct_target_lamports") if snapshot else None
        if not target:
            continue
        observed = utc(snapshot["summary"]["observed_at"])
        first = _kamino_run_start(series, observed)
        for entry in history["epochs"]:
            start, end = utc(entry["start"]), utc(entry["end"])
            if first is None or start < first or start >= observed:
                continue
            held = _held_in_epoch(series, start, end)
            if held is None:
                continue
            amounts = result.setdefault(entry["epoch"], {}).setdefault("SolBlaze", {})
            traced = amounts.get(wallet, 0)
            amounts[wallet] = max(traced, min(target, traced + held))
    current_zero = {"SolBlaze": "direct_target_lamports", "JPool": "direct_exposure_lamports"}
    for scan in scans:
        wallet = scan["wallet"]
        through = utc(scan.get("through", scan["end"] + "T00:00:00Z"))
        # The checked history must reach the epoch start. A later deposit or direction change cannot
        # raise that epoch's full-epoch minimum, so the epoch that crosses the period end is covered too.
        covered = [e for e in history["epochs"] if utc(e["start"]) < through]
        # Every Definity deposit mints to the wallet's definSOL account, so its complete history suffices.
        if _scan_complete(scan.get("definsol_scan")) or "definsol_scan" not in scan and _scan_complete(scan):
            first = min((utc(e["timestamp"]) for e in scan["events"] if e["provider"] == "Definity"
                         and e["action"] == DEPOSITS["Definity"] and e["target_vote"] == vote), default=None)
            for entry in covered:
                if first is None or utc(entry["start"]) < first:
                    put(entry["epoch"], "Definity", wallet, 0)
        if not _scan_complete(scan):
            continue
        for provider, field in current_zero.items():
            snapshot = latest.get((wallet, provider))
            if (snapshot and snapshot["facts"].get(field) == 0
                    and not any(e["provider"] == provider for e in scan["events"])):
                for entry in covered:
                    put(entry["epoch"], provider, wallet, 0)
    return result


def _owned_wallets(provider):
    rows = provider["wallets"]
    if any(w["ownership_status"] == "historical coverage unresolved" for w in rows):
        return None
    return {w["wallet"] for w in rows if w["ownership_status"] == "operator-declared for the whole epoch"}


def _estimate_gaps(reports):
    """Use only the original observations on both sides of an isolated gap."""
    from .practical_pool_sources import INVALID_ALLOCATION_DETAILS

    original = {epoch: dict(stake["providers"]) for epoch, stake in reports.items()}
    for epoch, stake in reports.items():
        if epoch - 1 not in original or epoch + 1 not in original or not stake["validator_active_lamports"]:
            continue
        total = stake["validator_active_lamports"]
        for name in PROVIDERS:
            if name == "Native":
                continue
            current = original[epoch][name]
            prior, following = original[epoch - 1][name], original[epoch + 1][name]
            if name == "Vault":
                eligible = (stake["vault_coverage"]["direction"] in {"missing_history", "retrieval_failed"}
                            and not any(stake["vault_transition"].values()))
                if not eligible:
                    continue
                manual = stake["evidence"]["manual"]
                missing_wallets = not any(k in manual for k in ("personal_active_lamports", "personal_active_pct",
                    "direct_active_lamports", "bonus_active_lamports", "bonus_active_pct", "assume_target_mix"))
            else:
                if current["issues"] or (current.get("allocation") or {}).get("detail") in INVALID_ALLOCATION_DETAILS:
                    continue
                missing_wallets = all(w["coverage"] == "missing history" for w in current["wallets"]
                                      if w["ownership_status"] == "operator-declared for the whole epoch")
            fields = ["pool_total"]
            owners = _owned_wallets(current)
            if missing_wallets and owners and owners == _owned_wallets(prior) == _owned_wallets(following):
                fields.extend(("direct_active", "matching_active"))
            values = {key: prior[key] for key in fields
                      if current[key] is None and prior[key] is not None and following[key] is not None}
            if not values:
                continue
            estimate = dict(current, **values)
            pool = estimate["pool_total"]
            active = (estimate["direct_active"] or 0) + (estimate["matching_active"] or 0)
            if (pool is not None and (pool > total or active > pool)) or active > total:
                continue
            if name == "Vault" and pool is None:
                continue
            basis = f"Estimated from epoch {epoch - 1}"
            estimate.update(gap_estimate=dict(epoch=epoch - 1, fields=list(values)), confidence=basis)
            stake["providers"][name] = estimate
            if name == "Vault":
                if "direct_active" in values:
                    stake.update(personal_active_lamports=estimate["direct_active"], personal_basis=basis,
                                 personal_active_pct=_ratio(estimate["direct_active"], total))
                if "matching_active" in values:
                    stake.update(bonus_active_lamports=estimate["matching_active"], bonus_basis=basis)


def _estimate_vault_leaders_gap(reports):
    """Bridge the historical rule gap using original observations on both sides."""
    anchors = sorted(epoch for epoch, stake in reports.items()
                     if VAULT_LEADERS_GAP.start - 1 <= epoch <= VAULT_LEADERS_GAP.stop
                     and (stake["rank"] is not None or stake["dependent_target"] is not None))
    for before, after in zip(anchors, anchors[1:]):
        if after - before < 2:
            continue
        left, right = reports[before], reports[after]
        if any(s["rank"] is None or s["rank_without"] is None or s["dependent_target"] is None
               or not s["published_bonus_target"] for s in (left, right)):
            continue
        dependent = bool(left["dependent_target"])
        if dependent != bool(right["dependent_target"]):
            continue
        owners = _owned_wallets(left["providers"]["Vault"])
        if not owners or owners != _owned_wallets(right["providers"]["Vault"]):
            continue
        active = [s["bonus_active_lamports"] if "matching_active" not in
                  s["providers"]["Vault"].get("gap_estimate", {}).get("fields", ()) else None for s in (left, right)]
        active_supported = None not in active and bool(active[0]) == bool(active[1])
        estimate = dict(epoch=before, following_epoch=after)
        basis = f"Estimated from epoch {before} with epoch {after} as the later boundary"
        for epoch in range(before + 1, after):
            stake = reports.get(epoch)
            if not stake or not stake["published_bonus_target"] or not stake["personal_directed_lamports"]:
                continue
            provider = stake["providers"]["Vault"]
            if stake["evidence"]["manual_conflict"] or _owned_wallets(provider) != owners:
                continue
            award = stake["published_bonus_target"]
            target = award if dependent else 0
            ranks = {k: left["ranking"].get(k) for k in ("rank", "rank_without", "rank_without_last")}
            stake.update(rank=ranks["rank"], rank_without=ranks["rank_without"], dependent_target=target,
                         ranking=dict(ranks, bonus_target=award, dependent_target=target, rule=basis),
                         ranking_gap_estimate=estimate)
            provider["matching_target"] = target
            manual = stake["evidence"]["manual"]
            pool, total = provider["pool_total"], stake["validator_active_lamports"]
            personal = stake["personal_active_lamports"]
            if (not active_supported or stake["bonus_active_lamports"] is not None
                    or "bonus_active_lamports" in manual or "bonus_active_pct" in manual
                    or personal is None or pool is None or not total or pool > total):
                continue
            capacity = pool - max(personal, stake["direct_active_lamports"] or 0)
            if capacity < 0:
                continue
            amount = min(active[0], target, capacity)
            active_basis = basis + (" and capped by the epoch’s award or active Vault stake" if amount < active[0] else "")
            stake.update(bonus_active_lamports=amount, bonus_basis=active_basis)
            provider.update(matching_active=amount, matching_basis=active_basis, confidence=active_basis,
                            gap_estimate=dict(estimate, fields=["matching_active"]))


def combined_history(root, profile, history, reports, *, covered_only=True):
    """Selected stake per epoch. By default an unknown provider or tranche is left out and listed in
    ``uncovered_providers``, so the totals are lower bounds rather than unknown. ``covered_only=False``
    restores the strict rule in which any unknown selected amount makes the total unknown."""
    from .practical_sfdp import calculate_sfdp, read_sfdp
    from .practical_pool_sources import jpool_epoch_observation
    from .practical_stake_extra import EXTRA_PROVIDERS, bond_period, extra_reports, lst_period, marinade_matching
    selection = profile.get("stake_selection", DEFAULT_SELECTION)
    vote = profile["vote"]
    traced = wallet_stake_estimates(root, profile, history) if profile.get("estimate_stake_gaps") else {}
    bonds, lst = bond_period(root, vote, [e["epoch"] for e in history["epochs"]]), lst_period(root, profile, history)
    for entry in history["epochs"]:
        epoch = entry["epoch"]
        stake = reports[epoch]
        records = _records(root, vote, epoch)
        allocation = jpool_epoch_observation(root, vote, epoch)
        start, end = utc(entry["start"]), utc(entry["end"])
        stake["providers"] = {p: provider_report(p, records, stake, start, end,
                                                allocation if p == "JPool" else None, traced.get(epoch, {}).get(p))
                              for p in PROVIDERS if p not in EXTRA_PROVIDERS}
        stake["providers"].update(extra_reports(records, stake, start, end, bonds[epoch], lst, epoch))
    if profile.get("estimate_stake_gaps"):
        _estimate_gaps(reports)
        _estimate_vault_leaders_gap(reports)
    for epoch, stake in reports.items():
        providers = stake["providers"]
        # A whole-pool exclusion is a separate counterfactual. A reported provider total
        # can supply its complete single pool even when wallet-level coverage is missing.
        whole = stake["selected_pools"]
        if len(whole) == 1:
            provider = next((p for p in MANUAL_PROVIDERS if p.lower() == whole[0].lower() and p != "Native"), None)
            if provider:
                amount = providers[provider]["pool_total"]
                total = stake["validator_active_lamports"]
                stake["excluded_pool_lamports"] = amount if total is None or amount is not None and amount <= total else None
        if profile.get("estimate_stake_gaps") and stake["excluded_pool_lamports"] is None and whole:
            by_name = {p.casefold(): r for p, r in providers.items()}
            selected_pools = [by_name.get(p.casefold(), {}) for p in whole]
            amounts = [r.get("pool_total", stake["pools"].get(p)) for p, r in zip(whole, selected_pools)]
            estimated = _sum(amounts)
            has_estimate = any("pool_total" in r.get("gap_estimate", {}).get("fields", []) for r in selected_pools)
            if has_estimate and estimated is not None and estimated <= stake["validator_active_lamports"]:
                stake["excluded_pool_lamports"] = estimated
        selected = [providers[p] for p in selection["providers"]]
        direct_amounts = [r["direct_active"] for r in selected] if selection["direct"] else []
        bonus_amounts = [r["matching_active"] for r in selected] if selection["pool_matching"] else []
        direct, bonus = _sum(direct_amounts), _sum(bonus_amounts)
        uncovered = [r["provider"] for r in selected
                     if (selection["direct"] and r["direct_active"] is None)
                     or (selection["pool_matching"] and r["matching_active"] is None)]
        if covered_only:
            # Known stake is a lower bound. It also feeds the SFDP counterfactual.
            direct = sum(v for v in direct_amounts if v is not None)
            bonus = sum(v for v in bonus_amounts if v is not None)
        removed = _sum([direct, bonus])
        stake["uncovered_providers"] = uncovered
        # Fixed comparisons over the same providers: B removes direct stake, C adds pool matching.
        stake["scenarios"] = {}
        for mode, fields in (("B", ("direct_active",)), ("C", ("direct_active", "matching_active"))):
            amounts = [r[f] for r in selected for f in fields]
            stake["scenarios"][mode] = dict(
                lamports=sum(v for v in amounts if v is not None) if covered_only else _sum(amounts),
                uncovered=[r["provider"] for r in selected if any(r[f] is None for f in fields)])
        sfdp = read_sfdp(root, vote, epoch, validator_active_lamports=stake["validator_active_lamports"],
                         estimate=bool(profile.get("estimate_stake_gaps")) and bool(stake["validator_active_lamports"]))
        stake.update(selection=selection, selected_direct_lamports=direct,
                     selected_pool_match_lamports=bonus, removed_external_lamports=removed, sfdp_input=sfdp)
        stake["sfdp"] = calculate_sfdp(epoch, sfdp, removed)
    for epoch, stake in reports.items():
        sfdp = stake["sfdp_input"]
        lag_epoch = sfdp.get("active_target_epoch")
        if sfdp.get("estimated") and lag_epoch not in reports and epoch - 1 in reports:
            # Near the period start the estimate uses the previous epoch's allocation instead.
            lag_epoch = epoch - 1
            sfdp = stake["sfdp_input"] = dict(sfdp, active_target_epoch=lag_epoch)
        if lag_epoch is not None and lag_epoch in reports:
            stake["sfdp"] = calculate_sfdp(epoch, sfdp, stake["removed_external_lamports"],
                                           active_target=reports[lag_epoch]["sfdp"])
        include_match = selection["sfdp"] and selection["providers"] and (selection["direct"] or selection["pool_matching"])
        foundation = stake["sfdp"]["dependent_active_lamports"] if include_match else 0
        # Marinade matching comes after SFDP and does not feed back into it.
        stake["marinade"] = None
        marinade = (marinade_matching(root, profile, stake, epoch, covered_only=covered_only)
                    if selection.get("marinade", False) else 0)
        combined = _sum([stake["removed_external_lamports"],
                         *(0 if covered_only and v is None else v for v in (foundation, marinade))])
        total = stake["validator_active_lamports"]
        if combined is not None and total is not None and combined > total:
            stake["issues"].append("Selected active tranches exceed the validator total")
            combined = None
        stake.update(selected_sfdp_lamports=foundation, selected_marinade_lamports=marinade,
                     combined_active_lamports=combined,
                     combined_active_pct=_ratio(combined, total))
    return reports
