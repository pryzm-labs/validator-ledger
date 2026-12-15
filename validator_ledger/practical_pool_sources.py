"""Read-only wallet observations and separately selected historical validator allocations."""
import json
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from . import practical_jpool as jpool
from .capture import _NoRedirect
from .claims import public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .investments import integer, unique
from .practical_stake_sources import folder, freeze
from .amounts import require
from .stake_sources import decode


def _units(value, *, provider_estimate=False):
    require(type(value) in (str, Decimal, int), "Expected decimal asset quantity")
    amount = Decimal(value)
    require(amount.is_finite() and 0 <= amount < 2**64, "Invalid asset quantity")
    units = amount * 10**9
    require(provider_estimate or units == units.to_integral_value(), "Sub-base-unit quantity")
    return int(units)


def _cls(data, vote, wallet):
    require(data.get("success") is True or data.get("status") == "success", "CLS unavailable")
    stakes = data["stakes"]
    if stakes == []:
        stakes = {}
    require(isinstance(stakes, dict), "Unknown CLS target format")
    amounts = {public_key(key): _units(amount) for key, amount in stakes.items()}
    return {"direct_target_lamports": amounts.get(vote, 0)}


def _portfolio(data, vote, wallet):
    return {"portfolio_jsol_base_units": integer(data["total"][wallet])}


def _manual(data, vote, wallet):
    require(isinstance(data, list), "Expected manual position list")
    selected = 0
    reserved = 0
    for row in unique(data, "id").values():
        require(row["wallet"] == wallet, "Manual wallet mismatch")
        if row.get("voteId") is not None:
            public_key(row["voteId"])
        else:
            require(row.get("strategyId") is not None, "Missing manual destination")
        value = row["availableAmount"]
        require(type(value) is int or (type(value) is str and value.isascii() and value.isdecimal()),
                "Expected JSOL base units")
        units = integer(int(value))
        reserved += units
        if row.get("voteId") == vote:
            selected += units
    return {"manual_jsol_base_units": selected, "reserved_jsol_base_units": reserved}


def _binding(data, vote, wallet):
    if data is None:  # The public portfolio uses JSON null for an unbound wallet.
        return {"binding_matches_vote": False}
    require(data["wallet"] == wallet, "Binding wallet mismatch")
    if data["voteId"] is None:
        require(data.get("strategyId") is not None, "Unrecognized binding destination")
        return {"binding_matches_vote": False}
    return {"binding_matches_vote": public_key(data["voteId"]) == vote}


def _pool_nav(data, vote, wallet):
    require(data["poolMint"] == "7Q2afV64in6N6SeZsAAB81TJzwDoD6zpqmHkzi9Dcavn"
            and data["connectionLost"] is False, "Unverified JSOL pool NAV")
    supply = integer(data["poolTokenSupply"])
    require(supply > 0, "Missing JSOL supply")
    return {"jsol_supply_base_units": supply, "nav_total_lamports": integer(data["totalLamports"])}


def _allocation(data, vote, wallet):
    require(data["validator"]["vote_account"] == vote, "Allocation vote mismatch")
    return {"allocation_epoch": integer(data["epoch"]),
            "pool_active_lamports": integer(data["stake"]["active"])}


def _definity_position(data, vote, wallet):
    require(data["wallet"] == wallet and isinstance(data["positions"], list), "Wallet response mismatch")
    for row in data["positions"]:
        public_key(row["vote"])
    position = unique(data["positions"], "vote").get(vote)
    if position is None:
        return {"direct_exposure_lamports": 0}
    return {name: _units(position[key], provider_estimate=True) for name, key in (
        ("direct_exposure_lamports", "directedValueSol"), ("direct_definsol_base_units", "directedDefinsol"),
        ("matched_planned_lamports", "matchedPlannedSol"), ("matched_deployed_lamports", "matchedDeployedSol"),
        ("pending_match_lamports", "pendingMatchSol"))
        if position.get(key) is not None}


def _optimizer(data, vote, wallet):
    require(data["stale"] is False and data["source"] == "live", "Optimizer is stale")
    row = unique(data["validators"], "vote").get(vote)
    require(row is not None and row["stale"] is False, "Missing current validator")
    return {"optimizer_epoch": integer(data["epoch"]), "pool_reported_lamports": _units(row["totalSol"]),
            "pool_directed_lamports": _units(row["directedSol"]), "pool_curve_lamports": _units(row["curveSol"])}


# Addresses have already passed canonical base58 validation. GET is hard-coded and redirects disabled.
SOURCES = {
    "SolBlaze": [("CLS targets", "https://stake.solblaze.org/api/v1/cls_user_target?address={wallet}", _cls)],
    "JPool": [("JSOL portfolio", "https://api.hc.jpool.one/balance/jsol-balances-detailed?wallets={wallet}", _portfolio),
              ("manual positions", "https://api2.jpool.one/direct-stake/find?wallet={wallet}", _manual),
              ("wallet binding", "https://api2.jpool.one/direct-stake/wallet-binding/{wallet}", _binding),
              ("pool NAV", "https://api2.jpool.one/pool-info", _pool_nav),
              ("pool allocation", "https://api.jpool.one/allocation/epochs/latest/delegations/{vote}", _allocation)],
    "Definity": [("direct position", "https://definity.finance/api/direct-stake/balance?wallet={wallet}", _definity_position),
                 ("optimizer", "https://definity.finance/api/validator-metrics", _optimizer)]
}


def _read(url):
    request = Request(url, headers={"User-Agent": "Validator-Ledger-public-history/1", "Accept": "*/*"})
    try:
        response = build_opener(_NoRedirect).open(request, timeout=12)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read(4_000_001)
        require(len(body) <= 4_000_000, "Pool response too large")
        return response.status, body


LABELS = {
    "manual_jsol_base_units": "manually assigned JSOL", "direct_jsol_base_units": "total directed JSOL",
    "direct_target_lamports": "CLS target SOL", "portfolio_jsol_base_units": "whole portfolio JSOL",
    "pool_active_lamports": "whole-pool active SOL", "direct_exposure_lamports": "directed SOL value",
    "direct_definsol_base_units": "directed definSOL", "matched_planned_lamports": "planned matching SOL",
    "matched_deployed_lamports": "provider-reported deployed matching SOL",
    "pending_match_lamports": "pending matching SOL", "pool_reported_lamports": "whole-pool SOL",
    "pool_directed_lamports": "pool-wide directed SOL",
    "pool_curve_lamports": "independent curve SOL"
}


def capture_current(root, vote, provider, wallet):
    public_key(vote)
    public_key(wallet)
    provider = next((name for name in SOURCES if name.casefold() == str(provider).casefold()), None)
    require(provider is not None, "Unsupported current provider")
    raw = folder(root, vote, "raw")
    now = datetime.now(timezone.utc).isoformat()
    sources, facts, issues = {}, {}, []
    for label, template, parse in SOURCES[provider]:
        url = template.format(vote=vote, wallet=wallet)
        record = {"method": "GET", "url": url, "utc": datetime.now(timezone.utc).isoformat(), "http": None}
        try:
            if label == "pool allocation":
                status, body = jpool.public_requests.read(url, _read)
            else:
                status, body = _read(url)
            record["http"] = status
        except jpool.Deferred as exc:
            issues.append("pool allocation paused: " + str(exc))
        except (OSError, HTTPException, ValueError):
            issues.append(label + " retrieval failed")
        else:
            record = freeze(raw, body, record)
            if status != 200:
                issues.append(f"{label} HTTP {status}")
            else:
                try:
                    parsed = parse(decode(body), vote, wallet)
                    require(bool(parsed), "No supported observation fields")
                    facts.update(parsed)
                except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                    issues.append(label + " unavailable or unsupported response")
        sources[label] = record
    if provider == "JPool" and {"portfolio_jsol_base_units", "reserved_jsol_base_units", "binding_matches_vote"} <= facts.keys():
        residual = facts["portfolio_jsol_base_units"] - facts["reserved_jsol_base_units"]
        if residual >= 0:
            facts["direct_jsol_base_units"] = (facts["manual_jsol_base_units"]
                                               + (residual if facts["binding_matches_vote"] else 0))
            if "jsol_supply_base_units" in facts:
                facts["direct_exposure_lamports"] = (facts["direct_jsol_base_units"] * facts["nav_total_lamports"]
                                                    // facts["jsol_supply_base_units"])
        else:
            issues.append("manual assignments exceed the indexed portfolio")
    coverage = "current only" if not issues else ("partial current coverage" if facts else "unavailable")
    amounts = [f"{label} {Decimal(facts[key]) / 10**9:f}" for key, label in LABELS.items() if key in facts]
    amounts.extend(f"{key.split('_')[0]} epoch {value}" for key, value in facts.items() if key.endswith("_epoch"))
    summary = dict(provider=provider, observed_at=now, coverage=coverage, detail=" · ".join(amounts + issues))
    envelope = dict(summary=summary, wallet=wallet, vote=vote, facts=facts, sources=sources)
    pin = freeze(folder(root, vote, "current-observations"),
                 json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]
    return dict(summary, evidence=pin)


def _observation_envelopes(root, vote):
    directory = folder(root, vote, "current-observations")
    for path in directory.iterdir():
        if len(path.name) != 64:
            continue
        envelope = json.loads(checked_blob(directory, None, path.name))
        require(envelope["vote"] == vote, "Observation belongs to another validator")
        yield path.name, envelope


def checked_wallet_providers(root, vote, *, pool_since=None):
    """Use recent checks for directed pools and any saved check for Native."""
    return {(r["wallet"], r["summary"]["provider"]) for _, r in _observation_envelopes(root, vote)
            if pool_since is None or r["summary"]["provider"] not in SOURCES
            or datetime.fromisoformat(r["summary"]["observed_at"]) >= pool_since}


def current_observations(root, vote, *, confidential=False):
    observations = []
    for pin, envelope in _observation_envelopes(root, vote):
        item = dict(envelope["summary"], evidence=pin)
        if confidential:
            for source in envelope["sources"].values():
                if "sha256" in source:
                    checked_blob(folder(root, vote, "raw"), None, source["sha256"])
            item.update({key: envelope[key] for key in ("wallet", "vote", "facts", "sources")})
        observations.append(item)
    return sorted(observations, key=lambda row: row["observed_at"], reverse=True)


def latest_directed_wallet_amounts(root, vote, addresses):
    """Return the most recent usable saved target/value for each tracked wallet and pool."""
    fields = {"SolBlaze": "direct_target_lamports", "Definity": "direct_exposure_lamports"}
    latest = {}
    if not addresses:
        return []
    for _, envelope in _observation_envelopes(root, vote):
        wallet = envelope["wallet"]
        provider = envelope["summary"]["provider"]
        if wallet not in addresses or provider not in fields:
            continue
        amount = envelope["facts"].get(fields[provider])
        if amount is None:
            continue
        observed_at = envelope["summary"]["observed_at"]
        key = (wallet, provider)
        if key not in latest or observed_at > latest[key]["observed_at"]:
            latest[key] = dict(wallet=wallet, provider=provider, lamports=amount, observed_at=observed_at)
    return [latest[key] for key in sorted(latest)]


UNRECOGNIZED_ALLOCATION = "Unrecognized historical allocation response"
HTML_ALLOCATION = "JPool returned HTML instead of allocation data"
CHALLENGED_ALLOCATION = jpool.CHALLENGE
MISSING_RANGE_ALLOCATION = "JPool range returned no allocation for this epoch"
INVALID_ALLOCATION_DETAILS = (UNRECOGNIZED_ALLOCATION, HTML_ALLOCATION, CHALLENGED_ALLOCATION)


def _allocation_response_error(body):
    head = body[:4096].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html")):
        if jpool.challenged(body):
            return CHALLENGED_ALLOCATION
        return HTML_ALLOCATION
    return UNRECOGNIZED_ALLOCATION


def _save_jpool_epoch(root, vote, raw, summary, source):
    receipt = dict(vote=vote, summary=summary, source=source)
    pin = freeze(raw, json.dumps(receipt, sort_keys=True).encode(), {})["sha256"]
    directory = folder(root, vote, "jpool-allocation")
    # Keep the last valid historical selection after a failed refresh.
    suffix = ".json" if summary["coverage"] == "validator only" else ".failed.json"
    save_json(child(directory, str(summary["epoch"]) + suffix), {"evidence": pin})
    return dict(summary, evidence=pin)


def capture_jpool_range(root, vote, epochs):
    """Find published epochs before asking the detailed endpoint for each one."""
    public_key(vote)
    first, last = integer(epochs[0]), integer(epochs[-1])
    raw = folder(root, vote, "raw")
    url = (f"https://api.jpool.one/allocation/validators/{vote}/delegations"
           f"?from={first}&to={last}&limit={last - first + 1}")
    source = dict(utc=datetime.now(timezone.utc).isoformat(), method="GET", url=url, http=None)
    try:
        status, body = jpool.public_requests.read(url, _read)
    except jpool.Deferred as exc:
        return set(), str(exc)
    except (OSError, HTTPException, ValueError):
        freeze(raw, json.dumps(source, sort_keys=True).encode(), {})
        return set(), "JPool historical allocation range request failed"
    source = freeze(raw, body, dict(source, http=status))
    freeze(raw, json.dumps(source, sort_keys=True).encode(), {})
    if jpool.challenged(body):
        return set(), jpool.CHALLENGE
    if status == 429:
        return set(), jpool.RATE_LIMIT
    if status != 200:
        return set(), f"JPool historical allocation range unavailable (HTTP {status})"
    try:
        rows = decode(body)
        require(isinstance(rows, list), "Expected a historical allocation list")
        published = set()
        for epoch, row in unique(rows, "epoch").items():
            require(first <= integer(epoch) <= last and row["validator"]["vote_account"] == vote,
                    "Allocation does not match the requested range and validator")
            published.add(epoch)
    except (TypeError, KeyError, ValueError, AttributeError):
        return set(), _allocation_response_error(body)
    for epoch in set(epochs) - published:
        summary = dict(epoch=epoch, coverage="unavailable", detail=MISSING_RANGE_ALLOCATION)
        _save_jpool_epoch(root, vote, raw, summary, source)
    return published, ""


def capture_jpool_epoch(root, vote, epoch):
    """Select a dated validator-wide allocation. Retain all attempts including errors."""
    public_key(vote)
    integer(epoch)
    raw = folder(root, vote, "raw")
    url = f"https://api.jpool.one/allocation/epochs/{epoch}/delegations/{vote}"
    source = dict(utc=datetime.now(timezone.utc).isoformat(), method="GET", url=url, http=None)
    summary = dict(epoch=epoch, coverage="unavailable", detail="Historical allocation retrieval failed")
    try:
        status, body = jpool.public_requests.read(url, _read)
    except jpool.Deferred as exc:
        return dict(summary, detail=str(exc), deferred=True)
    except (OSError, HTTPException, ValueError):
        pass
    else:
        source = freeze(raw, body, dict(source, http=status))
        response_detail = _allocation_response_error(body)
        if response_detail == CHALLENGED_ALLOCATION:
            summary["detail"] = response_detail
        elif status == 429:
            summary["detail"] = jpool.RATE_LIMIT
        elif status != 200:
            summary["detail"] = f"Historical allocation unavailable (HTTP {status})"
        else:
            try:
                data = decode(body)
                facts = _allocation(data, vote, None)
                require(facts["allocation_epoch"] == epoch, "Allocation epoch mismatch")
                buckets = {k: {"target_lamports": integer(v["target"]), "actual_lamports": integer(v["actual"])}
                           for k, v in unique(data.get("allocations") or [], "bucket").items()}
                summary.update(pool_active_lamports=facts["pool_active_lamports"],
                               pool_target_lamports=integer(data["stake"]["target"]), allocations=buckets,
                               coverage="validator only", detail="Whole-pool values; wallet direction unavailable")
            except (TypeError, KeyError, ValueError, AttributeError):
                summary["detail"] = response_detail
    return _save_jpool_epoch(root, vote, raw, summary, source)


def jpool_epoch_observation(root, vote, epoch):
    directory = folder(root, vote, "jpool-allocation")
    selection = child(directory, str(integer(epoch)) + ".json")
    if not selection.exists():
        selection = child(directory, str(epoch) + ".failed.json")
        if not selection.exists():
            return {}
    pin = json.loads(selection.read_bytes())["evidence"]
    raw = folder(root, vote, "raw")
    envelope = json.loads(checked_blob(raw, None, pin))
    summary = envelope["summary"]
    if "sha256" in envelope["source"]:
        body = checked_blob(raw, None, envelope["source"]["sha256"])
        if summary["coverage"] == "unavailable":
            response_detail = _allocation_response_error(body)
            if response_detail == CHALLENGED_ALLOCATION or summary.get("detail") == UNRECOGNIZED_ALLOCATION:
                summary["detail"] = response_detail
    require(envelope["vote"] == vote and summary["epoch"] == epoch, "Wrong allocation selection")
    return dict(summary, evidence=pin)


def has_jpool_capture(root, vote, epoch):
    directory = folder(root, vote, "jpool-allocation")
    key = str(integer(epoch))
    if child(directory, key + ".json").is_file():
        return True
    if not child(directory, key + ".failed.json").is_file():
        return False
    return jpool_epoch_observation(root, vote, epoch).get("detail") not in {
        CHALLENGED_ALLOCATION, jpool.RATE_LIMIT, "Historical allocation unavailable (HTTP 429)",
    }
