"""Read the reviewed historical Vault and Kamino formats from frozen bytes."""
import hashlib
import json
from decimal import Decimal

from .claims import decode58

from .amounts import require

DIRECT_PROGRAM = "DStkUE3DjxBhVwEGNzv89eni1p7LpYuHSxxm1foggbEv"
WSOL = "So11111111111111111111111111111111111111112"


def one(items):
    values = list(items)
    require(len(values) == 1, "Missing or ambiguous source observation")
    return values[0]


def decode(body):
    return json.loads(body, parse_float=Decimal)


def direction(body, record, wallet, vote):
    tx = decode(body)["result"]
    request = record["request"]
    require(request["method"] == "getTransaction" and request["params"][1]["commitment"] == "finalized" and
            request["params"][0] == tx["transaction"]["signatures"][0], "Direction retrieval is not finalized")
    msg = tx["transaction"]["message"]
    require(tx["meta"]["err"] is None and any(k["signer"] and k["pubkey"] == wallet for k in msg["accountKeys"])
            and "Program log: Instruction: SetStakeTarget" in tx["meta"]["logMessages"] and
            any(ix["programId"] == DIRECT_PROGRAM and ix.get("accounts", [])[0:3:2] == [wallet, vote]
                and decode58(ix["data"]) == hashlib.sha256(b"global:set_stake_target").digest()[:8]
                for ix in msg["instructions"]), "Historical direction lacks supported signed instruction")
    return tx["slot"]
