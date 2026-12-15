"""Replay separately archived finalized RPC and Jito responses without rewriting their requests."""
import gzip
import json
import re
from urllib.parse import parse_qs, urlsplit

from . import onchain

from . import providers
from .allocation import utc
from .capture import DIGEST, urls
from .claims import Claim, decode58, verify_settlement
from .commission_capture import SLOTS, ProofGap, bounds, event, verified_pool

BUNDLE = re.compile(r"m09-commissions-([0-9]+)-([0-9]+)-[a-f0-9]{8}")
INFLATION = {"inflation", "voting-block", "boundaries"}
JITO = {"leaf", "pool", "claim-history", "claim-transaction"}
KINDS = INFLATION | JITO
require = onchain.require


class UnavailableRecord(ValueError):
    """Well-identified evidence cannot establish the posting."""


def rpc(record, method):
    meta, reply, _ = record
    req = meta["request"]
    require(meta["url"] == onchain.RPC and isinstance(req, dict) and req.get("jsonrpc") == "2.0"
            and req.get("method") == method and type(req.get("id")) in (str, int)
            and type(reply.get("id")) is type(req["id"]) and reply["id"] == req["id"]
            and reply.get("jsonrpc") == "2.0", "Unexpected finalized RPC record")
    target, options = req["params"]
    require(options.get("commitment") == "finalized", "RPC evidence requires finalized commitment")
    if "error" in reply:
        require("result" not in reply and isinstance(reply["error"], dict), "Invalid finalized RPC error")
        if reply["error"].get("code") == -32015:
            raise UnavailableRecord("Unsupported transaction version in finalized RPC")
        raise UnavailableRecord("Finalized RPC method unavailable")
    require("result" in reply, "Missing finalized RPC result")
    return target, options, reply["result"]


def read_records(store, bundle, pin, vote):
    match = BUNDLE.fullmatch(bundle)
    require(match and DIGEST.fullmatch(pin), "Invalid finalized commission bundle or SHA-256")
    first, last = map(int, match.groups())
    bounds(first, last)
    manifest = json.loads(store.file(bundle, "manifest.json", pin))
    require(manifest.get("version") == 1 and manifest.get("vote") == vote, "Commission manifest vote mismatch")
    records = manifest["records"]
    require(isinstance(records, list) and 0 < len(records) <= len(KINDS) * (last-first+1),
            "Empty or oversized commission manifest")
    filenames = set()
    by_epoch = {epoch: {} for epoch in range(first, last+1)}
    for meta in records:
        require(isinstance(meta, dict) and set(meta) == {"epoch", "kind", "file", "url", "request", "retrieved_utc",
                                                         "http", "bytes", "sha256"}, "Unexpected commission metadata")
        epoch, kind, filename = meta["epoch"], meta["kind"], meta["file"]
        require(type(epoch) is int and epoch in by_epoch and kind in KINDS and kind not in by_epoch[epoch]
                and isinstance(filename, str) and filename not in filenames and re.fullmatch(r"[a-zA-Z0-9_-]+\.body", filename)
                and meta["http"] == 200 and type(meta["bytes"]) is int and 0 <= meta["bytes"] <= 5_000_000,
                "Invalid or duplicate commission retrieval")
        filenames.add(filename)
        utc(meta["retrieved_utc"])
        data = store.file(bundle, filename, meta["sha256"])
        require(len(data) == meta["bytes"], "Commission response length mismatch")
        ref = f"{bundle}/{filename}"
        store.meta(ref, dict(meta, http="200"))
        reply = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
        by_epoch[epoch][kind] = meta, reply, ref
    return by_epoch


def indexed_boundary(record, epoch):
    meta, reply, _ = record
    require(meta["request"] is None and meta["url"] == urls(epoch, epoch)["epochs.body"],
            "Unexpected commission boundary request")
    data = json.dumps(reply).encode()
    starts = providers._starts(data, epoch, epoch)
    result = {}
    for row in reply["data"]:
        e = row["epoch"]
        if e in starts:
            require(row["firstSlot"] == e*SLOTS, "Unexpected mainnet epoch boundary")
            result[row["firstBlock"]] = starts[e]
    return result


def voting_reward(records, vote, epoch):
    refs, amount, paid, slot = [], None, None, None
    if "inflation" in records:
        rec = records["inflation"]
        accounts, options, rewards = rpc(rec, "getInflationReward")
        require(isinstance(accounts, list) and isinstance(rewards, list) and len(accounts) == len(rewards)
                and accounts.count(vote) == 1 and options["epoch"] == epoch, "Unexpected vote reward request")
        reward = rewards[accounts.index(vote)]
        if reward is not None:
            slot, amount = reward["effectiveSlot"], reward["amount"]
            require(reward["epoch"] == epoch and type(slot) is int and (epoch+1)*SLOTS <= slot < (epoch+2)*SLOTS
                    and type(amount) is int and amount >= 0 and type(reward["postBalance"]) is int
                    and reward["postBalance"] >= amount, "Unexpected vote reward slot or units")
            refs.append(rec[2])
    if "voting-block" in records:
        rec = records["voting-block"]
        block_slot, options, block = rpc(rec, "getBlock")
        first_slot = (epoch+1)*SLOTS
        # A skipped boundary slot can place both credit and debit in the first produced
        # block. Its finalized parent proves there was no intervening block.
        first_block = (block_slot == first_slot or
                       isinstance(block, dict) and type(block.get("parentSlot")) is int
                       and type(block_slot) is int and block["parentSlot"] < first_slot < block_slot < first_slot + SLOTS)
        require(type(block_slot) is int and options.get("rewards") is True
                and (block_slot == slot if slot is not None else first_block), "Wrong voting credit block")
        if block is not None:
            rewards = block.get("rewards")
            require(rewards is None or isinstance(rewards, list), "Invalid finalized rewards")
            matches = [r for r in (rewards or ()) if r["rewardType"] == "Voting" and r["pubkey"] == vote]
            if isinstance(rewards, list) and not matches and amount is None:
                # A complete empty selector withdraws this precise slot. It carries no monetary amount.
                absent = event("inflation", epoch, block_slot, None, block_slot, reference=str(block_slot), account=vote)
                return dict(absent, verification="absent in complete finalized rewards", evidence=[rec[2]])
            require(len(matches) <= 1, "Ambiguous voting rewards")
            if matches:
                credit = matches[0]
                require(type(credit["lamports"]) is int and credit["lamports"] >= 0 and
                        (amount is None or credit["lamports"] == amount and credit["postBalance"] == reward["postBalance"]),
                        "Conflicting finalized vote reward records")
                amount, slot = credit["lamports"], block_slot
                timestamp = block.get("blockTime")
                require(timestamp is None or type(timestamp) is int, "Invalid voting credit block time")
                paid = onchain.utc(timestamp) if timestamp is not None else None
                refs.append(rec[2])
    if amount is None:
        return None
    classification = "finalized Voting block credit"
    if "boundaries" in records:
        rec = records["boundaries"]
        indexed = indexed_boundary(rec, epoch).get(slot)
        if indexed and not paid:
            paid = indexed
            refs.append(rec[2])
    if "voting-block" not in records or records["voting-block"][2] not in refs:
        classification = "finalized vote-account reward; indexed effective-slot time" if paid else "finalized vote-account reward; receipt time unavailable"
    earning = event("inflation", epoch, slot, amount, slot, paid, str(slot), account=vote)
    earning.update(verification=classification, evidence=refs)
    return earning


def jito_row(record, endpoint, expected):
    meta, reply, _ = record
    target = urlsplit(meta["url"])
    api = urlsplit(onchain.JITO + "/" + endpoint)
    query = parse_qs(target.query, strict_parsing=True)
    require((target.scheme, target.netloc, target.path) == (api.scheme, api.netloc, api.path)
            and not target.fragment and meta["request"] is None
            and set(query) <= set(expected) | {"limit"}
            and all(query.get(key) == [value] for key, value in expected.items()),
            "Unexpected Jito commission request")
    rows = reply["rewards"]
    if len(rows) != 1:
        raise UnavailableRecord("Missing or ambiguous Jito commission record")
    return rows[0]


def claimed_reward(records, vote, epoch):
    if not {"leaf", "claim-history", "claim-transaction"} <= records.keys():
        return None
    leaf = jito_row(records["leaf"], "staker_rewards", {"validator_vote_account": vote, "epoch": str(epoch),
                                                        "stake_authority": onchain.SYSTEM})
    claim = Claim.from_leaf(leaf, vote, epoch, beneficiary=leaf["claimant"])
    refs = [records["leaf"][2]]
    if "pool" in records:
        pool = jito_row(records["pool"], "validator_rewards", {"vote_account": vote, "epoch": str(epoch)})
        try:
            verified_pool(claim, pool, vote, epoch)
        except ProofGap:
            raise UnavailableRecord("Dated Jito pool and commission claim did not reconcile") from None
        refs.append(records["pool"][2])
    elif claim.beneficiary != vote:
        raise UnavailableRecord("Missing dated pool proof for the distinct Jito beneficiary")
    status, _, history = rpc(records["claim-history"], "getSignaturesForAddress")
    signature, options, tx = rpc(records["claim-transaction"], "getTransaction")
    require(status == claim.status_account and options.get("encoding") == "jsonParsed"
            and isinstance(signature, str) and len(signature) <= 88 and len(decode58(signature)) == 64,
            "Wrong claim transaction request or status account")
    if tx is None or history is None:
        raise UnavailableRecord("Claim transaction or status unavailable")
    matching = [h for h in history if h["signature"] == signature]
    if len(matching) != 1:
        raise UnavailableRecord("Claim transaction absent or ambiguous in finalized status history")
    if tx.get("version") not in ("legacy", 0):
        raise UnavailableRecord("Unsupported Jito transaction version")
    try:
        receipt = verify_settlement(claim, matching[0], tx)
    except (ValueError, KeyError, TypeError, IndexError):
        raise UnavailableRecord("Finalized Jito claim evidence did not reconcile") from None
    earning = event("jito", epoch, receipt.distribution, receipt.lamports, receipt.slot, receipt.received_utc,
                    receipt.signature, account=receipt.beneficiary)
    earning.update(verification="reconciled", instruction=receipt.instruction, evidence=[*refs, records["claim-history"][2], records["claim-transaction"][2]])
    return earning


def load_records(store, bundle, pin, periods, vote):
    events, gaps = [], []
    for epoch, records in read_records(store, bundle, pin, vote).items():
        if "boundaries" in records and hasattr(store, "slot_times"):
            rec = records["boundaries"]
            for slot, instant in indexed_boundary(rec, epoch).items():
                store.slot_times.observe(slot, instant, rec[2])
        for stream, verify, kinds in (("inflation", voting_reward, INFLATION), ("jito", claimed_reward, JITO)):
            refs = sorted(rec[2] for kind, rec in records.items() if kind in kinds) or [f"{bundle}/manifest.json"]
            reason = "Finalized commission evidence unavailable"
            try:
                earning = verify(records, vote, epoch)
            except UnavailableRecord as exc:
                earning, reason = None, str(exc)
            if earning is None:
                gaps.append(dict(epoch=epoch, stream=stream, reason=reason, evidence=refs))
                continue
            if stream == "jito" and hasattr(store, "slot_times"):
                ref = records["claim-history"][2]
                for row in records["claim-history"][1]["result"]:
                    if row["signature"] == earning["reference"] and row.get("blockTime") is not None:
                        store.slot_times.observe(earning["settlement_slot"], onchain.utc(row["blockTime"]), ref)
            if earning["lamports"] is None:
                events.append(earning)
                continue
            if epoch not in periods:
                gaps.append(dict(epoch=epoch, stream=stream, reason="Missing earned epoch boundaries", evidence=earning["evidence"]))
            if not earning["received_utc"] and not hasattr(store, "slot_times"):
                gaps.append(dict(epoch=epoch, stream=stream, reason="Missing effective-slot time", evidence=earning["evidence"]))
            earning["earned_start"], earning["earned_end"] = periods.get(epoch, (None, None))
            events.append(earning)
    return events, gaps
