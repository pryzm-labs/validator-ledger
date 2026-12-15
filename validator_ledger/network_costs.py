"""Actual payer charges from frozen finalized transactions and activation-block rewards."""
import gzip
import json

from . import onchain

from . import account_roles
from .allocation import utc
from .commission_capture import SLOTS, VAT_SLOT
from .evidence import checked_blob
from .amounts import require

VAT_BUNDLE = "m00-source-history-20261202"
VAT_PIN = "dcc73bb1fe0d31b1e9d16805e1cd414b9a8387d4d1180bd83c99ed8d8a8062c5"
VOTE_PROGRAM = "Vote111111111111111111111111111111111111111"
VOTE_TYPES = {"vote","voteswitch","updatevotestate","updatevotestateswitch","compactupdatevotestate",
              "compactupdatevotestateswitch","towersync","towersyncswitch"}


def admission(store, vote):
    ref = VAT_BUNDLE + "/vat-block.body"
    block = json.loads(store.file(VAT_BUNDLE,"vat-block.body",VAT_PIN))["result"]
    require(block["blockhash"] == "62BDsFdQEapKPhHASG6Jv7AqmHMSyuCRJx5WYGFGVsuM", "Unexpected transition block")
    store.meta(ref,dict(url=onchain.RPC,retrieved_utc="2026-12-02T15:29:57.236371+00:00",http="200",
                        request={"jsonrpc":"2.0","id":1,"method":"getBlock","params":[VAT_SLOT,{"commitment":"finalized",
                        "transactionDetails":"none","rewards":True,"maxSupportedTransactionVersion":0}]}))
    rows = [r for r in block["rewards"] if r["pubkey"] == vote]
    debits = [r for r in rows if r["rewardType"] == "VATDebit"]
    rewards = [r for r in rows if r["rewardType"] == "Voting"]
    require(len(debits) <= 1 and len(rewards) <= 1,"Ambiguous boundary postings")
    return onchain.utc(block["blockTime"]), debits, rewards, ref


def finalized_transactions(store):
    for ref, meta in store.used.items():
        req = meta.get("request")
        if (not isinstance(req, dict) or req.get("method") != "getTransaction" or meta.get("http") != "200"
                or req["params"][1].get("encoding") != "jsonParsed" or req["params"][1].get("commitment") != "finalized"
                or meta.get("url") != onchain.RPC):
            continue
        data = checked_blob(store.raw, None, meta["sha256"])
        reply = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
        require(reply.get("id") == req["id"], "Mismatched fee RPC response")
        tx = reply.get("result")
        if tx:
            require(tx["transaction"]["signatures"][0] == req["params"][0], "Fee signature mismatch")
            yield tx, ref


def claim_scope(tx, locator):
    """Instructions attributable to the verified claim invocation, including its own children."""
    parent, *inner = map(int, locator.split("/"))
    nested = next((g["instructions"] for g in tx["meta"].get("innerInstructions") or () if g["index"] == parent), [])
    first, end = 0, len(nested)
    if inner:
        first, = inner
        height = nested[first].get("stackHeight")
        end = first + 1
        while height and end < len(nested) and (nested[end].get("stackHeight") or 0) > height:
            end += 1
    return parent, {f"{parent}/{index}" for index in range(first, end)}, bool(first or end < len(nested))


def transaction_charge(tx, vote, identity, claims, ref, mappings=(), slot_times=None):
    """Extract the payer leg once across RPC encodings, then interpret purpose and responsibility."""
    if tx.get("version", "legacy") not in ("legacy", 0):
        return None
    envelope, meta = tx["transaction"], tx["meta"]
    message = envelope.get("message", envelope)
    keys = message["accountKeys"]
    payer = keys[0]
    signature = envelope["signatures"][0]
    account = payer["pubkey"]
    require(payer["signer"] and payer["writable"] and type(meta["fee"]) is int and meta["fee"] >= 0,
            "Invalid fee payer or fee")
    slot = tx["slot"]
    if slot_times:
        instant, dates, time_refs = slot_times.resolve(slot)
    else:
        stamp = tx.get("blockTime")
        instant = onchain.utc(stamp) if stamp is not None else None
        dates, time_refs = ([instant] if instant else []), []
    declarations = [r for r in mappings if r["role"] == "Operating payer" and r["account"] == account]
    owned = account in (vote, identity) or bool(instant and any(account_roles.effective(r, instant) for r in declarations))
    funding = "operational account" if owned else "other payer; operator liability unverified"
    instructions = message.get("instructions")
    vote_only = len(keys) == 3 and {k["pubkey"] for k in keys} == {account, vote, VOTE_PROGRAM}

    def vote_instruction(ix):
        parsed = ix.get("parsed", {})
        return (ix.get("programId") == VOTE_PROGRAM and parsed.get("type", "").lower() in VOTE_TYPES
                and parsed["info"].get("voteAccount") == vote)

    votes = {i for i, ix in enumerate(instructions or ()) if vote_instruction(ix)}
    is_claim = signature in claims
    if not (owned or declarations or vote_only or votes or is_claim):
        return None
    if instructions is None and vote_only:
        require(meta["preBalances"][0]-meta["postBalances"][0] == meta["fee"], "Unreconciled operating payer debit")
        require(meta["preBalances"][1:] == meta["postBalances"][1:], "Unexplained vote program balance change")
        category = "vote program transaction (opcode unavailable)"
    elif votes:
        category = "vote transaction"
    elif is_claim and instructions is not None:
        category = "claim transaction"
    else:
        category = "other transaction"
    business = votes.copy()
    claim_children, sibling = set(), False
    if is_claim and instructions is not None and isinstance(claims, dict):
        from .claims import claim_instructions
        locator = claims[signature]
        if locator and any(position == locator and ix.get("programId") == onchain.TIP_PROGRAM
                           for position, ix in claim_instructions(tx)):
            parent, claim_children, sibling = claim_scope(tx, locator)
            business.add(parent)
    extra = [ix for i, ix in enumerate(instructions or ()) if i not in business and
             ix.get("programId") != "ComputeBudget111111111111111111111111111111"]
    transfers = []
    if instructions is not None and meta["err"] is None:
        from .claims import claim_instructions
        for position, ix in claim_instructions(tx):
            if position in claim_children:
                continue
            parsed = ix.get("parsed", {})
            if ix.get("programId") != onchain.SYSTEM or parsed.get("type") != "transfer":
                continue
            info = parsed["info"]
            require(type(info["lamports"]) is int and info["lamports"] >= 0, "Invalid system transfer amount")
            if info["source"] == account or info["destination"] == account:
                transfers.append(dict(id=f"tx-transfer/{signature}/{position}", source=info["source"],
                                      destination=info["destination"], lamports=info["lamports"], evidence=[ref]))
    mixed = bool((votes or is_claim) and (extra or transfers or sibling))
    if mixed:
        funding = "mixed-purpose transaction; allocation unresolved"
    elif category == "other transaction" and owned:
        funding = "operational account; purpose unresolved"
    purpose = "mixed" if mixed else "unresolved" if category == "other transaction" else "validator operation"
    row = dict(id="tx-fee/"+signature, category=category, payer=account, funding=funding,
               payer_role="operating account" if owned else "unresolved", purpose=purpose,
               operator_cost_lamports=meta["fee"] if owned and purpose == "validator operation" else None,
               lamports=meta["fee"], instant=instant, slot=slot, epoch=slot//SLOTS, service_epoch=None,
               failed=meta["err"] is not None, evidence=sorted({ref, *time_refs}))
    if instructions is not None:
        row["_parsed"] = True
        row["transfers"] = transfers
    if declarations:
        row["_declared"] = True
    if len(dates) > 1:
        row["possible_dates"] = dates
    return row
