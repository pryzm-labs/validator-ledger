"""Discover public Multiply candidates; only a dated local selection includes a position."""
import fcntl
import json
import os
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.parse import urlencode

from .allocation import utc
from .claims import public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .practical_kamino_sources import PROVIDER_MINTS
from .practical_pool_sources import _read
from .practical_stake import _percent, wallets
from .practical_stake_sources import bot_units, folder, freeze
from .amounts import day, require
from .stake_sources import WSOL

API = "https://api.kamino.finance"
BY_MINT = {mint: name for name, mint in PROVIDER_MINTS.items()}
DATA_ERRORS = (ValueError, KeyError, TypeError, AttributeError)


def _pairs(data):
    pairs = {}
    for row in data["multiplyPairs"]:
        if row.get("collateralMint") in BY_MINT and row.get("debtMint") == WSOL:
            pair = (public_key(row["collateralReserve"]), public_key(row["borrowReserve"]))
            market = pairs.setdefault(public_key(row["lendingMarket"]), {})
            provider = BY_MINT[row["collateralMint"]]
            require(market.get(pair, provider) == provider, "Conflicting Multiply pair")
            market[pair] = provider
    return pairs


def _live(data, market, wallet, pairs):
    require(isinstance(data, list), "Unsupported wallet obligation list")
    current, present = {}, set()
    for row in data:
        obligation, state = public_key(row["obligationAddress"]), row["state"]
        require(state["owner"] == wallet and state["lendingMarket"] == market, "Obligation owner or market mismatch")
        require(obligation not in present, "Duplicate current obligation")
        present.add(obligation)
        if bot_units(state["tag"]) != 1:
            continue
        deposits = {public_key(r["depositReserve"]) for r in state["deposits"] if bot_units(r["depositedAmount"])}
        borrows = {public_key(r["borrowReserve"]) for r in state["borrows"] if bot_units(r["borrowedAmountSf"])}
        if len(deposits) == len(borrows) == 1:
            provider = pairs.get((next(iter(deposits)), next(iter(borrows))))
            if provider:
                current[obligation] = dict(market=market, wallet=wallet, obligation=obligation, provider=provider,
                                           status="Currently listed Multiply")
    return current, present


def _historical(events, wallet):
    groups = {}
    for row in events:
        if row["kind"] != "obligation" or row["obligationType"] != "Multiply":
            continue
        key = (public_key(row["market"]), public_key(row["obligation"]))
        action = row["transactionDisplayName"]
        if action in ("deposit", "withdraw", "repay", "borrow"):
            group = groups.setdefault(key, {"deposits": set(), "borrows": set(), "times": []})
            field = "deposits" if action in ("deposit", "withdraw") else "borrows"
            group[field].add(public_key(row["liquidityTokenMint"]))
            group["times"].append(utc(row["createdOn"]).isoformat())
    rows = {}
    for (market, obligation), group in groups.items():
        if len(group["deposits"]) == 1 and group["borrows"] == {WSOL}:
            provider = BY_MINT.get(next(iter(group["deposits"])))
            if provider:
                rows[obligation] = dict(market=market, obligation=obligation, wallet=wallet, provider=provider,
                                        first_event_at=min(group["times"]), last_event_at=max(group["times"]),
                                        status="Indexed historical Multiply activity")
    return rows


def _pin(raw, data):
    return freeze(raw, json.dumps(data, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]


def _load(raw, path):
    return json.loads(checked_blob(raw, None, json.loads(path.read_bytes())["evidence"]))


def discover_positions(root, vote, wallet):
    public_key(wallet)
    require(any(w["address"] == wallet for w in wallets(root, vote)), "Register the wallet before discovery")
    raw = folder(root, vote, "raw")
    sources, issues = {}, []

    def get(label, path):
        url = API + path
        record = dict(url=url, method="GET", http=None, utc=datetime.now(timezone.utc).isoformat())
        sources[label] = record
        status, body = _read(url)
        sources[label] = freeze(raw, body, dict(record, http=status))
        require(status == 200, "Kamino discovery retrieval failed")
        return json.loads(body)

    errors = DATA_ERRORS + (OSError, HTTPException)
    current, markets_present = {}, {}
    try:
        pairs = _pairs(get("Multiply pairs", "/markets/multiply-pairs"))
    except errors:
        pairs = {}
        issues.append("Current Multiply pair registry unavailable")
    for market, reserves in pairs.items():
        try:
            listing = get(market, f"/kamino-market/{market}/users/{wallet}/obligations")
            found, markets_present[market] = _live(listing, market, wallet, reserves)
            current.update(found)
        except errors:
            issues.append("Current wallet listing unavailable for " + market)
    events, tokens = [], set()
    params = dict(limit=500, latestPosition="false")
    try:
        for page in range(1, 5):
            route = f"/v3/kamino-market/users/{wallet}/transaction-history?" + urlencode(params)
            data = get(f"Wallet events page {page}", route)
            require(isinstance(data["transactions"], list), "Malformed wallet transaction list")
            events.extend(data["transactions"])
            token = data.get("paginationToken")
            if not token:
                break
            require(isinstance(token, str) and token not in tokens, "Ambiguous wallet transaction cursor")
            tokens.add(token)
            params["paginationToken"] = token
        else:
            issues.append("Historical wallet discovery reached four pages; earlier activity may be missing")
    except errors:
        issues.append("Historical wallet event retrieval incomplete")
    try:
        found = _historical(events, wallet)
    except DATA_ERRORS:
        found = {}
        issues.append("Unsupported historical wallet event schema")
    for key, row in list(found.items()):
        if key in current:
            if row["provider"] != current[key]["provider"] or row["market"] != current[key]["market"]:
                issues.append("Conflicting current and historical Multiply identity omitted")
                del found[key], current[key]
        elif row["market"] in markets_present and key not in markets_present[row["market"]]:
            row["status"] = "Historical Multiply activity; absent from current market listing"
    for key, row in current.items():
        found[key] = dict(found.get(key, {}), **row)
    result = dict(vote=vote, wallet=wallet, candidates=list(found.values()), sources=sources, issues=issues,
                  observed_at=datetime.now(timezone.utc).isoformat())
    pin = _pin(raw, result)
    directory = folder(root, vote, "kamino-discovery")
    save_json(child(directory, pin + ".json"), {"evidence": pin})
    coverage = f"{len(found)} supported Multiply {'candidate' if len(found) == 1 else 'candidates'}. "
    coverage += " · ".join(issues) if issues else "Current pair markets and indexed historical events checked."
    return dict(result, candidates=[dict(r, evidence=pin) for r in found.values()], evidence=pin, coverage=coverage, detail=coverage)


def discovery_index(root, vote):
    selected, latest = {}, {}
    raw = folder(root, vote, "raw")
    directory = folder(root, vote, "kamino-discovery")
    for path in directory.glob("*.json"):
        pin = json.loads(child(directory, path.name).read_bytes())["evidence"]
        require(pin == path.stem, "Discovery evidence reference mismatch")
        capture = json.loads(checked_blob(raw, None, pin))
        require(capture["vote"] == vote, "Discovery belongs to another validator")
        when, wallet = capture["observed_at"], capture["wallet"]
        latest[wallet] = max(when, latest.get(wallet, ""))
        for row in capture["candidates"]:
            key = row["obligation"]
            if key not in selected or selected[key]["observed_at"] < when:
                selected[key] = dict(row, evidence=path.stem, observed_at=when)
    for row in selected.values():
        if row["observed_at"] < latest[row["wallet"]]:
            row["status"] = "Previously observed Multiply; latest discovery did not confirm current state"
    return sorted(selected.values(), key=lambda r: (r["provider"], r["obligation"])), latest


def candidates(root, vote):
    return discovery_index(root, vote)[0]


def _ownership(allocation, owner):
    lo, hi = allocation["start_date"], allocation["end_date"]
    start = max(lo, owner["start_date"]) if owner and owner.get("start_date") else None
    end = min(filter(None, (hi, (owner or {}).get("end_date"))), default=None)
    overlap = bool(start and (end is None or start < end))
    return dict(ownership_covered=overlap and lo == start and hi == end, ownership_overlap=overlap,
                effective_start_date=start if overlap else None, effective_end_date=end if overlap else None)


def positions(root, vote):
    owners = {w["address"]: w for w in wallets(root, vote)}
    raw, directory = folder(root, vote, "raw"), folder(root, vote, "kamino-positions")
    rows = []
    for path in sorted(directory.glob("*.json")):
        row = _load(raw, child(directory, path.name))
        require(row["vote"] == vote and row["obligation"] == path.stem, "Position selection scope mismatch")
        row["allocations"] = [dict(a, **_ownership(a, owners.get(row["wallet"]))) for a in row["allocations"]]
        rows.append(row)
    return rows


def save_position(root, vote, row, *, include=False):
    identity = {k: public_key(row[k]) for k in ("wallet", "market", "obligation")}
    identity["provider"] = row["provider"]
    require(identity["provider"] in PROVIDER_MINTS, "Choose a supported Multiply collateral provider")
    owner = next((w for w in wallets(root, vote) if w["address"] == identity["wallet"]), None)
    require(owner and owner.get("start_date"), "Register a wallet with dated ownership")
    if include:
        start, end = owner["start_date"], owner.get("end_date")
    else:
        start = day(row.get("start_date") or owner["start_date"]).isoformat()
        end = row.get("end_date") or owner.get("end_date")
    require(not end or start < day(end).isoformat(), "Allocation end is exclusive and must follow its start")
    match = next((p for p in candidates(root, vote) if p["obligation"] == identity["obligation"]), None)
    require(not include or match, "Find the wallet's Multiply position before including it")
    require(not match or all(match[k] == v for k, v in identity.items()), "Discovered position identity conflict")
    basis = "Operator-selected discovered Multiply" if match else "Operator-declared historical Multiply"
    source = basis if include else row.get("evidence", "").strip() or basis
    share = "100" if include else _percent(row.get("allocation_pct") or "100")
    allocation = dict(start_date=start, end_date=end, allocation_pct=share, evidence=source, selection_basis=basis,
                      discovery_evidence=match["evidence"] if match else None, recorded_at=datetime.now(timezone.utc).isoformat())
    require(_ownership(allocation, owner)["ownership_covered"], "Allocation must fit within declared ownership dates")
    directory, raw = folder(root, vote, "kamino-positions"), folder(root, vote, "raw")
    path = child(directory, identity["obligation"] + ".json")
    fd = os.open(child(directory, "selection.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        position = _load(raw, path) if path.exists() else dict(vote=vote, allocations=[], **identity)
        require(position["vote"] == vote and all(position[k] == v for k, v in identity.items()),
                "Obligation already selected for another wallet, market or provider")
        if include and position["allocations"]:
            return position
        edited_start = row.get("edit_start")
        require(not edited_start or any(a["start_date"] == edited_start for a in position["allocations"]),
                "The allocation changed. Open it again before editing.")
        others = [a for a in position["allocations"] if a["start_date"] != (edited_start or start)]
        require(all((end and end <= a["start_date"]) or (a["end_date"] and a["end_date"] <= start) for a in others),
                "Allocation intervals for one obligation cannot overlap; edit the existing start date first")
        position["allocations"] = sorted([*others, allocation], key=lambda a: a["start_date"])
        save_json(path, {"evidence": _pin(raw, position)})
    finally:
        os.close(fd)
    return position
