import json

import pytest

from tests.public_accounts import OLD_WALLET, VOTE, WALLET
from validator_ledger import practical_native_stake as native
from validator_ledger.practical_pool_sources import current_observations
from validator_ledger.practical_stake_sources import folder


def account(address, staker, withdrawer, amount, deactivation):
    delegation = dict(voter=VOTE, stake=str(amount), activationEpoch="100", deactivationEpoch=str(deactivation))
    info = dict(meta={"authorized": dict(staker=staker, withdrawer=withdrawer)}, stake={"delegation": delegation})
    return {"pubkey": address, "account": {"owner": native.PROGRAM, "lamports": amount + 2282880,
            "data": {"program": "stake", "parsed": {"type": "delegated", "info": info}}}}


@pytest.mark.parametrize("kind", ["observed", "empty", "rpc_error", "conflict", "incomplete", "epoch_boundary"])
def test_native_current_authority_scope_evidence_and_uncertain_activation(tmp_path, monkeypatch, kind):
    matched = account(WALLET, WALLET, WALLET, 1_250_000_000, native.MAX_U64)
    cooling = account(OLD_WALLET, WALLET, OLD_WALLET, 100_000_000, 110)
    cooling["account"]["lamports"] = 20_000_000  # Nominal delegation can persist after withdrawals.
    withdraw_only = account(VOTE, OLD_WALLET, WALLET, 3_000_000_000, native.MAX_U64)
    rows = [matched, matched, cooling, withdraw_only]
    if kind == "empty":
        rows = []
    elif kind == "conflict":
        rows.append(account(WALLET, WALLET, WALLET, 80, 110))
    elif kind == "incomplete":
        del cooling["account"]["data"]["parsed"]["info"]["stake"]["delegation"]["stake"]
    calls = {}

    def transport(body):
        request = json.loads(body)
        method, params = request["method"], request["params"]
        response = dict(jsonrpc="2.0", id=1)
        if method == "getProgramAccounts":
            assert params[0] == native.PROGRAM and params[1]["commitment"] == "finalized"
            assert params[1]["filters"][-1] == {"memcmp": {"offset": 124, "bytes": VOTE}}
            assert WALLET.encode() not in body
            response["result"] = {"context": {"slot": 1000}, "value": rows}
            if kind == "rpc_error":
                response = dict(jsonrpc="2.0", id=1, error={"code": -32010})
        else:
            assert method == "getEpochInfo" and params == [{"commitment": "finalized", "minContextSlot": 1000}]
            response["result"] = dict(absoluteSlot=1010, slotIndex=5 if kind == "epoch_boundary" else 60,
                                      slotsInEpoch=100, epoch=110)
        encoded = json.dumps(response).encode()
        calls[method] = body, encoded
        return 200, encoded

    monkeypatch.setattr(native, "_read", transport)
    summary = native.capture_native(tmp_path, VOTE, WALLET)
    assert current_observations(tmp_path, VOTE) == [summary]
    assert not list(folder(tmp_path, VOTE, "captures").iterdir())
    envelope = json.loads((folder(tmp_path, VOTE, "current-observations") / summary["evidence"]).read_bytes())
    facts = envelope["facts"]
    if kind in {"rpc_error", "conflict", "incomplete"}:
        assert summary["coverage"] == "unavailable" and not facts
    elif kind == "empty":
        assert facts["direct_exposure_lamports"] == facts["direct_active_lamports"] == 0
    else:
        assert facts["direct_exposure_lamports"] == 1_250_000_000
        assert facts["deactivating_nominal_lamports"] == 100_000_000
        assert facts["direct_active_lamports"] is None and len(facts["positions"]) == 3
        assert facts["positions"][0]["authority_roles"] == ["staker", "withdrawer"]
        assert facts["positions"][2]["authority_roles"] == ["withdrawer"]
        if kind == "epoch_boundary":
            assert "observation_epoch" not in facts and summary["coverage"] == "partial current coverage"
        else:
            assert (facts["observation_epoch"], facts["observation_slot"]) == (110, 1000)
    for method, (body, response) in calls.items():
        record = envelope["sources"][method]
        assert record["utc"] and record["method"] == "POST"
        assert (folder(tmp_path, VOTE, "raw") / record["request_sha256"]).read_bytes() == body
        assert (folder(tmp_path, VOTE, "raw") / record["sha256"]).read_bytes() == response
