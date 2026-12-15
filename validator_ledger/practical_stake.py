"""Private wallet declarations and four earned-epoch revenue scenarios."""
import json
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction

from .allocation import month_start, utc
from .claims import public_key
from .dashboard_profile import save_json
from .evidence import child
from .investments import integer
from .practical_stake_sources import (PARSE_ERRORS, VoteMissing, bot_observation, bot_units, capture_vault, folder, historical_rank,
                                     holdings_balances, import_public_epoch, jpool_composition,
                                     pool_name, read_capture, stakemap_observation, vault_index)
from .amounts import day, require
from .stake_sources import direction

AMOUNTS = ("validator_active_lamports", "direct_active_lamports", "personal_active_lamports", "bonus_active_lamports")
PERCENTAGES = ("personal_active_pct", "bonus_active_pct")
DEPENDENT_STREAMS = ("inflation", "jito", "leader")


def _rows(root, vote, section):
    directory = folder(root, vote, section)
    return [json.loads(child(directory, path.name).read_bytes()) for path in sorted(directory.glob("*.json"))]


def wallets(root, vote):
    return _rows(root, vote, "wallets")


def save_wallet(root, vote, row):
    address = public_key(row["address"])
    label = row.get("label", "").strip()
    declaration = row.get("ownership_declaration", "").strip()
    require(bool(label and declaration), "Supply a wallet label and historical ownership declaration")
    start = row.get("start_date") or None
    end = row.get("end_date") or None
    if start:
        day(start)
    if end:
        day(end)
    require(not end or not start or start < end, "Owned until must be later than Owned from")
    clean = dict(address=address, label=label, start_date=start, end_date=end,
                 ownership_declaration=declaration, evidence=row.get("evidence", ""))
    save_json(child(folder(root, vote, "wallets"), address + ".json"), clean)
    return clean


def stake_rows(root, vote):
    return _rows(root, vote, "manual")


def _bounds(total, pools, direct, personal, bonus):
    vault = pools.get("Vault")
    if total is not None:
        require(sum(pools.values()) <= total, "Combined pool stake exceeds validator active stake")
    if vault is not None:
        if direct is not None:
            require(direct <= vault, "Active direct tranche exceeds Vault active stake")
        if personal is not None:
            require(personal <= vault, "Personal stake exceeds Vault active stake")
        if direct is not None and personal is not None:
            require(personal <= direct, "Personal stake exceeds the active direct tranche")
        require(max(direct or 0, personal or 0) + (bonus or 0) <= vault,
                "Direct and dependent bonus stake overlap or exceed Vault active stake")


def _percent(value):
    text = str(value).strip()
    require(re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,12})?", text) and Decimal(text) <= 100,
            "Enter a percentage between zero and 100 with up to 12 decimal places")
    return text


def _personal_amount(row, kind, total):
    pct = row.get(kind + "_active_pct")
    if pct is not None and total is not None:
        return round(total * Fraction(pct) / 100)
    return row.get(kind + "_active_lamports")


def save_stake(root, vote, row):
    period = "epoch" if row.get("epoch") is not None else "month"
    require((row.get("epoch") is not None) != bool(row.get("month")), "Select exactly one epoch or calendar month")
    if period == "month":
        month_start(row["month"])
    else:
        integer(row["epoch"])
    clean = {period: row[period]}
    for field in AMOUNTS:
        if row.get(field) is not None:
            clean[field] = integer(row[field])
    for field in PERCENTAGES:
        if row.get(field) is not None:
            require(field.replace("_pct", "_lamports") not in clean, "Enter an amount or a percentage per tranche")
            clean[field] = _percent(row[field])
    pools = {}
    for key, amount in row.get("pools", {}).items():
        name = pool_name(key)
        require(name not in pools, "Duplicate or overlapping pool name")
        pools[name] = integer(amount)
    clean["pools"] = pools
    assume = row.get("assume_target_mix", False)
    require(type(assume) is bool, "Declare the target timing assumption explicitly")
    clean.update(assume_target_mix=assume, evidence=str(row.get("evidence", "")).strip(),
                 notes=str(row.get("notes", "")).strip())
    require(clean["evidence"] or clean["notes"], "Describe the source or assumption for manual stake")
    total = clean.get("validator_active_lamports")
    _bounds(total, pools, clean.get("direct_active_lamports"), _personal_amount(clean, "personal", total),
            _personal_amount(clean, "bonus", total))
    save_json(child(folder(root, vote, "manual"), f"{period}-{row[period]}.json"), clean)
    return clean


def _manual(root, vote, epoch, start, end, issues):
    directory = folder(root, vote, "manual")

    def read(key):
        path = child(directory, key + ".json")
        return json.loads(path.read_bytes()) if path.exists() else {}
    row = read(f"epoch-{epoch}")
    if row:
        return row
    first = start.strftime("%Y-%m")
    last = (end - timedelta(microseconds=1)).strftime("%Y-%m")
    row = read("month-" + first)
    if first != last:
        other = read("month-" + last)
        numeric_fields = (*AMOUNTS, *PERCENTAGES, "pools", "assume_target_mix")
        if (row or other) and (not row or not other or any(row.get(k) != other.get(k) for k in numeric_fields)):
            issues.append("Monthly stake inputs do not cover the full boundary epoch consistently; enter an epoch assumption")
            return {}
        if row and other:
            row = dict(row, evidence=f"{row.get('evidence', '')} | {other.get('evidence', '')}",
                       notes=f"{row.get('notes', '')} | {other.get('notes', '')}")
    return row


def _owner_status(row, start, end):
    first = start.date()
    last = (end - timedelta(microseconds=1)).date()
    lo = day(row["start_date"]) if row.get("start_date") else None
    hi = day(row["end_date"]) if row.get("end_date") else None
    if hi and hi <= first or lo and lo > last:
        return "outside declared period"
    if lo is None or lo > first or hi and hi <= last:
        return "historical coverage unresolved"
    return "operator-declared for the whole epoch"


def _ratio(amount, total):
    if amount is None or not total:
        return None
    value = Fraction(100 * amount, total)
    return str(Decimal(value.numerator) / Decimal(value.denominator))


def _read_sources(bundle, read, vote, epoch, start, end, issues, *, include_holdings):
    sources = bundle.get("sources", {})
    coverage = dict(bundle.get("source_coverage", {}))

    def observation(key, parser, *args):
        if key not in sources:
            if key not in coverage:
                failure = bundle.get("failures", {}).get(key)
                coverage[key] = ("retrieval_failed" if failure and failure.get("http") not in (404, 410)
                                 else "missing_history")
            return None
        try:
            body = read(key)
        except (OSError, ValueError, KeyError):
            coverage[key] = "evidence_unavailable"
            issues.append(key + " archived evidence could not be read or verified")
            return None
        try:
            value = parser(body, *args)
            coverage[key] = "observed"
            return value
        except PARSE_ERRORS as exc:
            coverage[key] = "missing_history" if isinstance(exc, VoteMissing) else "unsupported_schema"
            issues.append(key + " could not substantiate the selected vote, epoch or historical schema")
            return None

    bot = observation("bot", bot_observation, vote)
    jpool = observation("jpool", jpool_composition, vote, epoch) or {}
    stake_map = observation("stakemap", stakemap_observation, vote, epoch)
    balance_day = bundle.get("day")
    balances = None
    if "holdings" not in sources:
        observation("holdings", holdings_balances)
    elif balance_day and start.date() <= day(balance_day) <= (end - timedelta(microseconds=1)).date():
        if include_holdings:
            balances = observation("holdings", holdings_balances)
            day_start = datetime.combine(day(balance_day), time.min, tzinfo=start.tzinfo)
            if balances is not None and (start > day_start or end < day_start + timedelta(days=1)):
                issues.append("Vault holdings overlap an epoch boundary day; the CSV supplies no observation time")
        else:
            coverage["holdings"] = "load_wallet_holdings"
    else:
        coverage["holdings"] = "missing_history"
        issues.append("Vault holdings date falls outside the earning epoch")
    return bot, jpool, stake_map, balances, {"direction": coverage["bot"], "holdings": coverage["holdings"]}


def _wallet_exposure(registered, start, end, bot, balances, bundle, read, vote, issues, vault_coverage):
    rows = []
    configured = Fraction(0)
    coverage = bool(registered) and bot is not None
    for registration in registered:
        address = registration["address"]
        status = _owner_status(registration, start, end)
        weight = bot["amounts"].get(address, Fraction(0)) if bot is not None else None
        directed = weight is not None and weight > 0
        if status == "operator-declared for the whole epoch" and directed:
            configured += weight
        if status == "historical coverage unresolved" and (weight is None or directed):
            coverage = False
        signed = None
        if directed and "direction" in bundle.get("sources", {}):
            source = bundle["sources"]["direction"]
            try:
                slot = direction(read("direction"), source, address, vote)
                if slot <= bundle["epoch"] * 432000 + bundle["offset"]:
                    signed = slot
            except (ValueError, KeyError, IndexError, TypeError, OSError):
                pass  # The archived instruction can belong to a different contributor.
        balance = balances.get(address) if balances is not None else None
        direction_coverage = vault_coverage["direction"] if weight is None else "observed" if directed else "confirmed_absent"
        holdings_coverage = vault_coverage["holdings"] if balances is None else (
            "observed" if balance is not None else "wallet_unlisted")
        rows.append(dict(address=address, label=registration["label"], ownership_status=status,
                         ownership_declaration=registration["ownership_declaration"],
                         ownership_evidence=registration["evidence"],
                         directed_lamports=round(weight) if weight is not None else None,
                         direction_coverage=direction_coverage, holdings_coverage=holdings_coverage,
                         inclusive_vsol_base_units=round(balance) if balance is not None else None,
                         direction_evidence=("finalized instruction and historical bot" if signed is not None else
                                             "historical bot target" if directed else
                                             "unlisted in vote direction" if bot else "unavailable"),
                         instruction_slot=signed))
    if registered and not coverage:
        issues.append("Personal direction or declared historical ownership coverage incomplete")
    return rows, configured if coverage else None


def _vsol_exposure(bot, balances, wallet_rows, configured):
    """Same-epoch inclusive balances for single-target wallets; never reapply leverage."""
    if not bot or balances is None:
        return None, None
    voters = {address for address, weight in bot["amounts"].items() if weight > 0}
    owned = {r["address"] for r in wallet_rows if r["ownership_status"] == "operator-declared for the whole epoch"}

    def amount(group):
        if group.intersection(bot["split_wallets"]) or not group.issubset(balances):
            return None
        return round(sum((balances[address] for address in group), Fraction(0)))
    return amount(voters), amount(voters & owned) if configured is not None else None


def stake_report(root, vote, epoch, start_utc, end_utc, validator_active_lamports=None, selected_pools=(),
                 *, estimate_vault_targets=False, include_holdings=True):
    """One historical epoch. Unknown amounts are None. All active weights are lamports."""
    start = utc(start_utc.isoformat() if isinstance(start_utc, datetime) else start_utc)
    end = utc(end_utc.isoformat() if isinstance(end_utc, datetime) else end_utc)
    require(start < end, "Stake report requires a nonempty earned epoch")
    integer(epoch)
    if validator_active_lamports is not None:
        integer(validator_active_lamports)
    try:
        bundle, read = read_capture(root, vote, epoch)
    except (OSError, ValueError, KeyError, TypeError):
        bundle = {"issues": ["Historical stake capture manifest could not be read or verified"],
                  "source_coverage": {"bot": "evidence_unavailable", "holdings": "evidence_unavailable"}}
        read = None
    issues = list(bundle.get("issues", []))
    capture_issue_count = len(issues)
    manual = _manual(root, vote, epoch, start, end, issues)
    manual_conflict = len(issues) != capture_issue_count
    bot, jpool, stake_map, balances, vault_coverage = _read_sources(
        bundle, read, vote, epoch, start, end, issues, include_holdings=include_holdings)
    observed = dict(jpool)
    pool_basis = dict.fromkeys(jpool, "JPool historical grouping")
    total = validator_active_lamports
    if stake_map:
        total = stake_map["validator_active"]
    vault = stake_map["active_lamports"] if stake_map else None
    activation = {k: (stake_map or {}).get(k) for k in ("activating_lamports", "deactivating_lamports")}
    if any(activation.values()):
        issues.append("StakeMap observed a Vault activation or deactivation in progress; the active group is pool-wide")
    if vault is not None:
        observed["Vault"] = vault
        pool_basis["Vault"] = "StakeMap historical active pool stake"
    elif bot:
        observed["Vault"] = bot["vault_active"]
        pool_basis["Vault"] = "Vault bot existing active pool stake"
    pools = dict(observed)
    manual_names = set()
    for label, amount in manual.get("pools", {}).items():
        name = pool_name(label)
        if name in manual_names:
            pools.pop(name, None)
            pool_basis.pop(name, None)
            issues.append("Overlapping historical pool aliases require one corrected total")
        else:
            pools[name] = amount
            pool_basis[name] = "manual historical assumption"
        manual_names.add(name)
    total = manual.get("validator_active_lamports", total)
    if validator_active_lamports is not None and total != validator_active_lamports:
        issues.append("Selected validator active stake differs from the financial provider")
    wallet_rows, configured = _wallet_exposure(wallets(root, vote), start, end, bot, balances,
                                                bundle, read, vote, issues, vault_coverage)
    all_vsol, personal_vsol = _vsol_exposure(bot, balances, wallet_rows, configured)
    total_directed = bot["total"] if bot else None
    direct = manual.get("direct_active_lamports")
    vault = pools.get("Vault")
    direct_basis = "manual historical active direct tranche" if direct is not None else "unavailable"
    local_estimate = manual.get("assume_target_mix")
    manual_personal = "personal_active_pct" in manual or "personal_active_lamports" in manual
    period_fallback = (estimate_vault_targets and configured is not None
                       and not (local_estimate or manual_personal or manual_conflict))
    period_estimated = False
    if direct is None and (local_estimate or period_fallback) and bot and vault is not None and bot["total_target"]:
        period_estimated = period_fallback
        direct = round(total_directed * min(vault, bot["total_target"]) / bot["total_target"])
        direct_basis = "modeled active direct tranche from historical target mix and actual Vault active stake"
    personal = _personal_amount(manual, "personal", total)
    personal_basis = "manual historical active stake assumption" if personal is not None else "unavailable"
    if personal is None and direct is not None and configured is not None:
        if total_directed:
            personal = round(direct * configured / total_directed)
        elif direct == 0:
            personal = 0
        if personal is not None:
            personal_basis = "personal share of the historical directed target × active direct tranche"
            if period_estimated:
                personal_basis += " using the reporting-period Vault target estimate"
    rank = {}
    award = None
    if bot and configured is not None:
        try:
            rank = historical_rank(bot["targets"], vote, round(configured))
        except (ValueError, KeyError, TypeError):
            issues.append("Historical fixed leaders rule or complete cohort unavailable for this epoch")
            # The maximum loss of an explicitly zero award is zero. Removing zero
            # direction likewise cannot change a target with every other input fixed.
            award = bot["targets"][vote]["targetStake"].get("bucketDirectedStake")
            try:
                award = bot_units(award)
            except (TypeError, ValueError):
                award = None
            if award is not None and (award == 0 or configured == 0):
                rank = dict(bonus_target=award, dependent_target=0,
                            rule="No observed award or no registered directed weight to remove; rank unavailable")
    bonus = _personal_amount(manual, "bonus", total)
    bonus_basis = "manual separate dependent active bonus assumption" if bonus is not None else "unavailable"
    dependent = rank.get("dependent_target")
    manual_bonus = "bonus_active_lamports" in manual or "bonus_active_pct" in manual
    if estimate_vault_targets and not (manual_bonus or manual_conflict) and dependent is not None and vault is not None:
        # A visible transition is stronger evidence than the matched-target assumption.
        if not any(activation.values()) and bot["total_target"] and total_directed + rank["bonus_target"] <= bot["total_target"] + 1:
            modeled = round(Fraction(dependent * min(vault, bot["total_target"]), bot["total_target"]))
            capacity = vault - max(personal or 0, direct or 0)
            if capacity >= 0 and modeled <= capacity + 1:
                bonus = min(modeled, capacity)
                bonus_basis = "reporting-period estimate from the historical top-100 award and active Vault total"
    if rank.get("dependent_target") == 0 and local_estimate and bonus is None:
        bonus = 0
        bonus_basis = "zero incremental target with explicitly assumed matched activation"
    if bonus is not None and rank.get("dependent_target") is not None and bonus > rank["dependent_target"]:
        issues.append("Manual dependent active bonus exceeds this run's incremental target; earlier activation needs support")
        if local_estimate:
            bonus = None
    if personal is None and (wallet_rows or manual):
        issues.append("Effective personal direct delegation unresolved; targets can take several epochs to activate")
    if bonus is None and (wallet_rows or manual):
        issues.append("Separate dependent active bonus unestablished; a ranking change supplies only a target")
    if vault is None and (personal is not None or bonus is not None):
        issues.append("Missing actual Vault active stake to bound the personal or bonus estimate")
        personal = bonus = None
    if direct is not None and vault is not None and direct > vault:
        personal = None
        issues.append("Active direct tranche exceeds Vault active delegation")
    if personal is not None and (personal > vault or direct is not None and personal > direct):
        personal = None
        issues.append("Personal estimate exceeds the applicable Vault active tranche")
    if bonus is not None and vault is not None and bonus + max(personal or 0, direct or 0) > vault:
        if period_estimated and bonus <= vault:
            personal = direct = None
            personal_basis = direct_basis = "unavailable"
            issues.append("The Vault target estimate overlaps the separate active bonus assumption")
        else:
            bonus = None
            issues.append("Separate dependent bonus would overlap or exceed active Vault delegation")
    names = [pool_name(n) for n in selected_pools]
    require(len(names) == len(set(names)), "Each selected pool may be excluded only once")
    excluded = None
    if names and all(n in pools for n in names):
        if len({pool_basis[n] for n in names}) > 1:
            issues.append("Selected groups come from different classifications; document disjoint amounts in one manual row")
        else:
            excluded = sum(pools[n] for n in names)
    elif names:
        issues.append("Selected pool composition missing for this epoch; an unlisted pool is unknown")
    if total is not None and vault is not None and vault > total:
        personal = bonus = None
        issues.append("Vault active stake exceeds the chosen validator denominator")
    if excluded is not None and total is not None and excluded > total:
        excluded = None
        issues.append("Excluded pool totals exceed validator active stake")
    if bot and configured is not None and rank.get("dependent_target") is None:
        issues.append("Dependent bonus target unresolved under the observed historical rules")
    evidence = {"capture_manifest": bundle.get("manifest"), "sources": bundle.get("sources", {}),
                "failed_retrievals": bundle.get("failures", {}), "rejected_sources": bundle.get("rejected_sources", {}),
                "previous_manifest": bundle.get("previous_manifest"),
                "manual": manual, "manual_conflict": manual_conflict,
                "ownership_basis": "local declarations; current control and beneficial ownership unverified"}
    return dict(epoch=epoch, validator_active_lamports=total, pools=pools, pool_basis=pool_basis,
                vault_active_lamports=vault, wallets=wallet_rows, holdings_date=bundle.get("day"),
                vault_coverage=vault_coverage,
                observed_pools=observed, bot_existing_active_lamports=bot["vault_active"] if bot else None,
                target_slot=epoch*432000 + bundle["offset"] if bot else None, vault_transition=activation,
                total_directed_lamports=round(total_directed) if total_directed is not None else None,
                personal_directed_lamports=round(configured) if configured is not None else None,
                directed_wallet_holdings_vsol_base_units=all_vsol, personal_wallet_holdings_vsol_base_units=personal_vsol,
                holdings_basis="Dated inclusive vSOL holdings for wallets directing only to this vote; bot weights are SOL-equivalent targets",
                timing_basis="One historical allocation snapshot; within-epoch changes and activation may differ",
                personal_directed_pct=_ratio(configured, total_directed), direct_active_lamports=direct,
                direct_basis=direct_basis, personal_active_lamports=personal, personal_basis=personal_basis,
                period_target_estimate=period_estimated and personal is not None,
                personal_active_pct=_ratio(personal, total), bonus_active_lamports=bonus, bonus_basis=bonus_basis,
                selected_pools=names, excluded_pool_lamports=excluded,
                rank=rank.get("rank"), rank_without=rank.get("rank_without"),
                dependent_target=rank.get("dependent_target"), published_bonus_target=rank.get("bonus_target", award),
                ranking=rank, evidence=evidence, issues=issues)


def scenario_amounts(amounts, report, mode):
    """Deduct each selected share once from each covered earning stream, in integer lamports."""
    require(mode in ("A", "B", "C", "D", "E"), "Unknown stake scenario")
    result = dict(amounts)
    if mode == "A":
        return result
    total = report["validator_active_lamports"]
    weight = report["personal_active_lamports"] if mode in ("B", "C") else report["excluded_pool_lamports"]
    if mode == "E":
        weight = report["combined_active_lamports"]
    if mode == "C":
        bonus = report["bonus_active_lamports"]
        weight = weight + bonus if weight is not None and bonus is not None else None
    if mode in ("B", "C") and report.get("scenarios"):
        # Combined reports cover every selected provider, not only the Vault tranche above.
        weight = report["scenarios"][mode]["lamports"]
    known = bool(total) and weight is not None and 0 <= weight <= total
    for key in DEPENDENT_STREAMS:
        amount = amounts.get(key)
        if amount is None:
            continue
        # Provider leader income is gross of its separately reported sharing. Its retained
        # portion is the earning capacity being removed. Unknown sharing is disclosed by
        # the historical report and leaves the gross-before-sharing estimate in place.
        retained = amount - (amounts.get("shared") or 0) if key == "leader" else amount
        if retained < 0:
            result[key] = None
        elif retained:
            result[key] = amount - round(Fraction(retained * weight, total)) if known else None
    return result
