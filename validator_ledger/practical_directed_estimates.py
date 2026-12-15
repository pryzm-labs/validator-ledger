"""Replay held LSTs and their original deposited SOL basis for historical estimates."""
import json
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from http.client import HTTPException

from . import practical_directed_history as chain
from .allocation import utc
from .claims import decode58, public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .practical_kamino_sources import PROVIDER_MINTS
from .practical_pool_sources import _read
from .practical_stake_sources import bot_units, folder, freeze
from .amounts import require

POOLS = {
    "SolBlaze": ("SPoo1Ku8WFXoNDMHPsrGSTSG1Y47rzgn41SLUNakuHy", "stk9ApL5HeVAwPLr3TLhDXdZS8ptVu7zp6ov8HFDuMi"),
    "Definity": ("SPMBzsVUuoHA4Jm6KunbsotaahvVikZs1JyTW6iJvbn", "Bvbu55B991evqqhLtKcyTZjzQ4EQzRUwtf9T4CcpMmPL"),
}
DEPOSITS = {"SolBlaze": "CLS deposit request", "Definity": "Directed deposit"}
RATE_SOURCES = {
    "SolBlaze": ("bSOL", "22222222-2222-4222-8222-222222222201"),
    "Definity": ("definSOL", "ffd86b51-3781-495a-9f35-bb862db7d6cc"),
}
SIGNATURE_PAGES = 2
TRANSACTION_BUDGET = 12
STAKE_PROGRAM = "Stake11111111111111111111111111111111111111"


def _balance(meta, field, index, mint, wallet):
    balances = meta[field]
    require(isinstance(balances, list), "Token balances unavailable")
    rows = [r for r in balances if r["accountIndex"] == index]
    if not rows:
        return None
    require(len(rows) == 1 and rows[0]["mint"] == mint and rows[0]["owner"] == wallet,
            "Token account mint or owner changed")
    amount = rows[0]["uiTokenAmount"]
    require(amount["decimals"] == 9, "Unexpected liquid stake token precision")
    return bot_units(amount["amount"])


def token_balances(tx, account, mint, wallet):
    keys = tx["transaction"]["message"]["accountKeys"]
    index = next((i for i, key in enumerate(keys) if key["pubkey"] == account), None)
    require(index is not None, "Missing token account in transaction")
    pre = _balance(tx["meta"], "preTokenBalances", index, mint, wallet)
    post = _balance(tx["meta"], "postTokenBalances", index, mint, wallet)
    require(pre is not None or post is not None, "Neither side provides a token balance")
    return pre or 0, post or 0


def _funding(provider, accounts, data, wallet, tx, inner):
    if len(data) == 9 and data[0] == 14 and len(accounts) >= 5 and accounts[3] == wallet:
        funding = int.from_bytes(data[1:], "little")
        transferred = sum(bot_units(info["lamports"]) for p, action, info in inner if p == chain.SYSTEM
                          and action == "transfer" and info["source"] == wallet and info["destination"] == accounts[2])
        return (accounts[4], funding) if funding and transferred == funding else None
    if provider == "SolBlaze" and data == bytes([9]) and len(accounts) >= 8:
        moved = any(p == STAKE_PROGRAM and action == "merge" and info["source"] == accounts[4]
                    and info["destination"] == accounts[5] for p, action, info in inner)
        if moved:
            keys = tx["transaction"]["message"]["accountKeys"]
            index = next((i for i, key in enumerate(keys) if key["pubkey"] == accounts[4]), None)
            require(index is not None, "Missing funded stake account")
            before, after = (bot_units(tx["meta"][field][index]) for field in ("preBalances", "postBalances"))
            if before and after == 0:
                return accounts[7], before
    return None


def deposit_lot(event, tx, wallet):
    """Resolve the funded stake and matching wallet mint inside one pool deposit."""
    provider = event["provider"]
    program, pool = POOLS[provider]
    mint = PROVIDER_MINTS[provider]
    message = tx["transaction"]["message"]
    meta = tx["meta"]
    require(tx["slot"] == event["slot"] and tx["transaction"]["signatures"][0] == event["signature"]
            and meta["err"] is None, "Deposit transaction mismatch")
    candidates = []
    for index, instruction in enumerate(message["instructions"]):
        accounts = instruction.get("accounts", [])
        if instruction.get("programId") != program or not accounts or accounts[0] != pool:
            continue
        data = decode58(instruction["data"])
        # Scope the balance-producing mint to the selected pool invocation.
        inner = []
        for group in meta.get("innerInstructions") or []:
            if group["index"] == index:
                inner.extend((i["programId"], i["parsed"]["type"], i["parsed"]["info"])
                             for i in group["instructions"] if isinstance(i.get("parsed"), dict))
        funding = _funding(provider, accounts, data, wallet, tx, inner)
        if not funding:
            continue
        account, funded = funding
        public_key(account)
        minted = sum(bot_units(info["amount"]) for p, action, info in inner if p == chain.TOKEN
                     and action == "mintTo" and info["account"] == account and info["mint"] == mint)
        if minted == event["token_base_units"]:
            token_balances(tx, account, mint, wallet)
            candidates.append(dict(event, account=account, funded_lamports=funded))
    return candidates[0] if len(candidates) == 1 else None


def principal_epochs(lots, transactions, epochs, *, unavailable_time=None, rates=None):
    """Value minimum traced principal using dated NAV where verified."""
    remaining = Fraction(0)
    attributed = 0
    previous_balance = None
    timeline = []
    limit = utc(unavailable_time) if unavailable_time else None
    for row in transactions:
        timestamp = utc(row["timestamp"])
        if limit is not None and timestamp >= limit:
            break
        if timeline and timestamp < timeline[-1][0]:
            limit = timestamp
            break
        if previous_balance is not None and row["before"] != previous_balance:
            limit = timestamp
            break
        tokens, principal = lots.get(row["signature"], (0, 0))
        attributed += tokens
        remaining += principal
        # Wallet debits reduce this tracked share first; ordinary incoming tokens
        # leave it unchanged. A new qualifying mint adds its own signed basis.
        lost = max(0, row["before"] + tokens - row["after"])
        if attributed:
            retained = max(0, attributed - lost)
            remaining *= Fraction(retained, attributed)
            attributed = retained
        timeline.append((timestamp, remaining, attributed))
        previous_balance = row["after"]
    result = {}
    timestamps = [at for at, _, _ in timeline]
    for epoch in epochs:
        start, end = utc(epoch["start"]), utc(epoch["end"])
        if not timeline or timeline[0][0] >= start or limit is not None and end > limit:
            continue
        rate = (rates or {}).get(epoch["epoch"])
        first = bisect_right(timestamps, start) - 1
        last = bisect_left(timestamps, end)
        result[epoch["epoch"]] = min(tokens * rate if rate is not None else principal
                                     for _, principal, tokens in timeline[first:last])
    return result


def _path(root, vote, wallet, account, start, end):
    directory = folder(root, vote, "directed-principal-replay")
    name = f"{public_key(wallet)}-{public_key(account)}-{start}-{end}.json"
    return child(directory, name)


def _read_replay(root, vote, scan, account):
    path = _path(root, vote, scan["wallet"], account, scan["start"], scan["end"])
    if not path.exists():
        return {}
    pin = json.loads(path.read_bytes())["evidence"]
    data = json.loads(checked_blob(folder(root, vote, "raw"), None, pin))
    require((data["vote"], data["wallet"], data["account"], data["start"], data["end"]) ==
            (vote, scan["wallet"], account, scan["start"], scan["end"]), "Token replay scope mismatch")
    return dict(data, evidence=pin)


def _deposit_groups(raw, scan, vote):
    conflicting = {e["provider"] for e in scan["events"] if e["target_vote"] not in (None, vote)}
    grouped = {}
    for event in scan["events"]:
        provider = event["provider"]
        if event["target_vote"] != vote or provider in conflicting or DEPOSITS.get(provider) != event["action"]:
            continue
        tx = json.loads(checked_blob(raw, None, event["transaction_evidence"]))["result"]
        try:
            lot = deposit_lot(event, tx, scan["wallet"])
        except chain.PARSE_ERRORS:
            continue
        if lot:
            grouped.setdefault((provider, lot["account"]), []).append(lot)
    return grouped


def nav_marks(provider, data):
    symbol, source_id = RATE_SOURCES[provider]
    require(data["symbol"] == symbol and data["id"] == source_id and isinstance(data["snapshots"], list),
            "LST NAV series identity mismatch")
    marks = {}
    for row in data["snapshots"]:
        epoch = row["epoch"]
        if (row["source"] != "rpc" or row["isStale"] is not False or row["lastUpdateEpoch"] != epoch
                or type(epoch) is not int or type(row["slot"]) is not int or not isinstance(row["tokenValueSol"], str)):
            continue
        at = utc(row["capturedAt"])
        rate = Decimal(row["tokenValueSol"])
        require(rate.is_finite() and 0 < rate < 100 and -80 < rate.as_tuple().exponent, "Invalid historical LST NAV")
        key = str(epoch)
        if key not in marks or marks[key]["slot"] < row["slot"]:
            marks[key] = dict(slot=row["slot"], timestamp=at.isoformat(), sol_per_token=str(rate))
    return marks


def _read_nav(root, vote, provider):
    directory = folder(root, vote, "directed-nav")
    selection = child(directory, provider + ".json")
    if not selection.exists():
        return {}
    pin = json.loads(selection.read_bytes())["evidence"]
    result = json.loads(checked_blob(folder(root, vote, "raw"), None, pin))
    require((result["vote"], result["provider"]) == (vote, provider), "LST NAV evidence scope mismatch")
    return dict(result, evidence=pin)


def capture_nav(root, vote, providers, *, reingest=False):
    raw = folder(root, vote, "raw")
    directory = folder(root, vote, "directed-nav")
    for provider in sorted(providers):
        prior = _read_nav(root, vote, provider)
        now = datetime.now(timezone.utc)
        if prior and not reingest and now - utc(prior["observed_at"]) < timedelta(days=1):
            continue
        symbol = RATE_SOURCES[provider][0]
        url = f"https://lstradar.com/api/lsts/{symbol}/history?epochs=1200"
        try:
            status, body = _read(url)
            source = freeze(raw, body, dict(url=url, http=status, utc=now.isoformat()))
            if status != 200:
                continue
            marks = nav_marks(provider, json.loads(body))
        except chain.RPC_ERRORS + (ArithmeticError,):
            continue
        if marks:
            dated = {epoch: dict(mark, source_sha256=source["sha256"]) for epoch, mark in marks.items()}
            result = dict(vote=vote, provider=provider, observed_at=now.isoformat(),
                          marks=dict(prior.get("marks", {}), **dated), source=source)
            pin = freeze(raw, json.dumps(result, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]
            save_json(child(directory, provider + ".json"), {"evidence": pin})


def capture_wallet(root, vote, scan, *, get_epochs=tuple, ownership_end=None, reingest=False):
    if scan["scan_state"] == "in progress" or scan["pending"]:
        return set()
    raw = folder(root, vote, "raw")
    groups = _deposit_groups(raw, scan, vote)
    if not groups:
        return set()
    scope_end = scan["end"] + "T00:00:00+00:00"
    cutoff = utc(scope_end)
    # A closed month can include the first part of a complete earning epoch.
    through = max((utc(e["end"]) for e in get_epochs() if utc(e["start"]) < cutoff < utc(e["end"])), default=cutoff)
    if ownership_end:
        through = min(through, utc(ownership_end + "T00:00:00Z"))
    through_text = through.isoformat()
    checked = 0
    for (provider, account), lots in groups.items():
        state = _read_replay(root, vote, scan, account)
        anchor = lots[0]["signature"]
        same_scope = state.get("anchor") == anchor and state.get("through", scope_end) == through_text
        if same_scope and state["scan_state"] != "in progress" and not state["pending"] and not reingest:
            continue
        if checked == 2:
            break
        checked += 1
        state.pop("evidence", None)
        if not state:
            state = dict(vote=vote, wallet=scan["wallet"], account=account, start=scan["start"], end=scan["end"],
                         scan_floor=lots[0]["timestamp"][:10], pending={}, resolved={}, sources=[], transactions={},
                         cursors=[], oldest_slot=None, oldest_day=None, scan_state="in progress", anchor_seen=False)
        if reingest or not same_scope:
            state.update(anchor=anchor, through=through_text, scan_floor=lots[0]["timestamp"][:10], cursors=[], oldest_slot=None,
                         oldest_day=None, scan_state="in progress", anchor_seen=False)
        try:
            chain._scan_pages(state, raw, token_account=account, pages=SIGNATURE_PAGES)
        except chain.RPC_ERRORS:
            pass
        # A saved replay can have pending transactions from a wider interval.
        state["pending"] = {sig: row for sig, row in state["pending"].items()
                            if row["slot"] >= lots[0]["slot"]
                            and (row["blockTime"] is None or chain._block_date(row["blockTime"]) < through)}
        anchors = {lot["signature"]: lot["transaction_evidence"] for lot in lots}
        cursor_slot = state["oldest_slot"]
        state["anchor_seen"] |= cursor_slot is not None and cursor_slot < lots[0]["slot"]
        if state["anchor_seen"]:
            state["scan_state"] = "reached start"
        pending = sorted(state["pending"].values(), key=lambda row: (row.get("attempts", 0), row["slot"]))
        for row in pending[:TRANSACTION_BUDGET]:
            signature = row["signature"]
            try:
                digest = anchors.get(signature) or scan["resolved"].get(signature)
                if digest:
                    tx = json.loads(checked_blob(raw, None, digest))["result"]
                else:
                    tx, digest = chain._rpc(raw, state["sources"], "getTransaction", [signature,
                        dict(encoding="jsonParsed", commitment="finalized", maxSupportedTransactionVersion=0)])
                require(tx["slot"] == row["slot"] and tx["transaction"]["signatures"][0] == signature
                        and tx["meta"]["err"] is None and (row["blockTime"] is None or tx["blockTime"] == row["blockTime"]),
                        "Token balance transaction mismatch")
                timestamp = chain._block_date(tx["blockTime"]).isoformat()
                before, after = token_balances(tx, account, PROVIDER_MINTS[provider], scan["wallet"])
                state["transactions"][signature] = dict(slot=row["slot"], signature=signature, timestamp=timestamp,
                                                        before=before, after=after)
            except (OSError, HTTPException):
                row["attempts"] = row.get("attempts", 0) + 1
                break
            except chain.PARSE_ERRORS:
                row["attempts"] = row.get("attempts", 0) + 1
                continue
            state["resolved"][signature] = digest
            del state["pending"][signature]
        pin = freeze(raw, json.dumps(state, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]
        save_json(_path(root, vote, scan["wallet"], account, scan["start"], scan["end"]), {"evidence": pin})
    return {provider for provider, _ in groups}


def wallet_estimates(root, vote, scans, epochs, *, registry=(), verify=False):
    if not scans:
        return {}
    raw = folder(root, vote, "raw")
    nav = {provider: _read_nav(root, vote, provider) for provider in POOLS}
    estimates = {}
    digests = set()
    ownership_ends = {w["address"]: utc(w["end_date"] + "T00:00:00Z") for w in registry if w.get("end_date")}
    for scan in scans:
        if scan["scan_state"] == "in progress" or scan["pending"]:
            continue
        wallet = scan["wallet"]
        for (provider, account), lots in _deposit_groups(raw, scan, vote).items():
            saved = _read_replay(root, vote, scan, account)
            anchor = lots[0]
            # Older receipts could finish on the opening signature without setting the flag.
            if saved.get("anchor") != anchor["signature"]:
                continue
            reached_anchor = saved["anchor_seen"] or anchor["signature"] in saved["cursors"]
            if not reached_anchor or any(r["blockTime"] is None for r in saved["pending"].values()):
                continue
            if verify:
                digests.update(saved["resolved"].values())
                digests.update(record[key] for record in saved["sources"] for key in ("request_sha256", "sha256") if key in record)
            rows = [row for row in saved["transactions"].values() if row["slot"] >= anchor["slot"]]
            # Slot order alone cannot order multiple changes to one balance in the same slot.
            rows.sort(key=lambda row: row["slot"])
            if not rows or rows[0]["signature"] != anchor["signature"]:
                continue
            gap = min((chain._block_date(r["blockTime"]).isoformat() for r in saved["pending"].values()
                       if r["slot"] >= anchor["slot"]), default=None)
            for prior, row in zip(rows, rows[1:]):
                if prior["slot"] == row["slot"]:
                    gap = min(gap, row["timestamp"]) if gap else row["timestamp"]
            basis = {lot["signature"]: (lot["token_base_units"], lot["funded_lamports"]) for lot in lots}
            estimation_end = utc(saved.get("through", saved["end"] + "T00:00:00Z"))
            if wallet in ownership_ends:
                estimation_end = min(estimation_end, ownership_ends[wallet])
            scoped_epochs = [e for e in epochs if utc(e["end"]) <= estimation_end]
            marks = nav[provider].get("marks", {})
            selected = {}
            rate_sources = {}
            for earning in scoped_epochs:
                mark = marks.get(str(earning["epoch"]))
                if mark and utc(earning["start"]) <= utc(mark["timestamp"]) < utc(earning["end"]):
                    selected[earning["epoch"]] = Fraction(mark["sol_per_token"])
                    rate_sources[earning["epoch"]] = mark["source_sha256"]
            if verify:
                digests.update(rate_sources.values())
            values = principal_epochs(basis, rows, scoped_epochs, unavailable_time=gap, rates=selected)
            for epoch, amount in values.items():
                # This is covered principal for the traced account only.
                if int(amount) == 0:
                    continue
                estimates.setdefault(epoch, {}).setdefault(provider, []).append(dict(wallet=wallet, account=account,
                    estimated_principal_lamports=int(amount), evidence=saved["evidence"],
                    basis="Dated pool NAV" if epoch in selected else "SOL paid at deposit",
                    nav_evidence=rate_sources.get(epoch)))
    for digest in digests:
        checked_blob(raw, None, digest)
    return estimates
