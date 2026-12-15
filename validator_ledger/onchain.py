"""Read-only Solana RPC and Jito evidence helpers shared by the revenue capture. No signing."""

import gzip
import hashlib
import json
import subprocess
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

VOTE = "Chorus6Kis8tFHA7AowrPMcRJk3LbApHTYpgSNXzY5KE"
SYSTEM = "11111111111111111111111111111111"
TIP_PROGRAM = "4R3gSG8BpU4t19KYj8CfnbtRpnT8gtk4dvTHxVRwc2r7"
RPC = "https://api.mainnet-beta.solana.com"
JITO = "https://kobe.mainnet.jito.network/api/v1"
EPOCHS = (740, 741, 742)
PRECOMPILES = {"Ed25519SigVerify111111111111111111111111111",
               "KeccakSecp256k11111111111111111111111111111"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def one(values):
    value, = values
    return value


def digest(b):
    return hashlib.sha256(b).hexdigest()


def utc(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


class Archive:
    """Keep HTTP entities exactly as delivered, including gzip where offered."""

    def __init__(self, path, live, *, screen=None):
        self.screen = screen
        self.path = path
        self.live = live
        self.records = {}
        self.manifest = path / "manifest.jsonl"
        if live:
            checkout = Path(__file__).resolve().parents[2]
            require(checkout not in path.resolve().parents and path.resolve() != checkout,
                    "choose a new evidence directory outside the checkout")
            path.mkdir(mode=0o700, parents=True, exist_ok=False)
        else:
            for line in self.manifest.read_text().splitlines():
                record = json.loads(line)
                raw = (self.path / record["file"]).read_bytes()
                require(digest(raw) == record["sha256"] and len(raw) == record["bytes"],
                        f"{record['file']} failed manifest verification")
                self.records[record["name"]] = record

    def fetch(self, name, url, payload=None):
        if self.live:
            request = ["curl", "-q", "--silent", "--show-error", "--max-time", "35",
                       "--max-filesize", "5000000", "--proto", "=https",
                       "--header", "Accept-Encoding: gzip", "--write-out", "\\n%{http_code}", url]
            if payload is not None:
                request += ["--header", "Content-Type: application/json", "--data-binary",
                            json.dumps(payload, separators=(",", ":"))]
            for attempt in range(3):
                result = subprocess.run(request, capture_output=True)
                data, _, status = result.stdout.rpartition(b"\n")
                if self.screen:
                    self.screen(data)
                filename = f"{name}-{attempt}.body"
                with (self.path / filename).open("xb") as file:
                    file.write(data)
                record = {"name": name, "url": url, "request": payload, "file": filename,
                          "retrieved_utc": datetime.now(timezone.utc).isoformat(),
                          "http": status.decode(), "curl_exit": result.returncode,
                          "bytes": len(data), "sha256": digest(data)}
                with self.manifest.open("a") as file:
                    file.write(json.dumps(record, sort_keys=True) + "\n")
                if status == b"429" and attempt < 2:
                    time.sleep(12)
                    continue
                break
        else:
            record = self.records[name]
            require((url, payload) == (record["url"], record["request"]), f"{name} request drift")
            data = (self.path / record["file"]).read_bytes()
            require(digest(data) == record["sha256"] and len(data) == record["bytes"],
                    f"{name} raw evidence mismatch")
        require(record["http"] == "200" and record["curl_exit"] == 0,
                f"{name}: HTTP {record['http']} curl {record['curl_exit']}")
        if data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)
        return json.loads(data, parse_float=Decimal)

    def rpc(self, name, method, params):
        response = self.fetch(name, RPC, {"jsonrpc": "2.0", "id": 1, "method": method,
                                         "params": params})
        require("result" in response and response["result"] is not None,
                f"{name} no result: {response.get('error')}")
        return response["result"]


def transaction(store, name, signature):
    tx = store.rpc(name, "getTransaction", [signature, {"commitment": "finalized",
                   "encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])
    require(tx["meta"]["err"] is None and tx["transaction"]["signatures"][0] == signature,
            f"{name} unexpected signature or failed transaction")
    return tx


def balances(tx, address):
    keys = [row["pubkey"] for row in tx["transaction"]["message"]["accountKeys"]]
    i = keys.index(address)
    return tx["meta"]["preBalances"][i], tx["meta"]["postBalances"][i]


def signatures(store, name, address, count, before=None):
    options = {"limit": count, "commitment": "finalized"}
    if before:
        options["before"] = before
    return store.rpc(name, "getSignaturesForAddress", [address, options])


def precompile_signatures(store, prefix, slot, block_transactions):
    """The first instruction-data byte counts signatures for these historical precompiles."""
    counts = []
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    for row in block_transactions:
        tx = row["transaction"]
        keys = {k["pubkey"] for k in tx["accountKeys"]}
        if not (keys & PRECOMPILES):
            continue
        signature = tx["signatures"][0]
        detail = transaction(store, prefix + "precompile-" + signature, signature)
        require(detail["slot"] == slot, "incorrect precompile transaction slot")
        for ix in detail["transaction"]["message"]["instructions"]:
            if ix["programId"] in PRECOMPILES:
                data = ix["data"]
                number = 0
                for char in data:
                    number = number * 58 + alphabet.index(char)
                count = 0 if not data or data.startswith("1") else number.to_bytes(
                    (number.bit_length() + 7) // 8, "big")[0]
                counts.append(count)
    return counts


def inspect_commissions(store, epoch):
    prefix = f"{epoch}-"
    r = one(store.rpc(prefix + "inflation", "getInflationReward",
                      [[VOTE], {"epoch": epoch, "commitment": "finalized"}]))
    boundary = r["effectiveSlot"]
    require(r["epoch"] == epoch and boundary == (epoch + 1) * 432000, "unexpected effective slot")
    t = store.rpc(prefix + "effective-time", "getBlockTime", [boundary])
    cursor_block = store.rpc(prefix + "cursor", "getBlock",
                             [boundary + 16, {"commitment": "finalized",
                              "transactionDetails": "signatures", "rewards": False}])
    cursor = cursor_block["signatures"][0]
    history = signatures(store, prefix + "boundary-history", VOTE, 50, cursor)
    i = next(i for i, x in enumerate(history) if x["slot"] < boundary)
    require(i > 0, "missing post-boundary activity")
    old, new = history[i], history[i - 1]
    before = transaction(store, prefix + "before", old["signature"])
    after = transaction(store, prefix + "after", new["signature"])
    require(before["slot"] == old["slot"] < boundary <= new["slot"] == after["slot"],
            "incorrect boundary transaction ordering")
    window = {"previous_signature": old["signature"], "previous_slot": old["slot"],
              "previous_post": balances(before, VOTE)[1], "next_signature": new["signature"],
              "next_slot": new["slot"], "next_pre": balances(after, VOTE)[0]}

    query = urlencode({"validator_vote_account": VOTE, "epoch": epoch,
                       "stake_authority": SYSTEM, "limit": 2})
    leaf = one(store.fetch(prefix + "leaf", f"{JITO}/staker_rewards?{query}")["rewards"])
    require(leaf["validator_vote_account"] == leaf["claimant"] == VOTE and
            leaf["stake_authority"] == leaf["withdraw_authority"] == SYSTEM and
            leaf["epoch"] == epoch, "expected the validator self-claim")
    status = leaf["claim_status_account"]
    query = urlencode({"vote_account": VOTE, "epoch": epoch, "limit": 1})
    agg = one(store.fetch(prefix + "pool", f"{JITO}/validator_rewards?{query}")["rewards"])
    require(agg["vote_account"] == VOTE and agg["epoch"] == epoch and
            agg["claim_status_account"] == status, "unexpected aggregate")
    claims = signatures(store, prefix + "claim-history", status, 10)
    require(0 < len(claims) < 10, "claim-history pagination needed")
    # In these three examples the first finalized success involving this PDA creates it.
    sig = next(x["signature"] for x in reversed(claims)
               if x["confirmationStatus"] == "finalized" and x["err"] is None)
    tx = transaction(store, prefix + "claim", sig)
    msg = tx["transaction"]["message"]
    ix = one(x for x in msg["instructions"] if x.get("programId") == TIP_PROGRAM)
    distribution, onchain_status, recipient = ix["accounts"][1:4]
    require(recipient == VOTE and onchain_status == status and
            "Program log: Instruction: Claim" in tx["meta"]["logMessages"], "wrong claim accounts")
    require(balances(tx, status)[0] == 0 < balances(tx, status)[1], "expected new claim status")
    receipt = {"signature": sig, "slot": tx["slot"], "time": utc(tx["blockTime"]),
               "distribution": distribution, "status": status, "recipient": recipient,
               "distribution_balances": list(balances(tx, distribution)),
               "recipient_balances": list(balances(tx, VOTE))}

    facts = {"epoch": epoch, "inflation": r, "effective_time": utc(t), "boundary": window,
             "jito_leaf": {"amount": leaf["amount"], "priority_fee_amount": leaf["priority_fee_amount"]},
             "jito_pool": {"mev_revenue": agg["mev_revenue"], "mev_commission": agg["mev_commission"]},
             "receipt": receipt}
    return facts, cursor


def verify_commissions(x):
    r, w, leaf, pool, receipt = (x[k] for k in ("inflation", "boundary", "jito_leaf",
                                                "jito_pool", "receipt"))
    earned = x["epoch"]
    amount = leaf["amount"]
    require(r["epoch"] == earned and w["previous_slot"] < r["effectiveSlot"] <= w["next_slot"],
            "mismatched inflation epoch")
    require(w["next_pre"] - w["previous_post"] == r["amount"] and
            w["next_pre"] == r["postBalance"], "inflation credit or balance mismatch")
    d0, d1 = receipt["distribution_balances"]
    v0, v1 = receipt["recipient_balances"]
    require(receipt["recipient"] == VOTE and receipt["slot"] >= r["effectiveSlot"] and
            amount == v1-v0 == d0-d1, "Jito payout differs from its earned leaf")
    require(amount == pool["mev_revenue"] * pool["mev_commission"] // 10000,
            "within-Jito aggregate differs from validator leaf")
