"""Current finalized native stake observations. The vote is public and wallets are matched locally."""
import json
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .capture import _NoRedirect
from .claims import public_key
from .investments import integer
from .practical_stake_sources import bot_units, folder, freeze
from .amounts import require

RPC = "https://api.mainnet-beta.solana.com"
PROGRAM = "Stake11111111111111111111111111111111111111"
MAX_U64 = 2**64 - 1
# Marinade bond stake accounts have this withdraw authority. The bond is its own provider, never native stake.
BOND_AUTHORITY = "7cgg6KhPd1G8oaoB48RyPDWu7uZs51jUpDYB3eq4VebH"


def _read(request_body):
    request = Request(RPC, data=request_body, headers={"Content-Type": "application/json",
                      "User-Agent": "Validator-Ledger-public-history/1"}, method="POST")
    try:
        response = build_opener(_NoRedirect).open(request, timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read(8_000_001)
        require(len(body) <= 8_000_000, "Native stake response exceeds the local evidence limit")
        return response.status, body


def _positions(result, wallet, vote):
    slot = integer(result["context"]["slot"])
    require(isinstance(result["value"], list), "Unsupported native stake account list")
    seen, positions = {}, []
    for row in result["value"]:
        address = public_key(row["pubkey"])
        account = row["account"]
        require(account["owner"] == PROGRAM and account["data"]["program"] == "stake",
                "Unexpected native stake program")
        parsed = account["data"]["parsed"]
        require(parsed["type"] == "delegated", "Unexpected native account type")
        info = parsed["info"]
        delegation = info["stake"]["delegation"]
        require(delegation["voter"] == vote, "Unexpected native target")
        authorities = info["meta"]["authorized"]
        roles = [role for role in ("staker", "withdrawer") if public_key(authorities[role]) == wallet]
        amount = bot_units(delegation["stake"])
        activation = bot_units(delegation["activationEpoch"])
        deactivation = bot_units(delegation["deactivationEpoch"])
        balance = integer(account["lamports"])
        require(max(amount, balance, activation, deactivation) <= MAX_U64 and
                (deactivation != MAX_U64 or amount <= balance),
                "Invalid native stake amount or epoch")
        if address in seen:
            require(seen[address] == account, "Conflicting duplicate stake account")
            continue
        seen[address] = account
        if roles and authorities["withdrawer"] != BOND_AUTHORITY:
            positions.append(dict(account=address, authority_roles=roles, delegated_lamports=amount, balance_lamports=balance,
                                  activation_epoch=activation, deactivation_epoch=deactivation))
    directed = sum(p["delegated_lamports"] for p in positions if "staker" in p["authority_roles"]
                   and p["deactivation_epoch"] == MAX_U64)
    outgoing = sum(p["delegated_lamports"] for p in positions if "staker" in p["authority_roles"]
                   and p["deactivation_epoch"] != MAX_U64)
    # One account has one staking authority. Withdrawal authority by itself does
    # not establish that this wallet directed it; preserve that role separately.
    return dict(observation_slot=slot, positions=positions, direct_exposure_lamports=directed,
                deactivating_nominal_lamports=outgoing, direct_active_lamports=None if directed or outgoing else 0)


def capture_native(root, vote, wallet):
    """Observe one wallet at the finalized bank. No epoch input is written."""
    public_key(vote)
    public_key(wallet)
    raw = folder(root, vote, "raw")
    now = datetime.now(timezone.utc).isoformat()
    sources, issues, facts = {}, [], {}

    def rpc(method, params):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        body = json.dumps(payload, separators=(",", ":")).encode()
        request = freeze(raw, body, {})
        record = {"method": "POST", "url": RPC, "request": payload, "request_sha256": request["sha256"],
                  "utc": datetime.now(timezone.utc).isoformat(), "http": None}
        sources[method] = record
        status, response = _read(body)
        record["http"] = status
        sources[method] = freeze(raw, response, record)
        require(status == 200, "Native stake RPC retrieval failed")
        reply = json.loads(response)
        require(reply["jsonrpc"] == "2.0" and reply["id"] == payload["id"] and "error" not in reply,
                "Native stake RPC method unavailable")
        return reply["result"]

    try:
        # StakeStateV2::Stake has a four-byte tag followed by 120 bytes
        # of Meta. The delegation's first field is its voter pubkey.
        config = {"commitment": "finalized", "encoding": "jsonParsed", "withContext": True,
                  "filters": [{"memcmp": {"offset": 0, "bytes": "AgAAAA==", "encoding": "base64"}},
                              {"memcmp": {"offset": 124, "bytes": vote}}]}
        facts = _positions(rpc("getProgramAccounts", [PROGRAM, config]), wallet, vote)
        slot = facts["observation_slot"]
        epoch = rpc("getEpochInfo", [{"commitment": "finalized", "minContextSlot": slot}])
        latest, index = integer(epoch["absoluteSlot"]), integer(epoch["slotIndex"])
        require(index < integer(epoch["slotsInEpoch"]) and latest - index <= slot <= latest,
                "Epoch information does not bracket the observation slot")
        facts["observation_epoch"] = integer(epoch["epoch"])
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        issues.append("Epoch unavailable for the observed slot" if facts else
                      "Finalized account enumeration failed or returned an unsupported response")
    detail = []
    if facts:
        detail.append(f"Staking-authority delegation {Decimal(facts['direct_exposure_lamports']) / 10**9:f} SOL")
        if facts["deactivating_nominal_lamports"]:
            detail.append(f"Nominal stake marked for deactivation {Decimal(facts['deactivating_nominal_lamports']) / 10**9:f} SOL")
        detail.append(f"{len(facts['positions'])} matched stake accounts at slot {facts['observation_slot']}")
        if "observation_epoch" in facts:
            detail.append(f"epoch {facts['observation_epoch']}")
        if facts["direct_active_lamports"] is None:
            detail.append("Effective active stake unresolved without stake-history activation data")
        detail.append("Authority observed on chain; beneficial ownership requires a declaration")
    coverage = ("partial current coverage" if issues else "current only") if facts else "unavailable"
    summary = dict(provider="Native", observed_at=now, coverage=coverage, detail=" · ".join(detail + issues))
    envelope = dict(summary=summary, wallet=wallet, vote=vote, facts=facts, sources=sources)
    pin = freeze(folder(root, vote, "current-observations"),
                 json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]
    return dict(summary, evidence=pin)
