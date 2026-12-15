"""Reconcile a Jito SOL commission entitlement to a finalized claim receipt."""
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
from struct import unpack_from
from typing import Optional

from . import onchain

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
CLAIM = sha256(b"global:claim").digest()[:8]
CLAIMED_EVENT = sha256(b"event:ClaimedEvent").digest()[:8]


def decode58(value):
    number = 0
    for char in value:
        number = number * 58 + ALPHABET.index(char)
    zeros = len(value) - len(value.lstrip("1"))
    return bytes(zeros) + number.to_bytes((number.bit_length() + 7) // 8, "big")


def public_key(value):
    if not (isinstance(value, str) and 32 <= len(value) <= 44
            and all(c in ALPHABET for c in value) and len(decode58(value)) == 32):
        raise ValueError("Expected a 32-byte base58 account public key")
    return value


@dataclass(frozen=True)
class Claim:
    epoch: int
    beneficiary: str
    status_account: str
    lamports: int
    expires_after_slot: Optional[int]
    vote: Optional[str] = None

    @classmethod
    def from_leaf(cls, leaf, vote, epoch, *, expires_after_slot=None, beneficiary=None):
        """A distinct recipient also requires the dated pool to bind its claim-status account."""
        beneficiary = public_key(beneficiary or vote)
        onchain.require(leaf["claimant"] == beneficiary and leaf["validator_vote_account"] == vote
                    and leaf["epoch"] == epoch
                    and leaf["stake_authority"] == leaf["withdraw_authority"] == onchain.SYSTEM,
                    "Leaf differs from the dated commission beneficiary or epoch")
        amount = leaf["amount"]
        onchain.require(type(amount) is int and 0 <= amount < 2**64, "Invalid Jito leaf amount")
        return cls(epoch, beneficiary, leaf["claim_status_account"], amount, expires_after_slot, vote)


@dataclass(frozen=True)
class Settlement:
    signature: str
    slot: int
    received_utc: Optional[str]
    lamports: int
    distribution: str
    status_account: str
    beneficiary: str
    instruction: str


def claim_instructions(tx):
    outer = tx["transaction"]["message"]["instructions"]
    for index, instruction in enumerate(outer):
        yield str(index), instruction
    for group in tx["meta"].get("innerInstructions") or ():
        parent = group["index"]
        onchain.require(type(parent) is int and 0 <= parent < len(outer), "Invalid parent instruction")
        for index, instruction in enumerate(group["instructions"]):
            yield f"{parent}/{index}", instruction


def emitted_claim(logs, event):
    """Match the event while the distribution program is the executing program."""
    expected = "Program data: " + b64encode(event).decode("ascii")
    stack = []
    matches = 0
    for line in logs:
        parts = line.split()
        if len(parts) == 4 and parts[0] == "Program" and parts[2] == "invoke":
            stack.append(parts[1])
        elif len(parts) == 3 and parts[0] == "Program" and parts[2] == "success":
            onchain.require(stack and stack.pop() == parts[1], "Mismatched invocation logs")
        elif line == expected and stack and stack[-1] == onchain.TIP_PROGRAM:
            matches += 1
    return matches == 1


def verify_settlement(claim, history, tx):
    """Verify one finalized jsonParsed transaction against an independently selected leaf."""
    version = tx.get("version")
    onchain.require(version == "legacy" or (type(version) is int and version == 0),
                "Unsupported Jito transaction version")
    signature, slot = history["signature"], history["slot"]
    onchain.require(history["confirmationStatus"] == "finalized" and history["err"] is None
                and tx["meta"]["err"] is None, "Claim transaction failed or lacks finality")
    onchain.require(tx["transaction"]["signatures"][0] == signature and tx["slot"] == slot
                and all(v is None or type(v) is int for v in (history.get("blockTime"), tx.get("blockTime"))),
                "Claim history and receipt differ")
    # These historical mainnet epochs have 432,000 slots starting from slot zero.
    onchain.require(slot >= (claim.epoch + 1) * 432000, "Receipt predates earned epoch end")
    onchain.require(claim.expires_after_slot is None or slot <= claim.expires_after_slot,
                "Claim transaction after expiry")

    matches = [(loc, ix) for loc, ix in claim_instructions(tx)
               if ix.get("programId") == onchain.TIP_PROGRAM and claim.status_account in ix.get("accounts", ())
               and decode58(ix["data"]).startswith(CLAIM)]
    onchain.require(len(matches) == 1, "Missing or ambiguous Jito claim instruction")
    locator, ix = matches[0]
    accounts = ix["accounts"]
    # Both historical account layouts end with status, claimant, payer and system.
    onchain.require(len(accounts) in (6, 7) and accounts[-4:-2] == [claim.status_account, claim.beneficiary]
                and accounts[-1] == onchain.SYSTEM, "Wrong claim accounts")
    distribution, payer = accounts[1], accounts[-2]
    data = decode58(ix["data"])
    onchain.require(len(data) >= 21, "Truncated claim instruction")
    bump, amount, nodes = unpack_from("<BQI", data, 8)
    onchain.require(amount == claim.lamports and len(data) == 21 + nodes * 32,
                "Instruction and entitlement differ")

    # The successful distribution program enforces its PDAs. Independently bind the
    # actual distribution to this vote + epoch, and the signed status bump to this leaf.
    vote_key, dist_key = decode58(claim.vote or claim.beneficiary), decode58(distribution)
    recipient_key = decode58(claim.beneficiary)
    suffix = decode58(onchain.TIP_PROGRAM) + b"ProgramDerivedAddress"
    seed = b"TIP_DISTRIBUTION_ACCOUNT" + vote_key + claim.epoch.to_bytes(8, "little")
    onchain.require(any(sha256(seed + bytes([i]) + suffix).digest() == dist_key for i in range(255, -1, -1)),
                "Distribution differs from vote and earned epoch")
    status = sha256(b"CLAIM_STATUS" + recipient_key + dist_key + bytes([bump]) + suffix).digest()
    onchain.require(status == decode58(claim.status_account), "Claim-status address differs from leaf")
    event = CLAIMED_EVENT + dist_key + decode58(payer) + recipient_key + amount.to_bytes(8, "little")
    onchain.require(emitted_claim(tx["meta"]["logMessages"], event), "Missing or ambiguous Jito claim event")

    d0, d1 = onchain.balances(tx, distribution)
    v0, v1 = onchain.balances(tx, claim.beneficiary)
    s0, s1 = onchain.balances(tx, claim.status_account)
    onchain.require(d0 - d1 == v1 - v0 == amount and s0 == 0 < s1, "Claim balances do not reconcile")
    times = {v for v in (history.get("blockTime"), tx.get("blockTime")) if v is not None}
    instant = onchain.utc(times.pop()) if len(times) == 1 else None
    return Settlement(signature, slot, instant, amount, distribution,
                      claim.status_account, claim.beneficiary, locator)


