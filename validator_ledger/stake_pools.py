"""SPL stake-pool accounts and program-derived addresses, decoded from raw account bytes."""
import re
import struct
import time
from decimal import Decimal
from hashlib import sha256

from .amounts import require
from .claims import ALPHABET, decode58, public_key
from .practical_directed_history import PARSE_ERRORS, _rpc
from .practical_stake_sources import bot_units

POOL_PROGRAMS = ("SPoo1Ku8WFXoNDMHPsrGSTSG1Y47rzgn41SLUNakuHy", "SP12tWFxD9oJsVWNavTTBZvMbA6gkAmxtVgxdqvyvhY")
LISTED_PROGRAMS = {"Spl": POOL_PROGRAMS[0], "SanctumSpl": POOL_PROGRAMS[1]}   # program names in the Sanctum list

RENT_RESERVE_FALLBACK = 2_282_880
WITHDRAW_SOL = 16      # the stake pool instruction that pays out SOL for burned tokens
EXTENDED = "extended from the nearest point"
_CALL_GAP = 0.3
_RETRY_PAUSES = (2, 4, 8, 16)

_P = 2 ** 255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P
_POOL_SIZE = 346
_LIST_HEADER = 9
_ENTRY_SIZE = 73
_KEY = re.compile(r"([A-Za-z0-9_]+)\s*=\s*(.*)$")
_PAIR = re.compile(r'([A-Za-z0-9_]+)\s*=\s*"([^"]*)"')


def encode58(raw):
    number = int.from_bytes(raw, "big")
    out = ""
    while number:
        number, rest = divmod(number, 58)
        out = ALPHABET[rest] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def on_curve(point):
    """True when the 32 bytes decompress to a point on the ed25519 curve."""
    require(len(point) == 32, "An ed25519 point is 32 bytes")
    y = int.from_bytes(point, "little") & ((1 << 255) - 1)
    if y >= _P:
        return False
    y2 = y * y % _P
    numerator, denominator = (y2 - 1) % _P, (_D * y2 + 1) % _P
    x2 = numerator * pow(denominator, _P - 2, _P) % _P
    root = pow(x2, (_P + 3) // 8, _P)
    square = root * root % _P
    # The other root needs the square root of -1, which exists whenever -x2 matches.
    return square == x2 or square == (-x2) % _P


def _create_program_address(seeds, program):
    require(all(len(seed) <= 32 for seed in seeds) and len(seeds) <= 16, "Seeds are too long")
    digest = sha256(b"".join(seeds) + decode58(program) + b"ProgramDerivedAddress").digest()
    return None if on_curve(digest) else digest


def find_program_address(seeds, program):
    for bump in range(255, -1, -1):
        found = _create_program_address(list(seeds) + [bytes([bump])], program)
        if found is not None:
            return encode58(found), bump
    raise ValueError("No program address found")


def validator_stake_address(pool, vote, seed, program):
    seeds = [decode58(vote), decode58(pool)] + ([struct.pack("<I", seed)] if seed else [])
    return find_program_address(seeds, program)[0]


def withdraw_authority(pool, program):
    return find_program_address([decode58(pool), b"withdraw"], program)[0]


def decode_pool(data):
    require(len(data) >= _POOL_SIZE, "Stake pool account is too short")
    require(data[0] == 1, "Not a stake pool account")
    total, supply, epoch = struct.unpack_from("<QQQ", data, 258)
    denominator, numerator = struct.unpack_from("<QQ", data, 330)
    return {
        "withdraw_bump": data[97],
        "validator_list": encode58(data[98:130]),
        "reserve_stake": encode58(data[130:162]),
        "pool_mint": encode58(data[162:194]),
        "total_lamports": total,
        "pool_token_supply": supply,
        "last_update_epoch": epoch,
        "epoch_fee": (numerator, denominator),
    }


def decode_validator_list(data):
    require(len(data) >= _LIST_HEADER, "Validator list is too short")
    kind, maximum, count = struct.unpack_from("<BII", data)
    require(kind == 2, "Not a validator list account")
    require(count <= maximum, "Validator list is longer than its maximum")
    require(len(data) >= _LIST_HEADER + count * _ENTRY_SIZE, "Validator list is truncated")
    rows = []
    for index in range(count):
        start = _LIST_HEADER + index * _ENTRY_SIZE
        active, transient, epoch, transient_seed = struct.unpack_from("<QQQQ", data, start)
        rows.append({
            "active_lamports": active, "transient_lamports": transient, "last_update_epoch": epoch,
            "transient_seed": transient_seed, "validator_seed": struct.unpack_from("<I", data, start + 36)[0],
            "status": data[start + 40], "vote": encode58(data[start + 41:start + 73]),
        })
    return rows


def _rate_limited(archive):
    return bool(archive) and archive[-1].get("http") == 429


def _epoch_rewards(raw, archive, addresses, epoch, call, pause):
    """The getInflationReward rows for one epoch, or None when the public RPC keeps refusing."""
    params = [list(addresses), {"epoch": epoch, "commitment": "finalized"}]
    for attempt in range(len(_RETRY_PAUSES) + 1):
        try:
            rows, _ = call(raw, archive, "getInflationReward", params)
        except (OSError, ValueError, KeyError, TypeError):
            if not _rate_limited(archive) or attempt == len(_RETRY_PAUSES):
                return None
            pause(_RETRY_PAUSES[attempt])
            continue
        if isinstance(rows, list) and len(rows) == len(addresses):
            return rows
        return None
    return None


def pool_stake_history(raw, archive, addresses, epochs, *, call=_rpc, pause=time.sleep):
    """Per epoch and stake address: the pool's stake from inflation-reward post balances."""
    history = {}
    for index, epoch in enumerate(epochs):
        if index:
            pause(_CALL_GAP)
        rows = _epoch_rewards(raw, archive, addresses, epoch, call, pause)
        found = {}
        for position, (address, facts) in enumerate(addresses.items()):
            if rows is None:
                found[address] = {"coverage": "retrieval failed", "lamports": None}
                continue
            row = rows[position]
            if row is None:
                # Stake delegated in its activation epoch is still activating there: no active stake, no reward.
                known_absent = epoch <= facts["activation_epoch"]
                found[address] = {"coverage": "confirmed absent" if known_absent else "missing history",
                                  "lamports": 0 if known_absent else None}
                continue
            balance = row.get("postBalance") if isinstance(row, dict) else None
            if type(balance) is not int or balance < 0:
                found[address] = {"coverage": "retrieval failed", "lamports": None}
                continue
            found[address] = {"coverage": "historical record",
                              "lamports": max(0, balance - facts["rent_reserve"])}
        history[epoch] = found
    return history


def stake_account_facts(raw, archive, address, *, call=_rpc):
    """Activation epoch, rent reserve, voter and withdrawer of one stake account."""
    result, _ = call(raw, archive, "getAccountInfo", [address, {"encoding": "jsonParsed", "commitment": "finalized"}])
    value = result.get("value") if isinstance(result, dict) else None
    require(isinstance(value, dict), "Stake account not found")
    try:
        info = value["data"]["parsed"]["info"]
        delegation = info["stake"]["delegation"]
        meta = info["meta"]
        activation, voter = int(delegation["activationEpoch"]), delegation["voter"]
        withdrawer = meta["authorized"]["withdrawer"]
    except (KeyError, TypeError, ValueError):
        raise ValueError("Stake account is not a delegated stake account") from None
    reserve = meta.get("rentExemptReserve")
    return {"activation_epoch": activation, "rent_reserve": int(reserve) if reserve is not None else RENT_RESERVE_FALLBACK,
            "voter": voter, "withdrawer": withdrawer}


# The Sanctum LST list

def _value(text):
    text = text.strip()
    if text.startswith("{"):
        return dict(_PAIR.findall(text))
    if text.startswith('"'):
        match = re.match(r'"([^"]*)"', text)
        return match.group(1) if match else None
    return text.split("#", 1)[0].strip()


def listed_pools(toml_text, vote):
    """This validator's single-validator pools in the Sanctum LST list. A small parser for its
    ``[[sanctum_lst_list]]`` tables, inline ``pool = { ... }`` or ``[sanctum_lst_list.pool]`` form."""
    entries, current, target = [], None, None
    for line in toml_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line == "[[sanctum_lst_list]]":
            current = target = {}
            entries.append(current)
        elif line.startswith("["):
            name = line.strip("[] ")
            inside = current is not None and name.startswith("sanctum_lst_list.")
            target = current.setdefault(name.split(".", 1)[1], {}) if inside else None
        elif target is not None:
            match = _KEY.match(line)
            if match:
                target[match[1]] = _value(match[2])
    found = []
    for entry in entries:
        pool = entry.get("pool")
        if not isinstance(pool, dict) or pool.get("program") not in LISTED_PROGRAMS:
            continue
        if (pool.get("vote_account") or entry.get("vote_account")) != vote:
            continue
        try:
            address, mint = public_key(pool.get("pool", "")), public_key(entry.get("mint", ""))
        except ValueError:
            continue
        found.append(dict(name=entry.get("name") or mint, symbol=entry.get("symbol") or "", mint=mint, pool=address,
                          program=LISTED_PROGRAMS[pool["program"]]))
    return found


# SOL per pool token

def _token_amount(meta, field, index, mint):
    rows = [r for r in meta[field] if r["accountIndex"] == index]
    if not rows:
        return 0
    require(len(rows) == 1 and rows[0]["mint"] == mint, "Token account mint changed")
    return bot_units(rows[0]["uiTokenAmount"]["amount"])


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


def rate_basis(points, epoch):
    """How ``rate_at`` finds the epoch's rate: "exact", "interpolated" or EXTENDED (flat from the nearest point)."""
    epochs = sorted(dict(points))
    if not epochs:
        return None
    if epoch in epochs:
        return "exact"
    return "interpolated" if epochs[0] < epoch < epochs[-1] else EXTENDED
