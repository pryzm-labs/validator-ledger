"""Read the reviewed historical Vault and Kamino formats from frozen bytes."""
import csv
import io
import hashlib
import json
from decimal import Decimal
from fractions import Fraction

from .claims import decode58

from .investments import unique
from .amounts import require

DIRECT_PROGRAM = "DStkUE3DjxBhVwEGNzv89eni1p7LpYuHSxxm1foggbEv"
WSOL = "So11111111111111111111111111111111111111112"


def one(items):
    values = list(items)
    require(len(values) == 1, "Missing or ambiguous source observation")
    return values[0]


def quantity(value):
    n = Fraction(value)
    require(n >= 0, "Negative position observation")
    return round(n)


def holdings(body, wallet):
    rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    return quantity(one(r["balance"] for r in rows if r["wallet"] == wallet))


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


def obligation(body, account, mint, timestamp):
    data = decode(body)
    require(data["obligation"] == account, "Kamino history names a different obligation")
    row = one(r for r in data["history"] if r["timestamp"] == timestamp)
    deposit, borrow = one(row["deposits"]), one(row["borrows"])
    require(row["tag"] == 1 and deposit["mintAddress"] == mint and borrow["mintAddress"] == WSOL,
            "Unsupported Multiply tag, collateral or borrowing asset")
    values = row["obligationSolValues"]
    gross, debt, equity = (Fraction(values[k]) for k in ("collateralValueSol", "debtValueSol", "netValueSol"))
    require(abs(gross - debt - equity) < Fraction(1, 10**9), "Conflicting obligation marks")
    return dict(collateral_units=quantity(deposit["amount"]), borrowed_lamports=quantity(borrow["amount"]),
                marked_collateral_lamports=quantity(gross * 10**9), marked_debt_lamports=quantity(debt * 10**9))


