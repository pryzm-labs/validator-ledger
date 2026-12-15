"""Bounded public vote-account commission capture and offline reconciliation."""
import gzip
import json
from hashlib import sha256
from pathlib import Path
import re
import secrets
import shutil
from urllib.parse import urlencode

from . import onchain

from .allocation import utc
from .capture import DIGEST
from .evidence import admission, screen_evidence
from .claims import ALPHABET, Claim, decode58, public_key, verify_settlement

BUNDLE = re.compile(r"m02-commissions-([0-9]+)-([0-9]+)-[0-9a-f]{8}")
LIMIT = 32
SLOTS = 432000
VAT_SLOT = 459648000


def bounds(first, last):
    onchain.require(type(first) is int and type(last) is int and 0 <= first <= last < 2**31
                and last-first < LIMIT, f"Choose 1 to {LIMIT} consecutive historical mainnet epochs")


class InvalidArchive(ValueError):
    """A changed response, request or manifest must abort the complete replay."""


class ProofGap(ValueError):
    """Report-safe diagnostic supplied by the verifier."""


def require_proof(ok, message):
    if not ok:
        raise ProofGap(message)


class Replay:
    def __init__(self, store, bundle, pin):
        self.store, self.bundle = store, bundle
        self.records, self.links = {}, {}
        for line in store.file(bundle, "manifest.jsonl", pin).splitlines():
            r = json.loads(line)
            if not isinstance(r, dict) or not isinstance(r.get("name"), str):
                raise InvalidArchive("Invalid commission capture record")
            self.records.setdefault(r["name"], []).append(r)

    def fetch(self, name, url, request):
        attempts = self.records.pop(name, [])
        self.links[name] = []
        if not 1 <= len(attempts) <= 3:
            raise InvalidArchive("Missing or repeated commission capture request")
        for i, r in enumerate(attempts):
            filename = f"{name}-{i}.body"
            if (set(r) != {"name", "url", "request", "file", "retrieved_utc", "http", "curl_exit", "bytes", "sha256"}
                    or (r["url"], r["request"], r["file"]) != (url, request, filename)
                    or not isinstance(r["sha256"], str) or not DIGEST.fullmatch(r["sha256"]) or type(r["bytes"]) is not int
                    or not 0 <= r["bytes"] <= 5_000_000 or type(r["curl_exit"]) is not int
                    or not isinstance(r["http"], str) or not re.fullmatch(r"[0-9]{3}|", r["http"])
                    or (i+1 < len(attempts) and r["http"] != "429")):
                raise InvalidArchive("Unexpected commission capture metadata")
            try:
                utc(r["retrieved_utc"])
                data = self.store.file(self.bundle, filename, r["sha256"])
                if len(data) != r["bytes"]:
                    raise ValueError("Body length mismatch")
                self.store.meta(f"{self.bundle}/{filename}", r)
                self.links[name].append(f"{self.bundle}/{filename}")
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                raise InvalidArchive("Could not verify frozen commission body") from exc
        if r["http"] != "200" or r["curl_exit"] != 0:
            raise ValueError("Unsuccessful archived request")
        return json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)


class Requests:
    """Only these public requests are reachable, on capture and on replay."""
    def __init__(self, transport, epoch, vote):
        self.transport, self.epoch, self.vote = transport, epoch, vote
        self.names = []

    def fetch(self, tag, url, request=None):
        name = f"{self.epoch}-{tag}"
        self.names.append(name)
        return self.transport.fetch(name, url, request)

    def rpc(self, tag, method, params):
        response = self.fetch(tag, onchain.RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        require_proof(isinstance(response, dict), "Invalid finalized RPC response")
        if isinstance(response.get("error"), dict) and response["error"].get("code") == -32015:
            raise ProofGap("Unsupported transaction version")
        label = "vote history" if tag == "boundary-history" else method
        require_proof(response.get("jsonrpc") == "2.0" and type(response.get("id")) is int and response["id"] == 1,
                      f"Mismatched {label} RPC response")
        require_proof("error" not in response and response.get("result") is not None, f"Unavailable {method} result")
        return response["result"]

    def transaction(self, tag, sig):
        require_proof(isinstance(sig, str) and len(decode58(sig)) == 64, "Invalid transaction signature")
        return self.rpc(tag, "getTransaction", [sig, {"encoding": "jsonParsed", "commitment": "finalized",
                                                      "maxSupportedTransactionVersion": 0}])

    def history(self, tag, address, limit, before=None):
        opts = {"limit": limit, "commitment": "finalized"}
        if before is not None:
            require_proof(len(decode58(before)) == 64, "Invalid boundary cursor")
            opts["before"] = before
        return self.rpc(tag, "getSignaturesForAddress", [address, opts])


def event(stream, epoch, native, units, slot=None, paid=None, reference=None, *, account):
    return dict(id=f"{stream}/{native}/{account}", epoch=epoch, stream=stream, account=account,
                lamports=units, settlement_slot=slot, settlement_utc=paid, received_utc=paid, reference=reference,
                verification="reconciled" if paid is not None else "entitlement only")


def inflation(req):
    epoch = req.epoch
    reward, = req.rpc("inflation", "getInflationReward", [[req.vote], {"epoch": epoch, "commitment": "finalized"}])
    slot = (epoch+1)*SLOTS
    amount = None
    if reward is not None:
        slot, amount = reward["effectiveSlot"], reward["amount"]
        require_proof(type(amount) is int and amount >= 0 and type(slot) is int and reward["epoch"] == epoch
                    and (epoch+1)*SLOTS <= slot < (epoch+2)*SLOTS, "Incorrect inflation reward epoch or units")
    elif slot < VAT_SLOT:
        raise ProofGap("Vote reward unavailable")
    # Later protocol regimes may post a separate admission debit in the same slot.
    # Inspect the itemized Voting reward, preserving the old balance-proof replay.
    if not isinstance(req.transport, Replay) or f"{epoch}-voting-block" in req.transport.records:
        try:
            block = req.rpc("voting-block", "getBlock", [slot, {"commitment": "finalized", "transactionDetails": "none",
                            "rewards": True, "maxSupportedTransactionVersion": 0}])
        except InvalidArchive:
            raise
        except ValueError:
            block = None
        if block is not None:
            rows = [r for r in block["rewards"] if r["pubkey"] == req.vote and r["rewardType"] == "Voting"]
            if rows:
                reward_row, = rows
                units = reward_row["lamports"]
                require_proof(type(units) is int and units >= 0 and (reward is None or
                              units == amount and reward_row["postBalance"] == reward["postBalance"])
                              and type(block["blockTime"]) is int, "Conflicting finalized Voting reward records")
                return event("inflation", epoch, slot, units, slot, onchain.utc(block["blockTime"]), str(slot), account=req.vote)
    if reward is None:
        raise ProofGap("Vote reward unavailable; admission requires separate finalized debit evidence")
    paid = onchain.utc(req.rpc("effective-time", "getBlockTime", [slot]))
    cursor = req.rpc("cursor", "getBlock", [slot + 16, {"commitment": "finalized",
                     "transactionDetails": "signatures", "rewards": False}])["signatures"][0]
    history = req.history("boundary-history", req.vote, 50, cursor)
    require_proof(0 < len(history) <= 50 and all(h["confirmationStatus"] == "finalized" for h in history)
                and all(a["slot"] >= b["slot"] for a,b in zip(history, history[1:])), "Unusable vote history")
    index = next((i for i, h in enumerate(history) if h["slot"] < slot), 0)
    require_proof(index > 0, "Missing adjacent transactions across effective slot")
    old, new = history[index], history[index-1]
    values = []
    for row, tag, side in ((old, "before", 1), (new, "after", 0)):
        tx = req.transaction(tag, row["signature"])
        require_proof(tx["transaction"]["signatures"][0] == row["signature"] and tx["slot"] == row["slot"]
                    and tx["meta"]["err"] == row["err"] and tx.get("version") in ("legacy", 0),
                    "Unexpected vote balance transaction")
        values.append(onchain.balances(tx, req.vote)[side])
    require_proof(values[1]-values[0] == amount and values[1] == reward["postBalance"],
                "Adjacent vote balances differ from reported inflation")
    return event("inflation", epoch, slot, amount, slot, paid, str(slot), account=req.vote)


def _address(*seeds):
    """Canonical Solana PDA, rejecting compressed Edwards points in descending bump order."""
    prime = 2**255 - 19
    d = -121665 * pow(121666, -1, prime) % prime
    suffix = decode58(onchain.TIP_PROGRAM) + b"ProgramDerivedAddress"
    for bump in range(255, -1, -1):
        key = sha256(b"".join(seeds) + bytes([bump]) + suffix).digest()
        y = int.from_bytes(key, "little") % (2**255)
        y2 = y*y % prime
        # The Legendre symbol of the quotient equals that of the product.
        if pow((y2-1)*(d*y2+1), (prime-1)//2, prime) == prime-1:
            return key
    raise ValueError("Cannot derive Jito distribution address")


def encode58(key):
    n = int.from_bytes(key, "big")
    chars = []
    while n:
        n, r = divmod(n, 58)
        chars.append(ALPHABET[r])
    return "1"*(len(key)-len(key.lstrip(b"\0"))) + "".join(reversed(chars))


def entitlement(req):
    epoch = req.epoch
    leaf_query = urlencode({"validator_vote_account": req.vote, "epoch": epoch, "stake_authority": onchain.SYSTEM, "limit": 2})
    leaf, = req.fetch("leaf", f"{onchain.JITO}/staker_rewards?{leaf_query}")["rewards"]
    claim = Claim.from_leaf(leaf, req.vote, epoch, beneficiary=leaf["claimant"])
    pool_query = urlencode({"vote_account": req.vote, "epoch": epoch, "limit": 1})
    pool, = req.fetch("pool", f"{onchain.JITO}/validator_rewards?{pool_query}")["rewards"]
    distribution = verified_pool(claim, pool, req.vote, epoch)
    return claim, event("jito", epoch, distribution, claim.lamports, account=claim.beneficiary)


def verified_pool(claim, pool, vote, epoch):
    rate, total = pool["mev_commission"], pool["mev_revenue"]
    require_proof(pool["vote_account"] == vote and pool["epoch"] == epoch
                and pool["claim_status_account"] == claim.status_account and type(rate) is int and 0 <= rate <= 10000
                and type(total) is int and total >= 0 and total*rate//10000 == claim.lamports,
                "Jito commission leaf and dated pool disagree")
    distribution = _address(b"TIP_DISTRIBUTION_ACCOUNT", decode58(vote), epoch.to_bytes(8, "little"))
    require_proof(encode58(_address(b"CLAIM_STATUS", decode58(claim.beneficiary), distribution)) == claim.status_account,
                "Earned epoch differs from canonical Jito status account")
    return encode58(distribution)


def settled(req, claim):
    history = req.history("claim-history", claim.status_account, 10)
    require_proof(isinstance(history, list) and len(history) <= 10, "Invalid claim history")
    issues, seen = [], set()
    for row in reversed(history):
        if row["confirmationStatus"] != "finalized" or row["err"] is not None or row["signature"] in seen:
            continue
        seen.add(row["signature"])
        try:
            tx = req.transaction(f"claim-{len(seen)}", row["signature"])
            return verify_settlement(claim, row, tx)
        except InvalidArchive:
            raise
        except (ValueError, KeyError, TypeError, IndexError) as error:
            issues.append(str(error) if isinstance(error, ProofGap) else "Claim receipt did not reconcile")
        if len(seen) == 3:
            break
    raise ProofGap("No verified settlement in bounded history" + ("; " + "; ".join(issues) if issues else ""))


def examine(transport, first, last, vote):
    events, exceptions = [], []
    for epoch in range(first, last+1):
        for stream in ("inflation", "jito"):
            req = Requests(transport, epoch, vote)
            earned = None
            try:
                if stream == "inflation":
                    earned = inflation(req)
                else:
                    claim, earned = entitlement(req)
                    receipt = settled(req, claim)
                    earned.update(settlement_slot=receipt.slot, settlement_utc=receipt.received_utc,
                                  received_utc=receipt.received_utc, reference=receipt.signature,
                                  instruction=receipt.instruction, verification="reconciled")
            except InvalidArchive:
                raise
            except (ValueError, KeyError, IndexError, TypeError, OverflowError) as error:
                reason = str(error) if isinstance(error, ProofGap) else "Incomplete or unsupported commission evidence"
                exceptions.append(dict(epoch=epoch, stream=stream, reason=reason, evidence=req.names))
            if earned is not None:
                events.append(dict(**earned, evidence=req.names))
    return events, exceptions


def capture(archive, first_epoch, last_epoch, vote=onchain.VOTE):
    bounds(first_epoch, last_epoch)
    public_key(vote)
    name = f"m02-commissions-{first_epoch}-{last_epoch}-{secrets.token_hex(4)}"
    folder = Path(archive).expanduser().resolve() / name
    onchain.require(all(not (p / ".git").exists() for p in (folder, *folder.parents)), "Choose an archive outside Git")
    def admit(body):
        try:
            screen_evidence(body)
        except (ValueError, EOFError, OSError):
            raise InvalidArchive("Commission response rejected by evidence screening") from None

    transport = onchain.Archive(folder, True, screen=admit)
    try:
        examine(transport, first_epoch, last_epoch, vote)
    except InvalidArchive:
        shutil.rmtree(folder)
        raise
    return name, onchain.digest(transport.manifest.read_bytes())


@admission()
def load(store, bundle, pin, periods, vote=onchain.VOTE):
    public_key(vote)
    if bundle.startswith("m09-commissions-"):
        from .commission_records import load_records
        return load_records(store, bundle, pin, periods, vote)
    match = BUNDLE.fullmatch(bundle)
    onchain.require(match and DIGEST.fullmatch(pin), "Invalid public commission bundle name or SHA-256")
    first, last = map(int, match.groups())
    bounds(first, last)
    replay = Replay(store, bundle, pin)
    events, exceptions = examine(replay, first, last, vote)
    if replay.records:
        raise InvalidArchive("Unconsumed records in commission capture")
    for item in [*events, *exceptions]:
        item["evidence"] = [ref for name in item["evidence"] for ref in replay.links[name]]
    for e in events:
        if e["epoch"] not in periods:
            exceptions.append(dict(epoch=e["epoch"], stream=e["stream"], reason="Missing earned epoch boundaries",
                                   evidence=e["evidence"]))
        e["earned_start"], e["earned_end"] = periods.get(e["epoch"], (None, None))
    return events, exceptions
