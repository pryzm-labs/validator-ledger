"""Single-validator liquid staking tokens: saved pools, SOL-per-token rate points and wallet token history.

Every network read is frozen with its request. ``lst_estimates`` reads only what the capture functions saved."""
import base64
import json
import time
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from http.client import HTTPException

from . import practical_stake_sources as sources
from .allocation import utc
from .claims import decode58, public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .practical_directed_estimates import token_balances
from .practical_directed_history import (ASSOCIATED_TOKEN, PARSE_ERRORS, RPC_ERRORS, TOKEN, _block_date, _rpc,
                                         _signature, wallet_scope)
from .practical_stake import wallets
from .stake_pools import (POOL_PROGRAMS, decode_pool, decode_validator_list, find_program_address,
                          listed_pools, pool_stake_history, stake_account_facts, validator_stake_address)
from .amounts import require

LST_PROVIDER = "Validator LST"
SANCTUM_LIST = "https://raw.githubusercontent.com/igneous-labs/sanctum-lst-list/master/sanctum-lst-list.toml"
LIST_LIMIT = 24_000_000   # the public reader stops one byte past this, so a longer body was cut short
REFUSAL = "Only a pool that stakes with this validator alone can be added."
UNSUPPORTED_POOL = "This address isn’t a supported stake pool."
DUPLICATE = "This pool is already added."
# The coverage words of practical_multi_stake.COVERAGE. Importing that module here would make a cycle once
# the stake model reads these estimates; a test checks the words still match.
RECORD, ABSENT, MISSING = "historical record", "confirmed absent", "missing history"
FAILED, UNSUPPORTED = "retrieval failed", "unsupported integration"
_WORST_FIRST = (FAILED, MISSING, UNSUPPORTED, RECORD, ABSENT)
_FINAL = (RECORD, ABSENT)
EXTENDED = "extended from the nearest point"
WITHDRAW_SOL = 16
SLOTS = 432_000          # mainnet epochs have a fixed length and no warm-up
PAGE_SIZE = 1000
RATE_PAGES = 10          # reserve signature pages per fetch
RATE_READS = 60          # reserve transactions read per fetch
RATE_TRIES = 6           # transactions tried per epoch before giving up on a point there
TOKEN_PAGES = 4          # token account signature pages per fetch
TOKEN_READS = 40         # token account transactions read per fetch
TOKEN_TRIES = 3          # reads of one token transaction before it is recorded as unreadable
TX_OPTIONS = dict(encoding="jsonParsed", commitment="finalized", maxSupportedTransactionVersion=0)
_POOLS = "lst-pools.json"
_LIST = "sanctum-list.json"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _dir(root, vote):
    return sources.folder(root, vote, "lst")


def _raw(root, vote):
    return sources.folder(root, vote, "raw")


def _load(root, vote, name, scope):
    path = child(_dir(root, vote), name)
    if not path.exists():
        return {}
    pin = json.loads(path.read_bytes())["evidence"]
    data = json.loads(checked_blob(_raw(root, vote), None, pin))
    require(all(data.get(k) == v for k, v in scope.items()), "Liquid staking evidence scope mismatch")
    return data


def _store(root, vote, name, data):
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    pin = sources.freeze(_raw(root, vote), body, {})["sha256"]
    save_json(child(_dir(root, vote), name), {"evidence": pin})


# The Sanctum list

def refresh_list(root, vote, *, read=None):
    """Read and freeze the Sanctum list; returns this validator's listed pools. Raises OSError on a failed or
    unreadable response (the reader may also raise HTTPException), keeping the list saved before."""
    read = read or sources._read
    status, body = read(SANCTUM_LIST)
    try:   # a body that can't be kept or read, or was cut short, is a failed retrieval, like an error status
        require(len(body) <= LIST_LIMIT, "The liquid staking token list exceeds the size limit")
        record = sources.freeze(_raw(root, vote), body, dict(url=SANCTUM_LIST, method="GET", utc=_now(), http=status))
        rows = listed_pools(body.decode("utf-8"), vote) if status == 200 else None
    except (ValueError, TypeError, AttributeError) as exc:
        raise OSError("The liquid staking token list could not be read") from exc
    if rows is None:
        raise OSError("The liquid staking token list is unavailable")
    save_json(child(_dir(root, vote), _LIST), record)
    return rows


def saved_list(root, vote):
    """The listed pools from the last saved Sanctum list, without reading the network."""
    path = child(_dir(root, vote), _LIST)
    if not path.exists():
        return []
    record = json.loads(path.read_bytes())
    return listed_pools(checked_blob(_raw(root, vote), None, record["sha256"]).decode("utf-8"), vote)


# Saved pools

def pools(root, vote):
    path = child(_dir(root, vote), _POOLS)
    return json.loads(path.read_bytes()) if path.exists() else []


def _account(raw, archive, address, call):
    result, _ = call(raw, archive, "getAccountInfo", [address, {"encoding": "base64", "commitment": "finalized"}])
    value = result.get("value") if isinstance(result, dict) else None
    require(isinstance(value, dict), "Account not found")
    data, encoding = value["data"]
    require(encoding == "base64", "Unexpected account encoding")
    return value["owner"], base64.b64decode(data, validate=True)


def account_reader(root, vote, *, call=_rpc):
    """A ``read_account`` for ``save_pool``: address -> (owner program, account bytes), frozen as read."""
    raw = _raw(root, vote)
    return lambda address: _account(raw, [], address, call)


def _snapshot(entries, vote, epoch):
    single = len(entries) == 1 and entries[0]["vote"] == vote
    return dict(epoch=epoch, validators=len(entries), single=single, utc=_now())


def _read_pool(read_account, pool, program=None):
    owner, data = read_account(pool)
    require(owner in POOL_PROGRAMS and owner == (program or owner), UNSUPPORTED_POOL)
    state = decode_pool(data)
    list_owner, list_data = read_account(state["validator_list"])
    require(list_owner == owner, UNSUPPORTED_POOL)
    return owner, state, decode_validator_list(list_data)


def _pool_state(root, vote, pool):
    return _load(root, vote, f"pool-{pool}.json", dict(vote=vote, pool=pool)) or dict(
        vote=vote, pool=pool, snapshots=[], epochs={}, points={}, sources=[])


def save_pool(root, vote, pool, *, read_account):
    """Add a pool after checking that its validator list holds exactly this vote account."""
    vote, pool = public_key(vote), public_key(pool)
    saved = pools(root, vote)
    require(pool not in {row["pool"] for row in saved}, DUPLICATE)
    try:
        program, state, entries = _read_pool(read_account, pool)
    except ValueError:
        raise ValueError(UNSUPPORTED_POOL) from None
    snapshot = _snapshot(entries, vote, state["last_update_epoch"])
    require(snapshot["single"], REFUSAL)
    listed = {row["pool"]: row["name"] for row in saved_list(root, vote)}
    row = dict(pool=pool, program=program, mint=state["pool_mint"], reserve=state["reserve_stake"],
               name=listed.get(pool) or f"Stake pool {pool[:4]}…{pool[-4:]}",
               validator_seed=entries[0]["validator_seed"], added_utc=_now())
    pool_state = _pool_state(root, vote, pool)
    pool_state["snapshots"].append(snapshot)
    _store(root, vote, f"pool-{pool}.json", pool_state)
    save_json(child(_dir(root, vote), _POOLS), saved + [row])
    return row


def remove_pool(root, vote, pool):
    """Stop counting a pool. Its saved evidence stays."""
    save_json(child(_dir(root, vote), _POOLS), [row for row in pools(root, vote) if row["pool"] != pool])


def _supported(snapshots, epoch):
    """A pool counts until the last single-validator reading before the first reading with other validators."""
    other = [s["epoch"] for s in snapshots if not s["single"]]
    if not other:
        return True
    single = [s["epoch"] for s in snapshots if s["single"] and s["epoch"] < min(other)]
    return bool(single) and epoch <= max(single)


def capture_pool_history(root, vote, epochs, *, call=_rpc, pause=time.sleep):
    """Read each saved pool's validator list and its stake on this validator for the epochs not yet recorded."""
    raw, gaps, epochs = _raw(root, vote), 0, sorted(set(epochs))
    for row in pools(root, vote):
        state = _pool_state(root, vote, row["pool"])
        archive = state["sources"]
        try:
            _, pool_account, entries = _read_pool(lambda a: _account(raw, archive, a, call), row["pool"], row["program"])
            snapshot = _snapshot(entries, vote, pool_account["last_update_epoch"])
            last = state["snapshots"][-1] if state["snapshots"] else {}
            if [last.get(k) for k in ("epoch", "validators", "single")] != [snapshot[k] for k in ("epoch", "validators", "single")]:
                state["snapshots"].append(snapshot)
        except RPC_ERRORS:
            pass
        address = validator_stake_address(row["pool"], vote, row["validator_seed"], row["program"])
        todo = [e for e in epochs if state["epochs"].get(str(e), {}).get("coverage") not in _FINAL]
        found = {}
        if todo:
            try:
                facts = stake_account_facts(raw, archive, address, call=call)
                require(facts["voter"] == vote, "The pool's stake account delegates elsewhere")
                found = {e: rows[address] for e, rows in
                         pool_stake_history(raw, archive, {address: facts}, todo, call=call, pause=pause).items()}
            except RPC_ERRORS:
                found = {e: dict(coverage=FAILED, lamports=None) for e in todo}
        for epoch, entry in found.items():
            # A failed read never replaces what an earlier read found.
            if entry["coverage"] != FAILED or str(epoch) not in state["epochs"]:
                state["epochs"][str(epoch)] = entry
        state["address"] = address
        gaps += sum(state["epochs"][str(e)]["coverage"] not in _FINAL for e in epochs)
        _store(root, vote, f"pool-{row['pool']}.json", state)
    return dict(gaps=gaps)


# Rate points

def _token_amount(meta, field, index, mint):
    rows = [r for r in meta[field] if r["accountIndex"] == index]
    if not rows:
        return 0
    require(len(rows) == 1 and rows[0]["mint"] == mint, "Token account mint changed")
    return sources.bot_units(rows[0]["uiTokenAmount"]["amount"])


def withdraw_sol_rate(tx, pool_row):
    """SOL per token paid by the one WithdrawSol in a transaction, or None when it can't be read cleanly."""
    try:
        meta, message = tx["meta"], tx["transaction"]["message"]
        if meta["err"] is not None:
            return None
        keys = [key["pubkey"] for key in message["accountKeys"]]
        inner = [i for group in meta.get("innerInstructions") or [] for i in group["instructions"]]
        calls = [i for i in [*message["instructions"], *inner]
                 if i.get("programId") == pool_row["program"] and (i.get("accounts") or [None])[0] == pool_row["pool"]]
        if len(calls) != 1:
            return None
        accounts, data = calls[0]["accounts"], decode58(calls[0]["data"])
        if (len(data) != 9 or data[0] != WITHDRAW_SOL or len(accounts) < 8 or accounts[4] != pool_row["reserve"]
                or accounts[7] != pool_row["mint"] or accounts[3] == accounts[6]):
            return None
        reserve, mint = keys.index(pool_row["reserve"]), pool_row["mint"]
        paid = meta["preBalances"][reserve] - meta["postBalances"][reserve]
        user, fees = keys.index(accounts[3]), keys.index(accounts[6])
        spent = _token_amount(meta, "preTokenBalances", user, mint) - _token_amount(meta, "postTokenBalances", user, mint)
        fee = _token_amount(meta, "postTokenBalances", fees, mint) - _token_amount(meta, "preTokenBalances", fees, mint)
        burned = spent - fee
        if spent != int.from_bytes(data[1:], "little") or fee < 0 or burned <= 0 or paid <= 0:
            return None
        return Decimal(paid) / Decimal(burned)
    except PARSE_ERRORS:
        return None


def _withdraw_point(raw, archive, row, pool_row, call):
    """The WithdrawSol rate in one reserve transaction, or None. Network failures propagate."""
    try:
        tx, _ = call(raw, archive, "getTransaction", [_signature(row["signature"]), TX_OPTIONS])
        require(tx["slot"] == row["slot"] and tx["transaction"]["signatures"][0] == row["signature"],
                "Transaction identity mismatch")
    except PARSE_ERRORS:
        return None
    return withdraw_sol_rate(tx, pool_row)


def rate_points(raw, archive, pool_row, epochs, *, call=_rpc, known=(), scan=None):
    """(epoch, SOL per token): today's exact rate from the pool account, and at most one WithdrawSol point per
    epoch in the period ± 1 epoch that ``known`` does not already hold. ``scan`` (a dict, updated in place)
    keeps the reserve signature cursor, so each fetch carries on further back from where the last one stopped."""
    owner, data = _account(raw, archive, pool_row["pool"], call)
    state = decode_pool(data)
    require(owner == pool_row["program"] and state["reserve_stake"] == pool_row["reserve"]
            and state["pool_mint"] == pool_row["mint"], "The stake pool's accounts changed")
    scan = {} if scan is None else scan
    epochs, points = sorted(set(epochs)), {}
    if epochs:
        wanted = set(range(epochs[0] - 1, epochs[-1] + 2)) - set(known)
        low = (epochs[0] - 1) * SLOTS
        tried, reads, stop = {}, 0, False
        for _ in range(RATE_PAGES):
            passed = scan.get("oldest_slot") is not None and scan["oldest_slot"] < low
            if stop or passed or scan.get("ended") or not wanted - set(points) or reads >= RATE_READS:
                break
            before = scan.get("cursor")
            options = dict(commitment="finalized", limit=PAGE_SIZE, **({"before": before} if before else {}))
            rows, _ = call(raw, archive, "getSignaturesForAddress", [pool_row["reserve"], options])
            require(isinstance(rows, list), "Invalid signature page")
            if not rows:
                scan["ended"] = True
                break
            for row in rows:
                if reads >= RATE_READS:
                    break
                epoch = row["slot"] // SLOTS
                if (row.get("err") is None and epoch in wanted and epoch not in points
                        and tried.get(epoch, 0) < RATE_TRIES):
                    tried[epoch], reads = tried.get(epoch, 0) + 1, reads + 1
                    try:
                        rate = _withdraw_point(raw, archive, row, pool_row, call)
                    except (OSError, HTTPException):
                        stop = True        # the cursor stays here, so the next fetch reads this row again
                        break
                    if rate is not None:
                        points[epoch] = rate
                scan.update(cursor=row["signature"], oldest_slot=row["slot"])
    if state["pool_token_supply"]:
        points[state["last_update_epoch"]] = Decimal(state["total_lamports"]) / Decimal(state["pool_token_supply"])
    return sorted(points.items())


def rate_at(points, epoch):
    """Linear between points, flat before the first and after the last; None without points."""
    points = sorted(dict(points).items())
    if not points:
        return None
    if epoch <= points[0][0]:
        return points[0][1]
    for (e0, r0), (e1, r1) in zip(points, points[1:]):
        if epoch <= e1:
            return r0 + (r1 - r0) * (epoch - e0) / (e1 - e0)
    return points[-1][1]


def capture_rate_points(root, vote, epochs, *, call=_rpc):
    """Extend each saved pool's rate points for the period, carrying the reserve scan on from its saved cursor.
    A pool counts one gap when its reads fail or no exact point lies in the period ± 1 epoch."""
    raw, gaps, epochs = _raw(root, vote), 0, sorted(set(epochs))
    for row in pools(root, vote):
        state = _pool_state(root, vote, row["pool"])
        failed = False
        try:
            found = rate_points(raw, state["sources"], row, epochs, call=call, known=[int(e) for e in state["points"]],
                                scan=state.setdefault("rate_scan", {}))
        except RPC_ERRORS:
            failed, found = True, []
        state["points"].update({str(epoch): str(rate) for epoch, rate in found})
        span = range(epochs[0] - 1, epochs[-1] + 2) if epochs else range(0)
        gaps += failed or not any(int(e) in span for e in state["points"])
        _store(root, vote, f"pool-{row['pool']}.json", state)
    return dict(gaps=gaps)


def rate_basis(points, epoch):
    """How ``rate_at`` finds the epoch's rate: "exact", "interpolated" or EXTENDED (flat from the nearest point)."""
    epochs = sorted(dict(points))
    if not epochs:
        return None
    if epoch in epochs:
        return "exact"
    return "interpolated" if epochs[0] < epoch < epochs[-1] else EXTENDED


# Wallet token history

def token_account(owner, mint):
    """The owner's associated token account for the mint."""
    seeds = [decode58(public_key(owner)), decode58(TOKEN), decode58(public_key(mint))]
    return find_program_address(seeds, ASSOCIATED_TOKEN)[0]


def _signatures(raw, state, call, options):
    rows, _ = call(raw, state["sources"], "getSignaturesForAddress",
                   [state["account"], dict(commitment="finalized", limit=PAGE_SIZE, **options)])
    require(isinstance(rows, list) and len(rows) <= PAGE_SIZE, "Invalid signature page")
    floor = utc(state["floor"])
    for row in rows:
        signature = _signature(row["signature"])
        require(type(row["slot"]) is int and row["slot"] >= 0, "Invalid signature slot")
        known = signature in state["transactions"] or signature in _unreadable(state)
        if row["err"] is None and not known and (row["blockTime"] is None or _block_date(row["blockTime"]) >= floor):
            state["pending"].setdefault(signature, {k: row[k] for k in ("signature", "slot", "blockTime")})
    return rows


def _scan_tokens(raw, state, call):
    """Page back to the floor, then on later fetches forward to the newest. True once both are complete."""
    if state["scan_state"] != "in progress":
        top, before = None, None
        for _ in range(TOKEN_PAGES):
            options = dict({"until": state["newest"]} if state["newest"] else {}, **({"before": before} if before else {}))
            rows = _signatures(raw, state, call, options)
            top = top or (rows[0]["signature"] if rows else None)
            if len(rows) < PAGE_SIZE:
                state["newest"] = top or state["newest"]
                return True
            before = rows[-1]["signature"]
        return False
    for _ in range(TOKEN_PAGES):
        rows = _signatures(raw, state, call, {"before": state["cursor"]} if state["cursor"] else {})
        if not state["cursor"] and rows:
            state["newest"] = rows[0]["signature"]
        if not rows:
            state["scan_state"] = "archive ended"
            return True
        state["cursor"] = rows[-1]["signature"]
        if rows[-1]["blockTime"] is not None and _block_date(rows[-1]["blockTime"]) < utc(state["floor"]):
            state["scan_state"] = "reached start"
            return True
    return False


def _read_tokens(raw, state, call):
    pending = sorted(state["pending"].values(), key=lambda row: (row.get("attempts", 0), -row["slot"]))
    for row in pending[:TOKEN_READS]:
        signature = row["signature"]
        try:
            tx, digest = call(raw, state["sources"], "getTransaction", [signature, TX_OPTIONS])
            require(tx["slot"] == row["slot"] and tx["transaction"]["signatures"][0] == signature
                    and tx["meta"]["err"] is None, "Token transaction mismatch")
            before, after = token_balances(tx, state["account"], state["mint"], state["wallet"])
            timestamp = _block_date(tx["blockTime"]).isoformat()
        except (OSError, HTTPException):   # a failed connection isn't a try: the transaction stays pending
            break
        except PARSE_ERRORS:
            row["attempts"] = row.get("attempts", 0) + 1
            if row["attempts"] >= TOKEN_TRIES:   # given up: its span of the balance stays unknown (see _held)
                state.setdefault("unreadable", {})[signature] = state["pending"].pop(signature)
            continue
        state["transactions"][signature] = dict(signature=signature, slot=row["slot"], timestamp=timestamp,
                                                before=before, after=after, evidence=digest)
        del state["pending"][signature]


def _current_balance(raw, state, call):
    result, _ = call(raw, state["sources"], "getAccountInfo",
                     [state["account"], {"encoding": "jsonParsed", "commitment": "finalized"}])
    value = result["value"]
    if value is None:
        return 0
    info = value["data"]["parsed"]["info"]
    require(info["mint"] == state["mint"] and info["owner"] == state["wallet"], "Token account mint or owner changed")
    return sources.bot_units(info["tokenAmount"]["amount"])


def _floor(profile, wallet, history):
    scope = wallet_scope(profile, wallet)
    if not scope:
        return None
    start = utc(scope[0] + "T00:00:00Z")
    starts = [utc(e["start"]) for e in history["epochs"] if utc(e["end"]) > start]
    return min(starts).isoformat() if starts else None


def capture_wallet_tokens(root, profile, history, *, call=_rpc):
    """Scan each registered wallet's token account for every saved pool from the period's first epoch.
    A wallet whose history is not yet complete counts as one gap."""
    vote, gaps = profile["vote"], 0
    raw = _raw(root, vote)
    for wallet in wallets(root, vote):
        floor = _floor(profile, wallet, history)
        if floor is None:
            continue
        for row in pools(root, vote):
            scope = dict(vote=vote, wallet=wallet["address"], mint=row["mint"])
            name = f"{wallet['address']}-{row['mint']}.json"
            state = _load(root, vote, name, scope) or dict(
                scope, account=token_account(wallet["address"], row["mint"]), floor=floor, scan_state="in progress",
                cursor=None, newest=None, pending={}, transactions={}, sources=[], balance=None, checked_utc=None)
            if utc(floor) < utc(state["floor"]):
                state["floor"] = floor
                state["scan_state"] = "in progress" if state["scan_state"] == "reached start" else state["scan_state"]
            started = _now()
            try:
                complete = _scan_tokens(raw, state, call)
                _read_tokens(raw, state, call)
                if complete and not state["pending"] and not state["transactions"]:
                    state["balance"] = _current_balance(raw, state, call)
            except RPC_ERRORS:
                complete = False
            if complete and not state["pending"]:
                state["checked_utc"] = started
            if not (complete and not state["pending"]) or _unreadable(state):
                gaps += 1
            _store(root, vote, name, state)
    return dict(gaps=gaps)


def _unreadable(state):
    return state.get("unreadable", {})


def _unknown_spans(state, rows):
    """Where an unreadable transaction leaves the balance unknown: from its block time (from the last readable
    transaction before it when it has none, or from the floor when none was read before it) to the next
    readable transaction, or for good when there is none."""
    spans = []
    for bad in _unreadable(state).values():
        earlier = [utc(r["timestamp"]) for r in rows if r["slot"] < bad["slot"]]
        later = [utc(r["timestamp"]) for r in rows if r["slot"] > bad["slot"]]
        low = utc(state["floor"]) if not earlier else (
            _block_date(bad["blockTime"]) if bad["blockTime"] is not None else earlier[-1])
        spans.append((low, later[0] if later else None))
    return spans


def _held(state, start, end):
    """Lowest token balance across [start, end), or None when the saved history does not cover it."""
    if not state or not state.get("checked_utc") or state["pending"] or state["scan_state"] == "in progress":
        return None
    if start < utc(state["floor"]) or end > utc(state["checked_utc"]):
        return None
    rows = sorted(state["transactions"].values(), key=lambda row: (row["slot"], row["timestamp"]))
    if any(low < end and (high is None or high > start) for low, high in _unknown_spans(state, rows)):
        return None
    skipped = [bad["slot"] for bad in _unreadable(state).values()]
    if any(row["before"] != prior["after"] and utc(row["timestamp"]) < end
           and not any(prior["slot"] <= slot <= row["slot"] for slot in skipped) for prior, row in zip(rows, rows[1:])):
        return None
    if not rows:
        return state["balance"]
    opening = [row["after"] for row in rows if utc(row["timestamp"]) <= start]
    held = opening[-1] if opening else rows[0]["before"]
    return min([held] + [row["after"] for row in rows if start < utc(row["timestamp"]) < end])


def wallet_amount(tokens, rate, pool_total):
    """Tokens × rate, rounded half up to the lamport and capped at the pool's stake; None when that is unknown."""
    if pool_total is None:
        return None
    return min(int((Decimal(tokens) * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP)), pool_total)


def _pool_total(state, epoch):
    if not _supported(state["snapshots"], epoch):
        return None, UNSUPPORTED
    entry = state["epochs"].get(str(epoch))
    return (entry["lamports"], entry["coverage"]) if entry else (None, MISSING)


def lst_estimates(root, profile, history):
    """Per epoch: the saved pools' stake on this validator, each registered wallet's estimated share, and
    ``rate_basis`` (the weakest of "exact", "interpolated" and EXTENDED over the pools). Reads saved data only.
    Every registered wallet is estimated whatever its ownership dates: the stake model's ``provider_report``
    applies them, leaving out epochs outside the declared period and leaving part-owned epochs unknown."""
    vote = profile["vote"]
    saved = pools(root, vote)
    if not saved:
        return {e["epoch"]: dict(pool_total=0, pool_coverage=ABSENT, wallets={}, rate_basis=None)
                for e in history["epochs"]}
    registry = [w["address"] for w in wallets(root, vote)]
    inputs = []
    for row in saved:
        state = _pool_state(root, vote, row["pool"])
        points = [(int(epoch), Decimal(rate)) for epoch, rate in state["points"].items()]
        tokens = {w: _load(root, vote, f"{w}-{row['mint']}.json", dict(vote=vote, wallet=w, mint=row["mint"]))
                  for w in registry}
        inputs.append((state, points, tokens))
    result = {}
    for entry in history["epochs"]:
        epoch, start, end = entry["epoch"], utc(entry["start"]), utc(entry["end"])
        totals, coverages, bases, held = [], set(), set(), {}
        for state, points, tokens in inputs:
            total, coverage = _pool_total(state, epoch)
            totals.append(total)
            coverages.add(coverage)
            rate = rate_at(points, epoch)
            bases.add(rate_basis(points, epoch))
            if total is None or rate is None:
                continue
            for wallet, token_state in tokens.items():
                amount = _held(token_state, start, end)
                if amount is not None:
                    held[wallet] = held.get(wallet, 0) + wallet_amount(amount, rate, total)
        result[epoch] = dict(pool_total=None if None in totals else sum(totals),
                             pool_coverage=next(c for c in _WORST_FIRST if c in coverages), wallets=held,
                             rate_basis=next((b for b in (EXTENDED, "interpolated", "exact") if b in bases), None))
    return result
