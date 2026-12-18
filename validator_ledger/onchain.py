"""Read-only Solana RPC and Jito evidence helpers shared by the revenue capture. No signing."""

import gzip
import hashlib
import json
import subprocess
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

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
            for line in self.manifest.read_text(encoding="utf-8").splitlines():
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
                with self.manifest.open("a", encoding="utf-8") as file:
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
