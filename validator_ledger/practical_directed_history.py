"""Backfill on-chain direction events without assigning effective stake."""
import json
import re
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException

from .allocation import month_start, next_month, utc
from .claims import ALPHABET, decode58, public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .practical_kamino_sources import PROVIDER_MINTS
from .practical_native_stake import RPC, _read
from .practical_stake_sources import bot_units, folder, freeze
from .amounts import day, require

PROVIDERS = ("JPool", "SolBlaze", "Definity")
MEMO_PROGRAMS = {"MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
                 "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo"}
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
ASSOCIATED_TOKEN = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
ED25519_FIELD = 2**255 - 19
ED25519_D = -121665 * pow(121666, -1, ED25519_FIELD) % ED25519_FIELD
SYSTEM = "11111111111111111111111111111111"
JPOOL_MARKER = "8pXGNkCoy7GYuyddZAdXDK9TVf4Xn5Asbb2AKtHRzqLB"
CLS = re.compile(r"cls/validator_(stake|unstake)/(lamports|stake_accounts)")
PAGE_SIZE = 500
PAGES_PER_FETCH = 8
DETAILS_PER_FETCH = 16
DEFIN_SOL_DETAILS_PER_FETCH = 12
PARSE_ERRORS = (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError)
RPC_ERRORS = PARSE_ERRORS + (OSError, HTTPException)


def _signature(value):
    require(isinstance(value, str) and 64 <= len(value) <= 88
            and all(c in ALPHABET for c in value) and len(decode58(value)) == 64,
            "Invalid transaction signature")
    return value


def definsol_token_account(wallet):
    """Derive the SPL ATA locally so a closed account is still discoverable."""
    seeds = decode58(public_key(wallet)) + decode58(TOKEN) + decode58(PROVIDER_MINTS["Definity"])
    program = decode58(ASSOCIATED_TOKEN) + b"ProgramDerivedAddress"
    for bump in range(255, -1, -1):
        digest = sha256(seeds + bytes([bump]) + program).digest()
        # A PDA may not decompress to an Ed25519 point. Check whether the
        # recovered x squared has a root for the encoded y coordinate.
        encoded = int.from_bytes(digest, "little")
        y = encoded & (2**255 - 1)
        p = ED25519_FIELD
        y2 = y * y % p
        denominator = (ED25519_D * y2 + 1) % p
        if y < p and denominator:
            x2 = (y2 - 1) * pow(denominator, -1, p) % p
            if pow(x2, (p - 1) // 2, p) in (0, 1):
                continue
        value = int.from_bytes(digest, "big")
        digits = []
        while value:
            value, digit = divmod(value, 58)
            digits.append(ALPHABET[digit])
        zeros = len(digest) - len(digest.lstrip(b"\x00"))
        return "1" * zeros + "".join(reversed(digits))
    raise ValueError("No associated token account address")


def _block_date(stamp):
    require(type(stamp) is int and stamp >= 0, "Invalid transaction block time")
    return datetime.fromtimestamp(stamp, timezone.utc)


def _token_changes(meta, instructions, keys, wallet):
    changes = {}
    for action, balance_field in (("mintTo", "postTokenBalances"), ("burn", "preTokenBalances")):
        accounts = {(keys[b["accountIndex"]]["pubkey"], b["mint"]) for b in meta.get(balance_field) or []
                    if b.get("owner") == wallet and 0 <= b["accountIndex"] < len(keys)}
        for parsed in instructions:
            data = parsed.get("parsed")
            if parsed.get("programId") != TOKEN or not isinstance(data, dict):
                continue
            if data.get("type") not in (action, action + "Checked"):
                continue
            info = data["info"]
            if (info["account"], info["mint"]) in accounts:
                token_amount = info.get("amount") if data["type"] == action else info["tokenAmount"]["amount"]
                key = (action, info["mint"])
                changes[key] = changes.get(key, 0) + bot_units(token_amount)
    return changes


def _intent(memo, marker, changes):
    if marker and memo == "jpool:unbind":
        return [("JPool", "Unbind request", None, {})]
    parts = memo.split(":")
    if marker and parts[:2] == ["jpool", "bind"] and len(parts) == 3:
        return [("JPool", "Bind request", public_key(parts[2]), {})]
    if marker and parts[:2] == ["jpool", "ds-set"] and len(parts) == 4:
        require(parts[3].isascii() and parts[3].isdigit() and len(parts[3]) <= 20, "Invalid JPool amount")
        amount = bot_units(parts[3])
        require(amount < 2**64, "Invalid JPool amount")
        return [("JPool", "Set direction request", public_key(parts[2]), {"requested_lamports": amount})]
    if parts[0] == "direct" and len(parts) == 2:
        pools = [p for p in ("JPool", "Definity") if changes.get(("mintTo", PROVIDER_MINTS[p]))]
        if len(pools) == 1:
            pool = pools[0]
            return [(pool, "Directed deposit", public_key(parts[1]),
                     {"token_base_units": changes["mintTo", PROVIDER_MINTS[pool]]})]
    if memo.startswith("{"):
        data = json.loads(memo)
        match = CLS.fullmatch(data.get("type", ""))
        if match:
            stake = match[1] == "stake"
            amount = changes.get(("mintTo" if stake else "burn", PROVIDER_MINTS["SolBlaze"]))
            if amount:
                return [("SolBlaze", "CLS deposit request" if stake else "CLS withdrawal request",
                         public_key(data["value"]["validator"]), {"token_base_units": amount})]
    return []


def direction_events(row, tx, wallet):
    meta = tx["meta"]
    transaction = tx["transaction"]
    require(meta is not None and tx["slot"] == row["slot"] and transaction["signatures"][0] == row["signature"]
            and (row["blockTime"] is None or tx["blockTime"] == row["blockTime"]), "Transaction identity mismatch")
    if meta["err"] is not None:
        return []
    timestamp = _block_date(tx["blockTime"]).isoformat()
    message = transaction["message"]
    keys, top = message["accountKeys"], message["instructions"]
    if not any(k["pubkey"] == wallet and k["signer"] is True for k in keys):
        return []
    instructions = [*top, *(item for group in meta.get("innerInstructions") or [] for item in group["instructions"])]
    changes = _token_changes(meta, instructions, keys, wallet)
    marker = any(i.get("programId") == SYSTEM and i.get("parsed") == {
        "type": "transfer", "info": {"source": wallet, "destination": JPOOL_MARKER, "lamports": 2}} for i in top)
    identified = {}
    for memo in set(i["parsed"] for i in top if i.get("programId") in MEMO_PROGRAMS and isinstance(i.get("parsed"), str)):
        try:
            for pool, action, vote, extra in _intent(memo, marker, changes):
                identified.setdefault((pool, action), []).append(dict(provider=pool, action=action, target_vote=vote,
                    timestamp=timestamp, signature=row["signature"], slot=tx["slot"], **extra))
        except PARSE_ERRORS:
            continue
    return [events[0] for _, events in sorted(identified.items()) if len(events) == 1]


def _scope(root, vote, wallet, start, end):
    start, end = day(start).isoformat(), day(end).isoformat()
    require(start < end, "Directed wallet history requires a nonempty date range")
    identity = dict(vote=public_key(vote), wallet=public_key(wallet), start=start, end=end)
    path = child(folder(root, vote, "directed-wallet-history"), f"{wallet}-{start}-{end}.json")
    return identity, path, folder(root, vote, "raw")


def read_history(root, vote, wallet, start, end, *, verify=False):
    identity, path, raw = _scope(root, vote, wallet, start, end)
    if not path.exists():
        return {}
    pin = json.loads(path.read_bytes())["evidence"]
    data = json.loads(checked_blob(raw, None, pin))
    require(all(data[k] == v for k, v in identity.items()), "Directed wallet history scope mismatch")
    if verify:
        for record in data["sources"]:
            checked_blob(raw, None, record["request_sha256"])
            if "sha256" in record:
                body = checked_blob(raw, None, record["sha256"])
                require(len(body) == record["bytes"], "Directed wallet history evidence size mismatch")
    return dict(data, evidence=pin)


def _rpc(raw, archive, method, params):
    request = dict(jsonrpc="2.0", id=1, method=method, params=params)
    body = json.dumps(request, separators=(",", ":")).encode()
    record = dict(url=RPC, method="POST", request=request, request_sha256=freeze(raw, body, {})["sha256"],
                  utc=datetime.now(timezone.utc).isoformat(), http=None)
    archive.append(record)
    status, response = _read(body)
    record["http"] = status
    record.update(freeze(raw, response, record))
    if status != 200:
        raise OSError("Solana archive HTTP failure")
    reply = json.loads(response)
    require(reply["jsonrpc"] == "2.0" and reply["id"] == 1, "Invalid Solana archive response")
    if "error" in reply:
        raise OSError("Solana archive RPC error")
    return reply["result"], record["sha256"]


def _candidate(row):
    memo = row.get("memo")
    return row["err"] is None and isinstance(memo, str) and (
        "direct:" in memo or "jpool:" in memo or "cls/validator_" in memo or r"cls\/validator_" in memo)


def _scan_pages(state, raw, *, token_account=None, pages=None):
    through = utc(state.get("through", state["end"] + "T00:00:00Z"))
    for _ in range(PAGES_PER_FETCH if pages is None else pages):
        if state["scan_state"] != "in progress":
            break
        opts = dict(commitment="finalized", limit=PAGE_SIZE)
        if state["cursors"]:
            opts["before"] = state["cursors"][-1]
        rows, _ = _rpc(raw, state["sources"], "getSignaturesForAddress", [token_account or state["wallet"], opts])
        require(isinstance(rows, list) and len(rows) <= PAGE_SIZE, "Invalid signature page")
        if not rows:
            state["scan_state"] = "archive ended"
            break
        signatures = [_signature(row["signature"]) for row in rows]
        slots = [row["slot"] for row in rows]
        require(len(set(signatures)) == len(rows) and not set(state["cursors"]).intersection(signatures)
                and all(type(slot) is int and slot >= 0 for slot in slots)
                and slots == sorted(slots, reverse=True)
                and (state["oldest_slot"] is None or slots[0] <= state["oldest_slot"]), "Signature cursor did not advance")
        candidates, dates = {}, []
        for row in rows:
            stamp = row["blockTime"]
            instant = _block_date(stamp) if stamp is not None else None
            when = instant.date().isoformat() if instant is not None else None
            if when:
                dates.append(when)
            sig = row["signature"]
            candidate = row["err"] is None if token_account else _candidate(row)
            if (instant is None or state["start"] <= when and instant < through) and sig not in state["resolved"] and candidate:
                candidates[sig] = {k: row[k] for k in ("signature", "slot", "blockTime")}
        state["pending"].update(candidates)
        state["cursors"].append(signatures[-1])
        state["oldest_slot"] = slots[-1]
        if state.get("anchor") in signatures:
            state["anchor_seen"] = True
        if dates:
            state["oldest_day"] = min(dates + ([state["oldest_day"]] if state["oldest_day"] else []))
            if min(dates) < state["scan_floor"]:
                state["scan_state"] = "reached start"


def _covered_scope(root, identity, directory):
    wallet = identity["wallet"]
    previous = {}
    for path in directory.glob(f"{wallet}-????-??-??-????-??-??.json"):
        start, end = path.stem[-21:-11], path.stem[-10:]
        if start > identity["start"] or end <= max(identity["start"], previous.get("end", "")):
            continue
        scan = read_history(root, identity["vote"], wallet, start, end)
        if scan.get("scan_state") == "reached start":
            previous = scan
    return previous


def _read_events(state, raw, candidates, limit):
    pending = sorted(candidates.values(), key=lambda row: (row["slot"], row["signature"]), reverse=True)
    pending.sort(key=lambda row: row.get("attempts", 0))
    for row in pending[:limit]:
        signature = row["signature"]
        if signature in state["resolved"]:
            del candidates[signature]
            continue
        try:
            tx, digest = _rpc(raw, state["sources"], "getTransaction", [signature,
                dict(encoding="jsonParsed", commitment="finalized", maxSupportedTransactionVersion=0)])
            events = direction_events(row, tx, state["wallet"])
        except (OSError, HTTPException):
            row["attempts"] = row.get("attempts", 0) + 1
            break
        except PARSE_ERRORS:
            row["attempts"] = row.get("attempts", 0) + 1
            continue
        del candidates[signature]
        state["resolved"][signature] = digest
        state["events"].extend(dict(event, transaction_evidence=digest) for event in events
                               if state["start"] <= event["timestamp"][:10] < state["end"])


def _scan_complete(scan):
    return bool(scan) and scan["scan_state"] != "in progress" and not scan["pending"]


def _discover_definity(state, raw, *, reingest):
    address = definsol_token_account(state["wallet"])
    saved = state.get("definsol_scan", {})
    if _scan_complete(saved) and not reingest:
        return
    if not saved or reingest:
        saved = dict(address=address, scan_state="in progress", scan_floor=state["start"],
                     cursors=[], oldest_slot=None, oldest_day=None, pending={})
    scan = dict(saved, sources=state["sources"], resolved=state["resolved"],
                start=state["start"], end=state["end"], wallet=state["wallet"])
    try:
        _scan_pages(scan, raw, token_account=address, pages=2)
    except RPC_ERRORS:
        state["issues"].append("Definity token account history unavailable at the saved cursor")
    _read_events(state, raw, scan["pending"], DEFIN_SOL_DETAILS_PER_FETCH)
    state["definsol_scan"] = {key: scan[key] for key in saved}
    if not _scan_complete(scan):
        state["issues"].append("Definity token account scan is incomplete")


def capture_history(root, vote, wallet, start, end, *, reingest=False, discover_definity=False):
    identity, path, raw = _scope(root, vote, wallet, start, end)
    state = read_history(root, vote, wallet, start, end)
    if _scan_complete(state) and not reingest and (not discover_definity or _scan_complete(state.get("definsol_scan"))):
        return state
    state.pop("evidence", None)
    if not state:
        state = dict(identity, events=[], pending={}, resolved={}, sources=[])
        previous = {} if reingest else _covered_scope(root, identity, path.parent)
        if previous:
            state.update(events=[e for e in previous["events"] if start <= e["timestamp"][:10] < end],
                         pending=previous["pending"], resolved=previous["resolved"], sources=previous["sources"],
                         scan_floor=min(end, previous["end"]), oldest_day=previous["oldest_day"], oldest_slot=None,
                         cursors=[], scan_state="reached start" if previous["end"] >= end else "in progress")
    if reingest or "scan_state" not in state:
        state.update(scan_state="in progress", scan_floor=start, cursors=[], oldest_slot=None, oldest_day=None)
    state.setdefault("scan_floor", start)
    state["issues"] = []
    try:
        _scan_pages(state, raw)
    except RPC_ERRORS:
        state["issues"].append("Signature history unavailable at the saved cursor")
    _read_events(state, raw, state["pending"], DETAILS_PER_FETCH)
    if discover_definity:
        _discover_definity(state, raw, reingest=reingest)
        for signature in state["resolved"].keys() & state["pending"].keys():
            del state["pending"][signature]
    if state["pending"]:
        state["issues"].append("Some candidate transactions still need details")
    state["events"].sort(key=lambda event: (event["slot"], event["signature"], event["provider"], event["action"]))
    pin = freeze(raw, json.dumps(state, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]
    save_json(path, {"evidence": pin})
    return dict(state, evidence=pin)


def wallet_scope(profile, wallet):
    start = wallet.get("start_date") or str(month_start(profile["start_month"]).date())
    end = str(next_month(month_start(profile["end_month"])).date())
    end = min(end, wallet.get("end_date") or end)
    return (start, end) if start < end else None


def saved_wallet_history(root, profile, registry, *, verify=False):
    return [capture for wallet in registry if (scope := wallet_scope(profile, wallet))
            and (capture := read_history(root, profile["vote"], wallet["address"], *scope, verify=verify))]


def monthly_coverage(vote, months, history, results, scans, *, registry=None, estimated=None):
    windows = sorted((utc(e["start"]), utc(e["end"]), e["epoch"]) for e in history["epochs"])
    events = {}
    for scan in scans:
        for event in scan["events"]:
            if event["target_vote"] in (vote, None):
                key = (event["timestamp"][:7], event["provider"])
                events.setdefault(key, set()).add(event["signature"])
    rows = []
    for month in months:
        start = month_start(month)
        end = next_month(start)
        row = dict(month=month)
        outside = registry is not None and not any(
            (not w.get("start_date") or w["start_date"] < str(end.date()))
            and (not w.get("end_date") or str(start.date()) < w["end_date"]) for w in registry)
        for pool in PROVIDERS:
            if outside:
                row[pool] = dict(label="Outside wallet dates", events=0, gap=False)
                continue
            through = start
            known = whole_pool = active_estimated = principal_estimated = False
            for a, b, epoch in windows:
                if a >= end:
                    break
                if b <= start:
                    continue
                evidence = results.get(epoch, {}).get("providers", {}).get(pool, {})
                whole_pool |= evidence.get("pool_total") is not None
                principal_estimated |= bool((estimated or {}).get(epoch, {}).get(pool))
                if evidence.get("direct_active") is None:
                    continue
                known = True
                active_estimated |= ("direct_active" in evidence.get("gap_estimate", {}).get("fields", [])
                                     or "manual estimate" in evidence.get("coverage", ""))
                if a <= through:
                    through = max(through, b)
            observed = len(events.get((month, pool), ()))
            if through >= end:
                label = "Estimated" if active_estimated else "Covered"
            elif known:
                label = "Partial coverage"
            elif principal_estimated:
                label = "Principal estimate"
            elif observed:
                label = f"{observed} " + ("event" if observed == 1 else "events")
            else:
                label = "Pool total only" if whole_pool else "Gap"
            row[pool] = dict(label=label, events=observed, gap=through < end or active_estimated)
        rows.append(row)
    return rows
