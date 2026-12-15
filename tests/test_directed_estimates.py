import json
from fractions import Fraction

from validator_ledger import practical_directed_estimates as estimates
from validator_ledger.claims import ALPHABET
from validator_ledger.dashboard_profile import save_json
from validator_ledger.practical_kamino_sources import PROVIDER_MINTS
from validator_ledger.practical_stake_sources import freeze


def observation(slot, time, before, after):
    return dict(slot=slot, timestamp=f"2026-10-{time:02d}T00:00:00Z", before=before, after=after, signature=str(slot))


def epoch(number, first, last):
    return dict(epoch=number, start=f"2026-10-{first:02d}T00:00:00Z", end=f"2026-10-{last:02d}T00:00:00Z")


def test_replayed_principal_uses_minimum_and_drops_on_outflows_without_retagging_inflows():
    # 100 bSOL received for 125 SOL, 20 sent out, unrelated 50 received, 10
    # sent out, then 50 newly directed tokens for 70 SOL.
    lots = {"10": (100, 125), "20": (50, 70)}
    rows = [observation(10, 1, 0, 100), observation(11, 3, 100, 80),
            observation(12, 4, 80, 130), observation(13, 6, 130, 120), observation(20, 7, 120, 170)]
    series = estimates.principal_epochs(lots, rows, [epoch(1, 1, 3), epoch(2, 3, 6), epoch(3, 6, 8), epoch(4, 8, 10)])
    assert series == {2: Fraction(100), 3: Fraction(175, 2), 4: Fraction(315, 2)}


def test_balance_discontinuity_never_carries_a_stale_estimate_forward():
    rows = [observation(10, 1, 0, 100), observation(12, 5, 65, 50)]
    series = estimates.principal_epochs({"10": (100, 125)}, rows, [epoch(2, 2, 4), epoch(3, 4, 6), epoch(4, 6, 8)])
    assert series == {2: Fraction(125)}


def test_missing_transaction_does_not_contaminate_other_epochs():
    rows = [observation(10, 1, 0, 100)]
    series = estimates.principal_epochs({"10": (100, 125)}, rows, [epoch(2, 2, 4), epoch(3, 4, 6)],
                                         unavailable_time="2026-10-04T00:00:00Z")
    assert series == {2: Fraction(125)}


def test_dated_nav_values_retained_tokens_and_excludes_stale_backfill():
    def mark(epoch, **changes):
        return dict(dict(epoch=epoch, capturedAt="2026-10-04T00:00:00Z", slot=200, tokenValueSol="1.5",
                         source="rpc", isStale=False, lastUpdateEpoch=epoch), **changes)

    doc = dict(id=estimates.RATE_SOURCES["SolBlaze"][1], symbol="bSOL",
               snapshots=[mark(2), mark(3, isStale=True), mark(4, source="sanctum"), mark(5, lastUpdateEpoch=4)])
    selected = estimates.nav_marks("SolBlaze", doc)
    assert set(selected) == {"2"}
    rows = [observation(10, 1, 0, 100), observation(11, 3, 100, 80)]
    assert estimates.principal_epochs({"10": (100, 125)}, rows, [epoch(2, 3, 5)], rates={2: Fraction(3, 2)}) == {
        2: Fraction(120)}


def _encoded_deposit(lamports):
    value = int.from_bytes(bytes([14]) + lamports.to_bytes(8, "little"), "big")
    chars = []
    while value:
        value, remainder = divmod(value, 58)
        chars.append(ALPHABET[remainder])
    return "".join(reversed(chars))


def test_token_account_discovery_and_balance_scan_feed_reported_estimates(tmp_path, monkeypatch):
    from datetime import datetime
    from validator_ledger import practical_directed_history as chain
    from tests.test_directed_history import MEMO, TOKEN, VOTE, WALLET, instruction, signature

    def ts(day):
        return int(datetime.fromisoformat(f"2026-10-{day:02d}T00:00:00+00:00").timestamp())

    provider = "Definity"
    mint = PROVIDER_MINTS[provider]
    program, pool = estimates.POOLS[provider]
    account = chain.definsol_token_account(WALLET)
    units = 10**9
    mint_sig = signature(3)["signature"]
    send_sig = signature(2)["signature"]
    older = dict(signature(4), slot=1)
    keys = [dict(pubkey=WALLET, signer=True), dict(pubkey=account, signer=False)]

    def token_balance(qty):
        return [dict(accountIndex=1, mint=mint, owner=WALLET, uiTokenAmount=dict(amount=str(qty * units), decimals=9))]

    deposit = dict(programId=program, accounts=[pool, VOTE, VOTE, WALLET, account], data=_encoded_deposit(125 * units))
    memo = dict(programId=MEMO, parsed=f"direct:{VOTE}")
    inner = [dict(index=0, instructions=[instruction(chain.SYSTEM, "transfer", source=WALLET, destination=VOTE, lamports=125 * units),
                                          instruction(TOKEN, "mintTo", mint=mint, account=account, amount=str(100 * units))])]
    minted = dict(slot=10, blockTime=ts(1),
                  transaction=dict(signatures=[mint_sig], message=dict(accountKeys=keys, instructions=[deposit, memo])),
                  meta=dict(err=None, preTokenBalances=[], postTokenBalances=token_balance(100), innerInstructions=inner))
    sent = dict(slot=20, blockTime=ts(3),
                transaction=dict(signatures=[send_sig], message=dict(accountKeys=keys, instructions=[])),
                meta=dict(err=None, preTokenBalances=token_balance(100), postTokenBalances=token_balance(80)))
    mint_row = dict(signature=mint_sig, slot=10, err=None, blockTime=ts(1))
    send_row = dict(signature=send_sig, slot=20, err=None, blockTime=ts(3))
    signatures = {WALLET: [mint_row, older], account: [send_row, mint_row]}
    transactions = {send_sig: sent, mint_sig: minted}
    calls = []

    def transport(body):
        request = json.loads(body)
        method, params = request["method"], request["params"]
        calls.append((method, params[0]))
        if method == "getSignaturesForAddress":
            data = [] if "before" in params[1] else signatures[params[0]]
        else:
            data = transactions[params[0]]
        return 200, json.dumps(dict(id=1, jsonrpc="2.0", result=data)).encode()

    monkeypatch.setattr(chain, "_read", transport)
    marks = [dict(epoch=2, source="rpc", isStale=False, lastUpdateEpoch=2, slot=40,
                  tokenValueSol="1.5", capturedAt="2026-10-04T00:00:00Z")]
    data = dict(id=estimates.RATE_SOURCES[provider][1], symbol="definSOL", snapshots=marks)
    monkeypatch.setattr(estimates, "_read", lambda _: (200, json.dumps(data).encode()))

    scan = chain.capture_history(tmp_path, VOTE, WALLET, "2026-10-01", "2026-11-01", discover_definity=True)
    assert estimates.capture_wallet(tmp_path, VOTE, scan) == {provider}
    assert calls == [("getSignaturesForAddress", WALLET), ("getSignaturesForAddress", account),
                     ("getSignaturesForAddress", account),
                     ("getTransaction", send_sig), ("getTransaction", mint_sig),
                     ("getSignaturesForAddress", account),
                     ("getSignaturesForAddress", account)]
    estimates.capture_nav(tmp_path, VOTE, {provider})
    result = estimates.wallet_estimates(tmp_path, VOTE, [scan], [epoch(2, 3, 5), epoch(3, 5, 7)], verify=True)
    dated, = result[2][provider]
    basis, = result[3][provider]
    assert dated["estimated_principal_lamports"] == 120 * units and dated["nav_evidence"]
    assert basis["estimated_principal_lamports"] == 100 * units and basis["basis"] == "SOL paid at deposit"
    estimates.capture_wallet(tmp_path, VOTE, scan)
    assert len(calls) == 7

    crossing = dict(epoch=4, start="2026-10-31T04:00:00Z", end="2026-11-01T06:00:00Z")
    transfer_at = int(datetime.fromisoformat("2026-11-01T03:00:00+00:00").timestamp())
    inside = dict(signature(1), slot=30, blockTime=transfer_at)
    outside = dict(signature(0), slot=31, blockTime=transfer_at + 3 * 3600)
    signatures[account] = [outside, inside, *signatures[account]]
    transactions[inside["signature"]] = dict(
        slot=30, blockTime=transfer_at,
        transaction=dict(signatures=[inside["signature"]], message=dict(accountKeys=keys, instructions=[])),
        meta=dict(err=None, preTokenBalances=token_balance(80), postTokenBalances=token_balance(70)))
    assert 4 not in estimates.wallet_estimates(tmp_path, VOTE, [scan], [crossing])

    estimates.capture_wallet(tmp_path, VOTE, scan, get_epochs=lambda: [crossing])
    assert calls[7:] == [("getSignaturesForAddress", account), ("getSignaturesForAddress", account),
                        ("getTransaction", inside["signature"])]
    result = estimates.wallet_estimates(tmp_path, VOTE, [scan], [crossing], verify=True)
    retained, = result[4][provider]
    assert retained["estimated_principal_lamports"] == 87_500_000_000
    assert not estimates.wallet_estimates(tmp_path, VOTE, [scan], [crossing],
                                          registry=[dict(address=WALLET, end_date="2026-11-01")])
    estimates.capture_wallet(tmp_path, VOTE, scan, get_epochs=lambda: [crossing])
    assert len(calls) == 10

    # Older refreshes discarded the cached opening signature from pending work,
    # even when that signature was the final entry in a verified index page.
    replay = estimates._read_replay(tmp_path, VOTE, scan, account)
    assert replay["cursors"][-1] == mint_sig
    replay.pop("evidence")
    replay.update(anchor_seen=False, scan_state="archive ended")
    pin = freeze(estimates.folder(tmp_path, VOTE, "raw"), json.dumps(replay).encode(), {})["sha256"]
    save_json(estimates._path(tmp_path, VOTE, WALLET, account, scan["start"], scan["end"]), {"evidence": pin})
    recovered = estimates.wallet_estimates(tmp_path, VOTE, [scan], [crossing], verify=True)
    assert recovered[4][provider][0]["estimated_principal_lamports"] == 87_500_000_000
    assert len(calls) == 10


def test_solblaze_stake_account_deposit_requires_a_proven_merge_and_wallet_mint():
    from tests.test_directed_history import ACCOUNT, TOKEN, VOTE, WALLET, instruction

    mint = PROVIDER_MINTS["SolBlaze"]
    program, pool = estimates.POOLS["SolBlaze"]
    accounts = [pool, VOTE, VOTE, VOTE, VOTE, pool, VOTE, ACCOUNT]
    deposit = dict(programId=program, accounts=accounts, data=ALPHABET[9])
    keys = [dict(pubkey=WALLET, signer=True), dict(pubkey=VOTE, signer=False), dict(pubkey=ACCOUNT, signer=False)]
    inner = [instruction(estimates.STAKE_PROGRAM, "merge", source=VOTE, destination=pool),
             instruction(TOKEN, "mintTo", mint=mint, account=ACCOUNT, amount="100")]
    balances = [dict(accountIndex=2, mint=mint, owner=WALLET, uiTokenAmount=dict(amount="100", decimals=9))]
    meta = dict(err=None, preBalances=[0, 130, 0], postBalances=[0, 0, 0],
                preTokenBalances=[], postTokenBalances=balances, innerInstructions=[dict(index=0, instructions=inner)])
    tx = dict(slot=10, transaction=dict(signatures=["case"], message=dict(accountKeys=keys, instructions=[deposit])), meta=meta)
    event = dict(provider="SolBlaze", signature="case", slot=10, token_base_units=100)
    assert estimates.deposit_lot(event, tx, WALLET)["funded_lamports"] == 130
    meta["postBalances"][1] = 50
    assert estimates.deposit_lot(event, tx, WALLET) is None
