"""Marinade's published auction results: the validator's bond per epoch and the Stake Matching that depends on
the operator.

Every response is frozen with its request before anything is derived from it. ``capture_auctions`` is the only
function that reads the network; the others read what it saved."""
import gzip
import io
import json
import re
import zlib
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from . import practical_stake_sources as sources
from .capture import _NoRedirect
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .amounts import require

BOND_PROVIDER = "Marinade bond"
SOURCE = "Marinade auction results"
MATCHING_NOTE = "Marinade's allocation rules do not fully match its documentation."
FIRST_MATCHING_AUCTION = 817
# The Git Trees API lists the whole folder in one response, or says it was cut short ("truncated").
AUCTIONS_INDEX = "https://api.github.com/repos/marinade-finance/ds-sam-pipeline/git/trees/main:auctions"
_AUCTIONS = "https://raw.githubusercontent.com/marinade-finance/ds-sam-pipeline/main/auctions/{folder}/"
RESULTS = _AUCTIONS + "outputs/results.json"
CONFIG = _AUCTIONS + "inputs/config.json"
UNPACKED_LIMIT = 32_000_000   # the most a gzip response may expand to, as evidence screening allows
# The coverage words of practical_multi_stake.COVERAGE. Importing that module here would make a cycle once
# the stake model reads these figures; a test checks the words still match.
RECORD, ABSENT, MISSING, FAILED = "historical record", "confirmed absent", "missing history", "retrieval failed"
MATCHING_KEYS = ("unprotectedDelegatedStakeDec", "unprotectedFoundationStakeDec",
                 "minUnprotectedStakeToDelegateSol", "maxUnprotectedStakePerValidatorDec")
_SAVED, _NO_FILE = "saved", "no auction file"
_CHECKED = "index-read.json"   # the last complete index read; every saved auction follows one
_FOLDER = re.compile(r"([0-9]+)\.([0-9]+)")
# zlib.error is what a corrupt gzip body raises, when it is screened before saving or expanded to be read.
# It subclasses neither OSError nor ValueError, so both lists name it.
_REQUEST_ERRORS = (OSError, HTTPException, ValueError, zlib.error)
_PARSE_ERRORS = (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, EOFError, OSError, zlib.error)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _dir(root, vote):
    return sources.folder(root, vote, "marinade")


def _raw(root, vote):
    return sources.folder(root, vote, "raw")


def _name(epoch):
    return f"auction-{int(epoch)}.json"


def _state(root, vote, epoch):
    """The saved outcome for one epoch: status saved, no auction file or retrieval failed; {} when never checked."""
    path = child(_dir(root, vote), _name(epoch))
    if not path.exists():
        return {}
    pin = json.loads(path.read_bytes())["evidence"]
    data = json.loads(checked_blob(_raw(root, vote), None, pin))
    require((data.get("vote"), data.get("epoch")) == (vote, int(epoch)), "Marinade evidence scope mismatch")
    return data


def _store(root, vote, data):
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    pin = sources.freeze(_raw(root, vote), body, {})["sha256"]
    save_json(child(_dir(root, vote), _name(data["epoch"])), {"evidence": pin})


def _plain(value):
    """Published JSON numbers, parsed as Decimal, saved as exact decimal strings."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _request(url):
    return Request(url, headers={"User-Agent": "Validator-Ledger-public-history/1", "Accept-Encoding": "gzip"})


def _read(url):
    """GET one public URL, keeping the entity exactly as delivered (gzip where the server offers it)."""
    try:
        response = build_opener(_NoRedirect).open(_request(url), timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read(24_000_001)


def _unpack(body):
    """A delivered entity as JSON text: gzip is expanded, but never past UNPACKED_LIMIT."""
    if not body.startswith(b"\x1f\x8b"):
        return body
    with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
        text = stream.read(UNPACKED_LIMIT + 1)
    require(len(text) <= UNPACKED_LIMIT, "Response expands past the size limit")
    return text


def _decode(body):
    return json.loads(_unpack(body), parse_float=Decimal, parse_int=Decimal)


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise TypeError("Amounts must be decimal strings, integers or Decimals")
    number = Decimal(value)
    require(number.is_finite(), "Amount is not a finite number")
    return number


def sol_lamports(text):
    """Exact lamports from a decimal string, an integer or a Decimal (a parsed JSON number), rounded half up."""
    return int((_decimal(text) * 10**9).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def auction_for_epoch(folders, epoch):
    """The ``<epoch>.<slot>`` folder for this epoch with the highest slot, or None."""
    found = [(int(m.group(2)), name) for name in folders for m in [_FOLDER.fullmatch(name)]
             if m and int(m.group(1)) == int(epoch)]
    return max(found)[1] if found else None


def _fetch(raw, read, url):
    """Read and freeze one URL. Returns (record, body); body is None unless the answer was a usable 200."""
    record = dict(url=url, method="GET", utc=_now(), http=None)
    try:
        status, body = read(url)
        record["http"] = status
        require(len(body) <= 24_000_000, "Response exceeds size limit")
        record = sources.freeze(raw, body, record)
    except _REQUEST_ERRORS as exc:
        record["error"] = type(exc).__name__
        return record, None
    return record, body if status == 200 else None


def _index(raw, read):
    """Folder names from one listing, or None when the listing failed or may be incomplete."""
    record, body = _fetch(raw, read, AUCTIONS_INDEX)
    if body is None:
        return record, None
    try:
        listing = _decode(body)
        require(isinstance(listing, dict) and isinstance(listing["tree"], list), "Unsupported auction index")
        require(listing.get("truncated") is False, "The auction index was cut short")
        names = [row["path"] for row in listing["tree"] if row.get("type") == "tree"]
        require(all(isinstance(name, str) for name in names), "Unsupported auction index")
    except _PARSE_ERRORS as exc:
        record["rejected"] = str(exc)
        return record, None
    return record, names


def _parse_results(body, vote, epoch):
    data = _decode(body)
    data = data.get("auctionData", data)
    require(isinstance(data["validators"], list), "Unsupported auction results")
    if "epoch" in data:
        require(int(data["epoch"]) == int(epoch), "Auction results belong to another epoch")
    mine = [row for row in data["validators"] if row["voteAccount"] == vote]
    require(len(mine) <= 1, "The validator appears twice in the auction results")
    amounts = data["stakeAmounts"]
    require(isinstance(amounts, dict), "Unsupported auction stake amounts")
    return _plain(mine[0]) if mine else None, _plain(amounts)


def _parse_config(body):
    data = _decode(body)
    require(isinstance(data, dict), "Unsupported auction config")
    return {key: _plain(data[key]) for key in MATCHING_KEYS if key in data}


def _capture_one(root, vote, raw, read, epoch, folder_name, index_record):
    """Read one auction. Returns True when the results were saved; a failure never replaces a saved auction."""
    state = dict(vote=vote, epoch=epoch, status=_SAVED, folder=folder_name, sources=dict(index=index_record))
    record, body = _fetch(raw, read, RESULTS.format(folder=folder_name))
    state["sources"]["results"] = record
    try:
        require(body is not None, "Auction results unavailable")
        state["validator"], state["stake_amounts"] = _parse_results(body, vote, epoch)
    except _PARSE_ERRORS as exc:
        state.update(status=FAILED, reason=str(exc))
        if _state(root, vote, epoch).get("status") != _SAVED:
            _store(root, vote, state)
        return False
    record, body = _fetch(raw, read, CONFIG.format(folder=folder_name))
    state["sources"]["config"] = record
    if body is None and record["http"] in (404, 410):
        state.update(config={}, config_status="absent")
    else:
        try:
            require(body is not None, "Auction config unavailable")
            state.update(config=_parse_config(body), config_status="observed")
        except _PARSE_ERRORS as exc:
            state.update(config=None, config_status=FAILED, config_reason=str(exc))
    _store(root, vote, state)
    return True


def capture_auctions(root, vote, epochs, *, read=None):
    """Save this validator's auction entry, config and stake amounts for each epoch and the one before it.

    One index read, then a results and config read per auction not saved yet. ``read(url)`` returns
    (status, body) and defaults to a public reader that
    accepts gzip; entities are frozen exactly as delivered. Returns {"saved": n, "failed": [epoch...]}."""
    read = read or _read
    raw = _raw(root, vote)
    wanted = sorted({int(e) for e in epochs} | {int(e) - 1 for e in epochs})
    if not wanted:
        return {"saved": 0, "failed": []}
    index_record, folders = _index(raw, read)
    if not folders:   # an index listing no auctions at all confirms nothing, like one that couldn't be read
        folders = None
    else:
        save_json(child(_dir(root, vote), _CHECKED), index_record)
    saved, failed = 0, []
    for epoch in wanted:
        old = _state(root, vote, epoch)
        if folders is None:
            # Without a complete index nothing is confirmed missing; earlier outcomes stay.
            if old.get("status") not in (_SAVED, _NO_FILE):
                _store(root, vote, dict(vote=vote, epoch=epoch, status=FAILED, reason="Auction index unavailable",
                                        sources=dict(index=index_record)))
                failed.append(epoch)
            continue
        name = auction_for_epoch(folders, epoch)
        if name is None:
            if old.get("status") != _SAVED:
                _store(root, vote, dict(vote=vote, epoch=epoch, status=_NO_FILE, sources=dict(index=index_record)))
            continue
        if old.get("status") == _SAVED and old["folder"] == name and old["config_status"] != FAILED:
            continue
        if _capture_one(root, vote, raw, read, epoch, name, index_record):
            saved += 1
            if _state(root, vote, epoch)["config_status"] == FAILED:
                failed.append(epoch)
        else:
            failed.append(epoch)
    return {"saved": saved, "failed": failed}


def auction(root, vote, epoch):
    """The saved auction for this epoch, or None when no auction file was saved."""
    state = _state(root, vote, epoch)
    if state.get("status") != _SAVED:
        return None
    return {"present": state["validator"] is not None, "validator": state["validator"],
            "config": state["config"] or {}, "tvl_sol": state["stake_amounts"].get("marinadeSamTvlSol"),
            "folder": state["folder"]}


def _bond(state):
    """Lamports of bond in a saved auction; 0 when the validator is absent or has none."""
    validator = state["validator"]
    if validator is None or validator.get("bondBalanceSol") is None:
        return 0
    return sol_lamports(validator["bondBalanceSol"])


def auctions_checked(root, vote):
    """True once a complete auction index was read for the vote, which every saved auction follows.

    Failed index reads alone check nothing: an operator who can't reach GitHub stays not checked rather than
    getting partial months, and the fetch message names the gap."""
    return child(_dir(root, vote), _CHECKED).exists()


def bond_lamports(root, vote, epochs):
    """{epoch: (coverage, lamports)} for the validator's Marinade bond, a historical record.

    An epoch with no auction file is missing history, unless every saved file in the period shows no bond."""
    states = {int(e): _state(root, vote, e) for e in epochs}
    saved = {e: _bond(s) for e, s in states.items() if s.get("status") == _SAVED}
    no_bond = bool(saved) and not any(saved.values())
    result = {}
    for epoch, state in states.items():
        if epoch in saved:
            result[epoch] = (RECORD, saved[epoch]) if saved[epoch] else (ABSENT, 0)
        elif state.get("status") == _NO_FILE and no_bond:
            result[epoch] = (ABSENT, 0)
        elif state.get("status") == FAILED:
            result[epoch] = (FAILED, None)
        else:
            result[epoch] = (MISSING, None)
    return result


def matching_cap(T, S, F, R, D, tvl, config):
    """Marinade's documented matching cap in lamports; inputs are lamports, config holds the auction's own values.

    min(d x (T - S - F - R) + f x (F - D), p x TVL), and 0 below the minimum. Negative terms count as zero."""
    outside = max(0, T - S - F - R)
    foundation = max(0, F - D)
    cap = min(_decimal(config["unprotectedDelegatedStakeDec"]) * outside
              + _decimal(config["unprotectedFoundationStakeDec"]) * foundation,
              _decimal(config["maxUnprotectedStakePerValidatorDec"]) * tvl)
    cap = int(cap.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return cap if cap >= sol_lamports(config["minUnprotectedStakeToDelegateSol"]) else 0


def _sol_text(lamports):
    return f"{(Decimal(lamports) / 10**9).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def dependent_matching(root, vote, epoch, R, D):
    """The Marinade Stake Matching that depends on the operator in this epoch, an estimate.

    R is the operator stake Marinade counts as outside stake and D the Foundation stake the operator caused,
    both in lamports. Returns {"lamports", "estimated", "issues", "auction"}; lamports is None when unknown."""
    result = {"lamports": None, "estimated": True, "issues": [], "auction": None}
    epoch = int(epoch)
    if epoch < FIRST_MATCHING_AUCTION:
        result["lamports"] = 0
        return result
    now, before = auction(root, vote, epoch), auction(root, vote, epoch - 1)
    if now is not None:
        result["auction"] = now["folder"]
    gaps = [str(e) for e, a in ((epoch - 1, before), (epoch, now)) if a is None]
    if gaps:
        result["issues"].append("Marinade auction results are missing for epoch " + " and ".join(gaps) + ".")
        return result
    if not now["present"] or not before["present"]:
        result["lamports"] = 0
        return result
    mine, config = now["validator"], now["config"]
    allocation = before["validator"].get("unprotectedStakeSol")
    if allocation is None and epoch - 1 < FIRST_MATCHING_AUCTION:
        allocation = "0"
    fields = ("totalActivatedStakeSol", "selfStakeSol", "foundationStakeSol", "unprotectedStakeCapSol",
              "marinadeActivatedStakeSol")
    if (allocation is None or now["tvl_sol"] is None or any(mine.get(k) is None for k in fields)
            or any(k not in config for k in MATCHING_KEYS)):
        result["issues"].append(f"Marinade auction {now['folder']} lacks the figures needed for matching.")
        return result
    if R is None or D is None:
        result["issues"].append("Your stake for this epoch is not known, so Marinade matching cannot be estimated.")
        return result
    T, S, F, published, active = (sol_lamports(mine[k]) for k in fields)
    tvl = sol_lamports(now["tvl_sol"])
    base = min(sol_lamports(allocation), active)
    # Both caps come from the rule, so a published cap that differs from it never counts as yours.
    cap_with = matching_cap(T, S, F, 0, 0, tvl, config)
    if abs(cap_with - published) > 10**9:
        result["issues"].append(f"Marinade's published cap of {_sol_text(published)} SOL in auction {now['folder']} "
                                f"differs from its documented formula ({_sol_text(cap_with)} SOL); "
                                "the formula is used.")
    if not cap_with or not base:
        result["lamports"] = 0
        return result
    share = max(0, cap_with - matching_cap(T, S, F, R, D, tvl, config))
    result["lamports"] = (2 * base * share + cap_with) // (2 * cap_with)
    return result


def _target(validator, key):
    stake = validator.get("auctionStake") or {}
    value = stake.get(key, validator.get(key))
    return sol_lamports(value) if value is not None else 0


def grey_notes(root, vote, epochs):
    """Notes for stake Marinade gave the validator that is not removed: auction stake won by bidding and MNDE."""
    saved = {int(e): auction(root, vote, e) for e in epochs}
    mine = {epoch: found["validator"] for epoch, found in saved.items() if found and found["present"]}
    notes = []
    for key, text in (("marinadeSamTargetSol", "Marinade auction stake you won by bidding is not removed"),
                      ("marinadeMndeTargetSol", "MNDE Enhanced Stake is not removed")):
        seen = {epoch: _target(validator, key) for epoch, validator in mine.items()}
        seen = {epoch: amount for epoch, amount in seen.items() if amount > 0}
        if seen:
            first, last = min(seen), max(seen)
            span = f"epoch {first}" if first == last else f"epochs {first} to {last}"
            notes.append(f"{text}: up to {_sol_text(max(seen.values()))} SOL in {span}.")
    return notes
