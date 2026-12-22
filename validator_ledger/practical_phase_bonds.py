"""Phase bonds found by validator identity: capture, the operator's choices and USD per month.

Every chain read is frozen with its request. ``bonds`` and ``bond_usd_by_month`` read only what was saved."""
import base64
import json
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException

from . import practical_stake_sources as sources
from . import validator_info
from .allocation import months
from .amounts import require
from .claims import public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .phase_bonds import JPHASE, PROGRAM, bond_events, bond_filters, classify, decode_bond
from .practical_directed_history import PARSE_ERRORS, RPC_ERRORS, _block_date, _rpc, _signature
from .practical_lst import SLOTS, rate_points
from .practical_stake import wallets
from .stake_pools import EXTENDED, rate_at, rate_basis

PAGE_SIZE = 1000
BOND_PAGES = 2      # signature pages per bond per fetch
BOND_READS = 20     # transactions read per bond per fetch
BOND_TRIES = 3      # reads of one transaction before it is recorded as unreadable
TX_OPTIONS = dict(encoding="jsonParsed", commitment="finalized", maxSupportedTransactionVersion=0)
UNIT = Decimal(10**9)
_STATE, _CHOICES, _CHECK = "phase-bonds.json", "choices.json", "check.json"
NOT_READ = "The chain couldn’t be read"
INCOMPLETE = "Some bond transactions are still to be read"
RATES_PENDING = "Some jphaseLST rates are still to be read"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _dir(root, vote):
    return sources.folder(root, vote, "phase-bonds")


def _raw(root, vote):
    return sources.folder(root, vote, "raw")


class DamagedSave(ValueError):
    """A saved Phase bond file that can't be read. It is left as it is, so a backup can replace it."""

    def __init__(self, name=_STATE):
        super().__init__(f"The saved file {name} couldn’t be read")


def _home(root, vote):
    """The bond folder's path, without creating it."""
    return Path(root).expanduser() / "practical-stake" / public_key(vote) / "phase-bonds"


def saved(root, vote):
    """Whether a capture has saved bond state, checked without creating any folder."""
    return (_home(root, vote) / _STATE).exists()


def _checked(root, vote, started, problem=""):
    """Record when the last check ran and whether it worked. No amounts: only the time and the problem."""
    save_json(child(_dir(root, vote), _CHECK), dict(checked_utc=started, ok=not problem, problem=problem))


def last_check(root, vote):
    """The last check's record, or None before the first. A damaged record raises DamagedSave."""
    path = _home(root, vote) / _CHECK
    if not path.exists():
        return None
    try:
        check = json.loads(path.read_text(encoding="utf-8"))
        require(isinstance(check, dict) and type(check.get("ok")) is bool and isinstance(check.get("problem"), str),
                "Invalid check record")
    except (OSError, ValueError) as exc:
        raise DamagedSave(_CHECK) from exc
    return check


def _load(root, vote):
    """The saved state, or {} before the first capture. A damaged save raises DamagedSave."""
    path = child(_dir(root, vote), _STATE)
    if not path.exists():
        return {}
    try:
        data = json.loads(checked_blob(_raw(root, vote), None, json.loads(path.read_bytes())["evidence"]))
        require(data.get("vote") == vote, "Phase bond evidence scope mismatch")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DamagedSave() from exc
    return data


def _store(root, vote, data):
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    pin = sources.freeze(_raw(root, vote), body, {})["sha256"]
    save_json(child(_dir(root, vote), _STATE), {"evidence": pin})


def _identities(root, profile, history):
    saved = validator_info.read(root, vote=profile["vote"]) or {}
    found = {e.get("identity") for e in history.get("epochs", [])} | {saved.get("identity")}
    return sorted(public_key(i) for i in found if i)


def _lookup(raw, archive, identity, call):
    rows, digest = call(raw, archive, "getProgramAccounts",
                        [PROGRAM, dict(encoding="base64", commitment="finalized", filters=bond_filters(identity))])
    require(isinstance(rows, list), "Invalid program account list")
    for row in rows:
        account = row["account"]
        require(account["owner"] == PROGRAM and account["data"][1] == "base64", "Not a Phase bond account")
        bond = decode_bond(base64.b64decode(account["data"][0], validate=True))
        require(bond["identity"] == identity, "Phase bond for another identity")
        yield public_key(row["pubkey"]), dict(bond, evidence=digest)


def _scan(raw, archive, bond, call):
    """Queue the bond account's new successful transactions. True once the scan reached the oldest."""
    before, top, position = None, None, 0
    for _ in range(BOND_PAGES):
        options = dict(commitment="finalized", limit=PAGE_SIZE, **({"until": bond["newest"]} if bond["newest"] else {}),
                       **({"before": before} if before else {}))
        rows, _ = call(raw, archive, "getSignaturesForAddress", [bond["account"], options])
        require(isinstance(rows, list) and len(rows) <= PAGE_SIZE, "Invalid signature page")
        for row in rows:
            signature, position = _signature(row["signature"]), position + 1   # newest first: a higher one is older
            if row["err"] is None and signature not in bond["read"] and signature not in bond["unreadable"]:
                require(type(row["slot"]) is int and (row["blockTime"] is None or type(row["blockTime"]) is int),
                        "Invalid signature row")
                bond["pending"].setdefault(signature, dict(slot=row["slot"], at=row["blockTime"], attempts=0,
                                                                position=position))
        top = top or (rows[0]["signature"] if rows else None)
        if len(rows) < PAGE_SIZE:
            bond["newest"] = top or bond["newest"]
            return True
        before = rows[-1]["signature"]
    return False


def _read(raw, archive, bond, call):
    pending = bond["pending"]
    for signature in sorted(pending, key=lambda s: (pending[s]["attempts"], pending[s]["slot"]))[:BOND_READS]:
        try:
            tx, digest = call(raw, archive, "getTransaction", [signature, TX_OPTIONS])
            require(tx["transaction"]["signatures"][0] == signature and tx["meta"]["err"] is None,
                    "Phase bond transaction mismatch")
            events = bond_events(tx, bond["account"], bond["wallet"])
        except (OSError, HTTPException):   # a failed connection isn't a try: the transaction stays pending
            raise
        except PARSE_ERRORS:
            pending[signature]["attempts"] += 1
            if pending[signature]["attempts"] >= BOND_TRIES:   # given up: its month's deposit stays unknown
                bond["unreadable"][signature] = pending.pop(signature)
            continue
        order = dict(slot=pending[signature]["slot"], position=pending[signature].get("position", 0))
        bond["events"] += [dict(e, evidence=digest, **order) for e in events]
        bond["read"].append(signature)
        del pending[signature]


def _token_epochs(state):
    return sorted({e["slot"] // SLOTS for bond in state["bonds"].values() for e in bond["events"] if e.get("tokens")})


def _capture_rates(raw, archive, state, call):
    """SOL per jphaseLST for the epochs of token-paid events: the pool's rate today and earlier WithdrawSol points.
    Raises the chain errors; what was saved before stays."""
    epochs = _token_epochs(state)
    if not epochs:
        return
    rates = state.setdefault("rates", dict(points={}, scan={}))
    known = {int(e) for e in rates["points"]}
    found = rate_points(raw, archive, JPHASE, epochs, call=call, known=known, scan=rates["scan"])
    rates["points"].update({str(epoch): str(rate) for epoch, rate in found})


def capture_bonds(root, profile, history, *, call=_rpc):
    """Find the bonds backing the validator's identities and read each bond's transactions.

    A failed lookup leaves the saved state as it was. A bond whose history is incomplete keeps its earlier events."""
    vote = profile["vote"]
    raw, started, archive = _raw(root, vote), _now(), []
    try:
        state = _load(root, vote) or dict(vote=vote, bonds={}, sources=[], checked_utc=None)
    except DamagedSave as exc:   # left as it is and named; the rest of the fetch goes on
        _checked(root, vote, started, str(exc))
        return dict(found=0, unchecked=True, problem=str(exc))
    try:
        found = {}
        for identity in _identities(root, profile, history):
            found.update(_lookup(raw, archive, identity, call))
    except RPC_ERRORS:
        _checked(root, vote, started, NOT_READ)
        return dict(found=len(state["bonds"]), unchecked=True)
    for account, bond in found.items():   # a closed bond is no longer listed but keeps its saved row
        saved = state["bonds"].get(account)
        state["bonds"][account] = dict(saved or dict(account=account, events=[], read=[], pending={}, unreadable={},
                                                     newest=None, checked_utc=None), **bond)
    unchecked, problem = False, ""
    for bond in state["bonds"].values():
        try:
            complete = _scan(raw, archive, bond, call)
            _read(raw, archive, bond, call)
        except RPC_ERRORS:
            complete, problem = False, NOT_READ
        if complete and not bond["pending"]:
            bond["checked_utc"] = started
        if not (complete and not bond["pending"]) or bond["unreadable"]:
            unchecked = True
    try:
        _capture_rates(raw, archive, state, call)
    except RPC_ERRORS:   # token-paid amounts stay unknown until the pool can be read
        unchecked, problem = True, NOT_READ
    if _token_epochs(state) and not state.get("rates", {}).get("points"):
        unchecked, problem = True, problem or NOT_READ
    elif _token_epochs(state) and not state["rates"]["scan"].get("ended") and any(
            rate_basis(_points(state), epoch) == EXTENDED for epoch in _token_epochs(state)):
        unchecked, problem = True, problem or RATES_PENDING   # an older rate may still be found
    state["sources"] += archive
    state["checked_utc"] = None if unchecked else started
    _store(root, vote, state)
    _checked(root, vote, started, (problem or INCOMPLETE) if unchecked else "")
    return dict(found=len(state["bonds"]), unchecked=unchecked)


def _choices(root, vote):
    path = child(_dir(root, vote), _CHOICES)
    if not path.exists():
        return {}
    try:
        choices = json.loads(path.read_text(encoding="utf-8"))
        require(isinstance(choices, dict) and all(type(v) is bool for v in choices.values()), "Invalid choices")
    except (OSError, ValueError) as exc:
        raise DamagedSave(_CHOICES) from exc
    return choices


def save_choice(root, vote, account, mine):
    """Save the operator's answer for one found bond: True counts it, False leaves it out."""
    require(public_key(account) in _load(root, vote).get("bonds", {}), "No Phase bond found at this address")
    choices = dict(_choices(root, vote), **{account: bool(mine)})
    save_json(child(_dir(root, vote), _CHOICES), choices)


def _owned(registry, wallet, stamp):
    day = _block_date(stamp).date().isoformat()
    return any(w["address"] == wallet and (w.get("start_date") or "") <= day
               and (not w.get("end_date") or day < w["end_date"]) for w in registry)


def _points(state):
    return [(int(e), Decimal(r)) for e, r in state.get("rates", {}).get("points", {}).items()]


def _valued(event, points):
    """The event with ``lamports`` as its whole SOL value: the SOL part plus its jphaseLST at the pool's rate for
    its epoch (``rate_basis`` says how that rate was found). None when tokens moved and no rate is known."""
    tokens = event.get("tokens") or 0
    if not tokens:
        return dict(event, sol_lamports=event["lamports"], tokens=0)
    epoch, rate = event["slot"] // SLOTS, rate_at(points, event["slot"] // SLOTS)
    value = None if rate is None else event["lamports"] + int((tokens * rate).to_integral_value())
    return dict(event, sol_lamports=event["lamports"], lamports=value, rate_basis=rate_basis(points, epoch))


def bonds(root, vote):
    """Saved bonds with their events and status: confirmed, rejected or unconfirmed."""
    choices, registry = _choices(root, vote), wallets(root, vote)
    state, rows = _load(root, vote), []
    points = _points(state)
    for bond in sorted(state.get("bonds", {}).values(), key=lambda b: b["account"]):
        events = [_valued(e, points) for e in classify(bond["events"])]
        posted = [e["at"] for e in events if e["kind"] == "posted"]
        choice = choices.get(bond["account"])
        status = ("confirmed" if choice is True else "rejected" if choice is False
                  else "confirmed" if posted and all(_owned(registry, bond["wallet"], p) for p in posted)
                  else "unconfirmed")
        rows.append(dict(account=bond["account"], wallet=bond["wallet"], identity=bond["identity"],
                         tokens=bond["tokens"], events=events, status=status, choice=choice,
                         checked_utc=bond["checked_utc"],
                         pending=[r["at"] for r in bond["pending"].values()],
                         unreadable=[r["at"] for r in bond["unreadable"].values()]))
    return rows


def _prices(root, hourly):
    """The SOL/USD close for a timestamp's hour, from ``hourly`` or else the saved prices for that month."""
    from .practical_market_prices import snapshot
    other = {}

    def price(stamp):
        at = stamp // 3600 * 3600
        quote = hourly.get(at)
        if quote is None:
            month = _block_date(at).strftime("%Y-%m")
            if month not in other:
                other[month] = (snapshot(root, month, month) or {}).get("hourly", {})
            quote = other[month].get(at)
        return Decimal(quote["price"]) if quote and quote.get("status") in ("observed", "carried") else None
    return price


def _usd(lamports, price):
    return None if price is None else Decimal(lamports) * price / UNIT


def bond_usd_by_month(root, profile, hourly):
    """Confirmed bonds' USD per month in the period: postings positive, refunds negative, None when unpriced.

    A refund up to its round's posted amount is valued at that posting's price; any excess at its own. A new
    posting starts a new round: what the last round didn't get back stays spent."""
    period, result, price_at = set(months(profile["start_month"], profile["end_month"])), {}, _prices(root, hourly)
    for bond in bonds(root, profile["vote"]):
        if bond["status"] != "confirmed":
            continue
        lots = []   # [lamports still posted, posting price]
        for event in bond["events"]:
            if event["elsewhere"]:
                continue
            price, left = price_at(event["at"]), event["lamports"]
            if event["kind"] == "posted":   # a new round: the last one's leftover stays spent
                lots = [[left, price]]
            if event["kind"] == "unrecognised" or left is None:   # never counted, or unvalued: its month is unknown
                usd = None
            elif event["kind"] == "posted":
                usd = _usd(left, price)
            elif lots and lots[0][0] is None:   # its round's posting has no value, so neither has the refund
                usd, lots = None, []
            else:
                usd = Decimal(0)
                while left and lots:
                    used = min(left, lots[0][0])
                    usd = None if usd is None or lots[0][1] is None else usd - _usd(used, lots[0][1])
                    left, lots[0][0] = left - used, lots[0][0] - used
                    if not lots[0][0]:
                        lots.pop(0)
                if left:
                    usd = None if usd is None or price is None else usd - _usd(left, price)
            month = _block_date(event["at"]).strftime("%Y-%m")
            if month in period:
                so_far = result.get(month, Decimal(0))
                result[month] = None if usd is None or so_far is None else so_far + usd
        for stamp in bond["pending"] + bond["unreadable"]:   # a transaction not yet read leaves its month unknown
            hit = period if stamp is None else {_block_date(stamp).strftime("%Y-%m")} & period
            result.update(dict.fromkeys(hit))
    return result


def bond_lamports_by_month(root, profile):
    """Confirmed bonds' lamports per month in the period: postings out positive, refunds to the wallet negative.

    A refund paid elsewhere counts nothing; an unrecognised transaction or one not yet read leaves its month None."""
    vote, period, result = profile["vote"], set(months(profile["start_month"], profile["end_month"])), {}
    if not saved(root, vote):
        return result
    for bond in bonds(root, vote):
        if bond["status"] != "confirmed":
            continue
        for event in bond["events"]:
            month = _block_date(event["at"]).strftime("%Y-%m")
            if event["elsewhere"] or month not in period:
                continue
            amount = None if event["kind"] == "unrecognised" or event["lamports"] is None else \
                event["lamports"] if event["kind"] == "posted" else -event["lamports"]
            so_far = result.get(month, 0)
            result[month] = None if amount is None or so_far is None else so_far + amount
        for stamp in bond["pending"] + bond["unreadable"]:
            hit = period if stamp is None else {_block_date(stamp).strftime("%Y-%m")} & period
            result.update(dict.fromkeys(hit))
    return result


def receipt(root, vote):
    """What a statement receipt pins of the bonds: each bond's events with the digest of the response each came
    from, the transactions not yet read, and the operator's choices. Stable across fetches that find nothing new.
    None before a capture; a damaged file is named, so the receipt still differs from a sound one."""
    if not saved(root, vote):
        return None
    try:
        state, choices = _load(root, vote), _choices(root, vote)
    except DamagedSave as exc:
        return dict(damaged=str(exc))
    points = _points(state)
    def pinned(bond):   # each token amount with the rate it was valued at and how that rate was found
        rates = [[e["signature"], str(rate_at(points, e["slot"] // SLOTS)), rate_basis(points, e["slot"] // SLOTS)]
                 for e in sorted(bond["events"], key=lambda e: e["signature"]) if e.get("tokens")]
        return dict(account=bond["account"], wallet=bond["wallet"], identity=bond["identity"], rates=rates,
                    events=sorted(bond["events"], key=lambda e: (e["at"], e["signature"])),
                    pending=sorted(bond["pending"]), unreadable=sorted(bond["unreadable"]))
    return dict(choices=choices, bonds=[pinned(b) for b in sorted(state["bonds"].values(), key=lambda b: b["account"])])
