"""Phase bonds on chain: the bond account layout and the SOL a funding wallet puts up or gets back.

Pure decoding, no network. A bond account holds the funding wallet, the validator identity it backs and the
jphaseLST tokens it holds; the SOL itself sits in a stake pool, not on the account."""
from .amounts import require
from .claims import public_key
from .stake_pools import encode58

PROGRAM = "bndADGARNXWHPt1kucaTgd1De47DZt1pKrdWk5R9owM"
SIZE = 90
KIND = 0x02


def decode_bond(data):
    """The funding wallet, validator identity and token amount (base units, 9 decimals) of a bond account."""
    require(isinstance(data, bytes) and len(data) == SIZE and data[0] == KIND, "Not a Phase bond account")
    return dict(wallet=encode58(data[1:33]), identity=encode58(data[33:65]),
                tokens=int.from_bytes(data[65:73], "little"))


def bond_filters(identity):
    """getProgramAccounts filters for the bonds that back one validator identity."""
    return [{"dataSize": SIZE}, {"memcmp": {"offset": 33, "bytes": public_key(identity)}}]


def _instructions(tx):
    yield from tx["transaction"]["message"]["instructions"]
    for group in tx["meta"].get("innerInstructions") or []:
        yield from group["instructions"]


def _lamports(values, count):
    require(isinstance(values, list) and len(values) == count and all(type(v) is int and v >= 0 for v in values),
            "Invalid transaction balances")
    return values


def bond_events(tx, bond, wallet):
    """The funding wallet's whole lamport change, fee included, in one transaction from the bond account's history.

    With the bond program acting on ``bond``, a loss beyond the fee is a posting and a gain is a refund. When the
    wallet takes part, gains nothing and pays at most the fee while another account gains, the refund went elsewhere:
    it is marked and not the wallet's money. A loss beyond the fee without the program is unrecognised, and
    ``classify`` keeps only a bond's first posting as one."""
    acts = any(ix.get("programId") == PROGRAM and bond in ix.get("accounts", ()) for ix in _instructions(tx))
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
    meta = tx["meta"]
    pre, post = _lamports(meta["preBalances"], len(keys)), _lamports(meta["postBalances"], len(keys))
    fee = meta.get("fee") or 0
    require(type(fee) is int and fee >= 0, "Invalid transaction fee")
    change = post[keys.index(wallet)] - pre[keys.index(wallet)] if wallet in keys else 0
    event = dict(at=tx["blockTime"], signature=tx["transaction"]["signatures"][0], elsewhere=False)
    require(type(event["at"]) is int and event["at"] >= 0, "Invalid transaction block time")
    if change < -fee:
        return [dict(event, kind="posted" if acts else "unrecognised", lamports=-change)]
    if not acts:
        return []
    if change > 0:
        return [dict(event, kind="returned", lamports=change)]
    if wallet not in keys:   # a transaction the funding wallet took no part in, such as a crank
        return []
    programs = {ix.get("programId") for ix in _instructions(tx)}
    paid = sum(b - a for k, a, b in zip(keys, pre, post) if b > a and k not in (wallet, bond) and k not in programs)
    return [dict(event, kind="returned", lamports=paid, elsewhere=True)] if paid else []


def classify(events):
    """A bond's events in time order, ties in the order of its history. Only the first posting stays one: any later
    wallet loss is unrecognised, so its amount is never counted as a second posting."""
    ordered = sorted(events, key=lambda e: (e["at"], e.get("slot", 0), -e.get("position", 0)))
    first = next((i for i, e in enumerate(ordered) if e["kind"] == "posted"), None)
    return [dict(e, kind="unrecognised") if e["kind"] == "posted" and i != first else e for i, e in enumerate(ordered)]
