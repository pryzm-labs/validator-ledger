"""Single-validator liquid staking tokens: pools, rate points and wallet estimates, from synthetic data."""
import base64
import gzip
from functools import partial
from decimal import Decimal
from hashlib import sha256

import pytest

from validator_ledger import practical_lst as lst
from validator_ledger import practical_multi_stake as model
from validator_ledger.allocation import utc
from validator_ledger.practical_directed_history import definsol_token_account
from validator_ledger.practical_kamino_sources import PROVIDER_MINTS
from validator_ledger.practical_multi_stake import COVERAGE
from validator_ledger.practical_stake import _owner_status, save_wallet, wallets
from validator_ledger.stake_pools import POOL_PROGRAMS, encode58, find_program_address, validator_stake_address

from public_accounts import OLD_WALLET, VOTE, WALLET
from test_stake_pools import synthetic_list_bytes, synthetic_pool_bytes

SLOTS = 432_000
RENT = 2_282_880
POOL = find_program_address([b"synthetic pool"], POOL_PROGRAMS[1])[0]
OTHER_VOTE = OLD_WALLET
SANCTUM = POOL_PROGRAMS[1]
REFUSAL = "Only a pool that stakes with this validator alone can be added."
# The Task 1 builder puts the validator list and the mint at WALLET and the reserve at VOTE.
MINT, RESERVE, LIST = WALLET, VOTE, WALLET
OWNER = OLD_WALLET


def signature(tag):
    return encode58(sha256(tag.encode()).digest() * 2)


def epoch_row(number, first, last):
    return dict(epoch=number, start=f"2026-10-{first:02d}T00:00:00Z", end=f"2026-10-{last:02d}T00:00:00Z")


def stamp(day):
    return int(utc(f"2026-10-{day:02d}T12:00:00Z").timestamp())


def reader(pool_bytes, list_bytes, program=SANCTUM):
    return lambda address: (program, {POOL: pool_bytes, LIST: list_bytes}[address])


def test_listed_pools_keeps_only_this_validators_single_validator_pools():
    text = f"""
# Synthetic list in the published layout
[[sanctum_lst_list]]
name = "Synthetic Staked SOL"
symbol = "synSOL"
mint = "{MINT}"
decimals = 9
pool = {{ program = "SanctumSpl", pool = "{POOL}", validator_list = "{LIST}", vote_account = "{VOTE}" }}

[[sanctum_lst_list]]
name = "Other Staked SOL"
symbol = "othSOL"
mint = "{OLD_WALLET}"

[sanctum_lst_list.pool]
program = "SanctumSpl"
pool = "{OLD_WALLET}"
vote_account = "{OTHER_VOTE}"

[[sanctum_lst_list]]
name = "Multi Staked SOL"
symbol = "mulSOL"
mint = "{WALLET}"

[sanctum_lst_list.pool]
program = "SanctumSplMulti"
pool = "{WALLET}"
vote_account = "{VOTE}"
"""
    rows = lst.listed_pools(text, VOTE)
    assert rows == [dict(name="Synthetic Staked SOL", symbol="synSOL", mint=MINT, pool=POOL, program=SANCTUM)]


def test_a_multi_validator_pool_is_refused(tmp_path):
    two = synthetic_list_bytes([{"vote": VOTE}, {"vote": OTHER_VOTE}])
    with pytest.raises(ValueError, match="^" + REFUSAL + "$"):
        lst.save_pool(tmp_path, VOTE, POOL, read_account=reader(synthetic_pool_bytes(), two))
    assert lst.pools(tmp_path, VOTE) == []


def test_a_pool_for_another_validator_is_refused(tmp_path):
    other = synthetic_list_bytes([{"vote": OTHER_VOTE}])
    with pytest.raises(ValueError, match="^" + REFUSAL + "$"):
        lst.save_pool(tmp_path, VOTE, POOL, read_account=reader(synthetic_pool_bytes(), other))
    empty = synthetic_list_bytes([])
    with pytest.raises(ValueError, match="^" + REFUSAL + "$"):
        lst.save_pool(tmp_path, VOTE, POOL, read_account=reader(synthetic_pool_bytes(), empty))


def test_a_saved_pool_keeps_its_row_and_refuses_duplicates_and_other_programs(tmp_path):
    read = reader(synthetic_pool_bytes(), synthetic_list_bytes([{"vote": VOTE, "seed": 7}]))
    with pytest.raises(ValueError, match="isn’t a supported stake pool"):
        lst.save_pool(tmp_path, VOTE, POOL, read_account=reader(synthetic_pool_bytes(), synthetic_list_bytes(),
                                                                 program=WALLET))
    row = lst.save_pool(tmp_path, VOTE, POOL, read_account=read)
    assert {k: row[k] for k in ("pool", "program", "mint", "reserve", "validator_seed")} == dict(
        pool=POOL, program=SANCTUM, mint=MINT, reserve=RESERVE, validator_seed=7)
    assert set(row) == {"pool", "program", "mint", "name", "reserve", "validator_seed", "added_utc"}
    assert lst.pools(tmp_path, VOTE) == [row]
    with pytest.raises(ValueError, match="already added"):
        lst.save_pool(tmp_path, VOTE, POOL, read_account=read)
    lst.remove_pool(tmp_path, VOTE, POOL)
    assert lst.pools(tmp_path, VOTE) == []


def test_rate_is_linear_between_points_and_flat_outside():
    points = [(900, Decimal("1.1")), (910, Decimal("1.2"))]
    assert lst.rate_at(points, 905) == Decimal("1.15")
    assert lst.rate_at(points, 899) == Decimal("1.1")
    assert lst.rate_at(points, 915) == Decimal("1.2")
    assert lst.rate_at(points, 910) == Decimal("1.2")
    assert lst.rate_at([], 905) is None


def withdraw_tx(sig, slot, *, reserve_pre=10_000_000_000, reserve_post=8_645_690_000, burned=1_000_000_000,
                fee=1_000_000, requested=None, instruction=16, program=SANCTUM, inner=False, err=None):
    user_tokens = find_program_address([b"user tokens"], SANCTUM)[0]
    fee_tokens = find_program_address([b"fee tokens"], SANCTUM)[0]
    keys = [OWNER, RESERVE, user_tokens, fee_tokens, POOL, MINT]
    data = encode58(bytes([instruction]) + (burned if requested is None else requested).to_bytes(8, "little"))
    call = dict(programId=program, accounts=[POOL, OTHER_VOTE, OWNER, user_tokens, RESERVE, OWNER, fee_tokens, MINT],
                data=data)

    def balance(index, amount):
        return dict(accountIndex=index, mint=MINT, owner=OWNER, uiTokenAmount=dict(amount=str(amount), decimals=9))

    return dict(slot=slot, blockTime=stamp(1), transaction=dict(signatures=[sig], message=dict(
        accountKeys=[dict(pubkey=k, signer=k == OWNER, writable=True) for k in keys],
        instructions=[] if inner else [call])),
        meta=dict(err=err, preBalances=[5, reserve_pre, 0, 0, 0, 0], postBalances=[5, reserve_post, 0, 0, 0, 0],
                  innerInstructions=[dict(index=0, instructions=[call])] if inner else [],
                  preTokenBalances=[balance(2, 3_000_000_000), balance(3, 10)],
                  postTokenBalances=[balance(2, 3_000_000_000 - burned), balance(3, 10 + fee)]))


ROW = dict(pool=POOL, program=SANCTUM, mint=MINT, reserve=RESERVE, validator_seed=0, name="Synthetic")


def test_withdraw_sol_rate_from_a_synthetic_transaction():
    sig = signature("withdraw")
    expected = Decimal(1_354_310_000) / Decimal(999_000_000)
    assert lst.withdraw_sol_rate(withdraw_tx(sig, 1), ROW) == expected
    assert lst.withdraw_sol_rate(withdraw_tx(sig, 1, inner=True), ROW) == expected
    assert lst.withdraw_sol_rate(withdraw_tx(sig, 1, instruction=14), ROW) is None      # DepositSol
    assert lst.withdraw_sol_rate(withdraw_tx(sig, 1, requested=5), ROW) is None         # burn does not match
    assert lst.withdraw_sol_rate(withdraw_tx(sig, 1, program=POOL_PROGRAMS[0]), ROW) is None
    assert lst.withdraw_sol_rate(withdraw_tx(sig, 1, err={"x": 1}), ROW) is None
    assert lst.withdraw_sol_rate({"meta": None}, ROW) is None


def test_wallet_estimate_is_held_tokens_times_rate_capped_at_the_pool():
    assert lst.wallet_amount(2_000_000_000, Decimal("1.2"), 2_000_000_000) == 2_000_000_000
    assert lst.wallet_amount(2_000_000_000, Decimal("1.2"), 5_000_000_000) == 2_400_000_000
    assert lst.wallet_amount(3, Decimal("0.5"), 10) == 2           # 1.5 rounds half up
    assert lst.wallet_amount(2_000_000_000, Decimal("1.2"), None) is None


def test_no_saved_pool_is_confirmed_absent_every_epoch(tmp_path):
    history = dict(epochs=[epoch_row(900, 1, 3), epoch_row(901, 3, 5)])
    profile = dict(vote=VOTE, start_month="2026-10", end_month="2026-10")
    absent = dict(pool_total=0, pool_coverage="confirmed absent", wallets={}, rate_basis=None)
    assert lst.lst_estimates(tmp_path, profile, history) == {900: absent, 901: absent}


def test_coverage_strings_match_the_stake_model():
    assert {lst.ABSENT, lst.RECORD, lst.MISSING, lst.FAILED, lst.UNSUPPORTED} <= set(COVERAGE)


def test_token_account_matches_the_associated_token_derivation():
    assert lst.token_account(OWNER, PROVIDER_MINTS["Definity"]) == definsol_token_account(OWNER)


class Chain:
    """A synthetic RPC answering by method and address."""

    def __init__(self):
        self.pool = synthetic_pool_bytes(epoch=902)
        self.list = synthetic_list_bytes([{"vote": VOTE}])
        self.rewards = {}
        self.signatures = {}
        self.transactions = {}
        self.token_account = None
        self.calls = []

    def __call__(self, raw, archive, method, params):
        self.calls.append((method, params))
        if method == "getAccountInfo":
            address, options = params
            if options["encoding"] == "base64":
                data = {POOL: self.pool, LIST: self.list}[address]
                return dict(value=dict(owner=SANCTUM, data=[base64.b64encode(data).decode(), "base64"])), "0" * 64
            if address == lst.token_account(OWNER, MINT):
                return dict(value=self.token_account), "0" * 64
            info = dict(stake=dict(delegation=dict(activationEpoch="800", voter=VOTE)),
                        meta=dict(authorized=dict(withdrawer=OWNER), rentExemptReserve=str(RENT)))
            return dict(value=dict(data=dict(parsed=dict(info=info)))), "0" * 64
        if method == "getInflationReward":
            epoch = params[1]["epoch"]
            if epoch not in self.rewards:
                raise OSError("synthetic failure")
            value = self.rewards[epoch]
            return [None if value is None else dict(postBalance=value + RENT)], "0" * 64
        if method == "getSignaturesForAddress":
            rows = self.signatures.get(params[0], [])
            before = params[1].get("before")
            if before:
                rows = rows[[r["signature"] for r in rows].index(before) + 1:]
            until = params[1].get("until")
            if until:
                rows = rows[:[r["signature"] for r in rows].index(until)]
            return rows[:params[1]["limit"]], "0" * 64
        if method == "getTransaction":
            return self.transactions[params[0]], "0" * 64
        raise AssertionError(method)


def saved_pool(root, chain):
    return lst.save_pool(root, VOTE, POOL, read_account=reader(chain.pool, chain.list))


def history_of(*epochs):
    rows = {900: (1, 3), 901: (3, 5), 902: (5, 7), 904: (9, 11), 905: (11, 13), 906: (13, 15)}
    return dict(epochs=[epoch_row(e, *rows[e]) for e in epochs])


PROFILE = dict(vote=VOTE, start_month="2026-10", end_month="2026-10")


def test_a_pool_that_later_adds_validators_keeps_earlier_epochs(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    chain.rewards = {904: 4_000_000_000, 905: 5_000_000_000, 906: 6_000_000_000}
    chain.pool = synthetic_pool_bytes(epoch=905)
    nothing = lambda seconds: None
    lst.capture_pool_history(tmp_path, VOTE, [904, 905, 906], call=chain, pause=nothing)
    chain.pool = synthetic_pool_bytes(epoch=906)
    chain.list = synthetic_list_bytes([{"vote": VOTE}, {"vote": OTHER_VOTE}])
    lst.capture_pool_history(tmp_path, VOTE, [904, 905, 906], call=chain, pause=nothing)
    result = lst.lst_estimates(tmp_path, PROFILE, history_of(904, 905, 906))
    assert result[905] == dict(pool_total=5_000_000_000, pool_coverage="historical record", wallets={}, rate_basis=None)
    assert result[906] == dict(pool_total=None, pool_coverage="unsupported integration", wallets={}, rate_basis=None)


def test_pool_history_keeps_saved_epochs_and_marks_failures(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    chain.rewards = {900: 3_000_000_000, 901: None}
    nothing = lambda seconds: None
    assert lst.capture_pool_history(tmp_path, VOTE, [900, 901, 902], call=chain, pause=nothing) == dict(gaps=2, unchecked=0)
    stake = validator_stake_address(POOL, VOTE, 0, SANCTUM)
    assert ("getAccountInfo", [stake, {"encoding": "jsonParsed", "commitment": "finalized"}]) in chain.calls
    chain.rewards = {}
    chain.calls.clear()
    assert lst.capture_pool_history(tmp_path, VOTE, [900, 901, 902], call=chain, pause=nothing) == dict(gaps=2, unchecked=0)
    asked = [p[1]["epoch"] for m, p in chain.calls if m == "getInflationReward"]
    assert asked == [901, 902]                         # a recorded epoch is not read again
    result = lst.lst_estimates(tmp_path, PROFILE, history_of(900, 901, 902))
    assert [(result[e]["pool_total"], result[e]["pool_coverage"]) for e in (900, 901, 902)] == [
        (3_000_000_000, "historical record"), (None, "missing history"), (None, "retrieval failed")]


class PoolOutage(Chain):
    """The pool account can't be read, so its validator list isn't checked again; its stake still can be."""

    def __call__(self, raw, archive, method, params):
        if method == "getAccountInfo" and params[0] == POOL:
            raise OSError("synthetic outage")
        return super().__call__(raw, archive, method, params)


@pytest.mark.stake_pool_fetch
def test_a_pool_whose_validator_list_cannot_be_read_again_is_reported(tmp_path, monkeypatch):
    from functools import partial

    from validator_ledger import practical_capital_dashboard

    chain = PoolOutage()
    saved_pool(tmp_path, chain)
    chain.rewards = {900: 3_000_000_000, 901: 2_000_000_000}
    nothing = lambda seconds: None
    assert lst.capture_pool_history(tmp_path, VOTE, [900, 901], call=chain, pause=nothing) == dict(gaps=0, unchecked=1)
    assert lst._pool_state(tmp_path, VOTE, POOL)["epochs"]["900"]["coverage"] == "historical record"
    monkeypatch.setattr(lst, "refresh_list", lambda *args, **kwargs: [])
    for name in ("capture_pool_history", "capture_rate_points"):
        monkeypatch.setattr(lst, name, partial(getattr(lst, name), call=chain))
    message = practical_capital_dashboard.capture_stake_pools(
        tmp_path, PROFILE, history_of(900, 901), [900, 901], lambda *args, **kwargs: None)
    assert "Liquid staking pools: 1 pool not checked for other validators, so its stake still counts." in message


def token_tx(sig, slot, day, before, after):
    account = lst.token_account(OWNER, MINT)

    def balance(amount):
        return [dict(accountIndex=1, mint=MINT, owner=OWNER, uiTokenAmount=dict(amount=str(amount), decimals=9))]

    return dict(slot=slot, blockTime=stamp(day), transaction=dict(signatures=[sig], message=dict(
        accountKeys=[dict(pubkey=OWNER, signer=True), dict(pubkey=account, signer=False)], instructions=[])),
        meta=dict(err=None, preBalances=[0, 0], postBalances=[0, 0],
                  preTokenBalances=balance(before), postTokenBalances=balance(after)))


def test_captures_feed_wallet_estimates_from_saved_data_only(tmp_path, monkeypatch):
    chain = Chain()
    saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic"))
    history = history_of(900, 901, 902)
    # Pool stake on the validator: 3 SOL, then 2 SOL, then unknown.
    chain.rewards = {900: 3_000_000_000, 901: 2_000_000_000, 902: None}
    lst.capture_pool_history(tmp_path, VOTE, [900, 901, 902], call=chain, pause=lambda s: None)
    # Rate: a WithdrawSol in epoch 900 paying 1.1 SOL per token, and 1.2 today at epoch 902.
    withdraw = signature("withdraw 900")
    chain.signatures[RESERVE] = [dict(signature=withdraw, slot=900 * SLOTS + 5, blockTime=stamp(2), err=None)]
    chain.transactions[withdraw] = withdraw_tx(withdraw, 900 * SLOTS + 5, reserve_post=8_900_000_000, fee=0)
    assert lst.capture_rate_points(tmp_path, VOTE, [900, 901, 902], call=chain) == dict(gaps=0)
    # Tokens: 1 held, 2 from the 2nd, 1.5 from the 4th; an older transaction lies before the period.
    first, second, old = signature("in 1"), signature("in 2"), signature("old")
    chain.signatures[lst.token_account(OWNER, MINT)] = [
        dict(signature=second, slot=901 * SLOTS + 9, blockTime=stamp(4), err=None),
        dict(signature=first, slot=900 * SLOTS + 9, blockTime=stamp(2), err=None),
        dict(signature=old, slot=890 * SLOTS, blockTime=stamp(1) - 30 * 86_400, err=None)]
    chain.transactions[first] = token_tx(first, 900 * SLOTS + 9, 2, 1_000_000_000, 2_000_000_000)
    chain.transactions[second] = token_tx(second, 901 * SLOTS + 9, 4, 2_000_000_000, 1_500_000_000)
    assert lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=chain) == dict(gaps=0)
    assert old not in [p[0] for m, p in chain.calls if m == "getTransaction"]

    def offline(*args):
        raise AssertionError("lst_estimates must not read the network")

    monkeypatch.setattr(lst, "_rpc", offline)
    result = lst.lst_estimates(tmp_path, PROFILE, history)
    # 900: lowest 1 token × 1.1 = 1.1 SOL. 901: lowest 1.5 tokens × 1.15 = 1.725 SOL. 902: pool unknown.
    assert result[900] == dict(pool_total=3_000_000_000, pool_coverage="historical record",
                               wallets={OWNER: 1_100_000_000}, rate_basis="exact")
    assert result[901] == dict(pool_total=2_000_000_000, pool_coverage="historical record",
                               wallets={OWNER: 1_725_000_000}, rate_basis="interpolated")
    assert result[902] == dict(pool_total=None, pool_coverage="missing history", wallets={}, rate_basis="exact")


def test_a_wallet_without_token_transactions_holds_its_current_balance(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic"))
    chain.rewards = {900: 3_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [900], call=chain, pause=lambda s: None)
    lst.capture_rate_points(tmp_path, VOTE, [900], call=chain)
    chain.token_account = dict(data=dict(parsed=dict(info=dict(mint=MINT, owner=OWNER, tokenAmount=dict(
        amount="500000000", decimals=9)))))
    assert lst.capture_wallet_tokens(tmp_path, PROFILE, history_of(900), call=chain) == dict(gaps=0)
    # 0.5 token at today's 1.2 SOL per token.
    assert lst.lst_estimates(tmp_path, PROFILE, history_of(900))[900]["wallets"] == {OWNER: 600_000_000}


def test_rate_points_read_only_the_period_plus_one_epoch(tmp_path):
    chain = Chain()
    row = saved_pool(tmp_path, chain)
    early, inside, late = signature("early"), signature("inside"), signature("late")
    chain.signatures[RESERVE] = [
        dict(signature=late, slot=905 * SLOTS, blockTime=stamp(9), err=None),
        dict(signature=inside, slot=899 * SLOTS + 1, blockTime=stamp(1), err=None),
        dict(signature=early, slot=890 * SLOTS, blockTime=stamp(1), err=None)]
    chain.transactions[inside] = withdraw_tx(inside, 899 * SLOTS + 1, reserve_post=8_800_000_000, fee=0)
    points = lst.rate_points(tmp_path, [], row, [900, 901, 902], call=chain)
    assert points == [(899, Decimal("1.2")), (902, Decimal("1.2"))]
    read = [p[0] for m, p in chain.calls if m == "getTransaction"]
    assert read == [inside]


def test_refresh_list_freezes_the_list_and_reads_it_back(tmp_path):
    text = f'[[sanctum_lst_list]]\nname = "Synthetic"\nsymbol = "synSOL"\nmint = "{MINT}"\n' \
           f'pool = {{ program = "SanctumSpl", pool = "{POOL}", vote_account = "{VOTE}" }}\n'
    assert lst.saved_list(tmp_path, VOTE) == []
    urls = []

    def read(url):
        urls.append(url)
        return 200, text.encode()

    assert [r["pool"] for r in lst.refresh_list(tmp_path, VOTE, read=read)] == [POOL]
    assert urls == [lst.SANCTUM_LIST]
    with pytest.raises(OSError):
        lst.refresh_list(tmp_path, VOTE, read=lambda url: (503, b"busy"))
    assert [r["pool"] for r in lst.saved_list(tmp_path, VOTE)] == [POOL]


def test_a_list_past_the_size_limit_is_refused_not_cut_short(tmp_path, monkeypatch):
    entry = f'[[sanctum_lst_list]]\nname = "Synthetic"\nsymbol = "synSOL"\nmint = "{MINT}"\n' \
            f'pool = {{ program = "SanctumSpl", pool = "{POOL}", vote_account = "{VOTE}" }}\n'
    assert [r["pool"] for r in lst.refresh_list(tmp_path, VOTE, read=lambda url: (200, entry.encode()))] == [POOL]
    # The reader stops one byte past the limit, so a body that long was cut short and must not be parsed.
    monkeypatch.setattr(lst, "LIST_LIMIT", len(entry))
    with pytest.raises(OSError):
        lst.refresh_list(tmp_path, VOTE, read=lambda url: (200, (entry + "#").encode()))
    assert [r["pool"] for r in lst.saved_list(tmp_path, VOTE)] == [POOL]


def test_a_later_fetch_adds_newer_token_transactions(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic"))
    history = history_of(900, 901)
    chain.rewards = {900: 3_000_000_000, 901: 3_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [900, 901], call=chain, pause=lambda s: None)
    lst.capture_rate_points(tmp_path, VOTE, [900, 901], call=chain)
    chain.token_account = dict(data=dict(parsed=dict(info=dict(mint=MINT, owner=OWNER, tokenAmount=dict(
        amount="500000000", decimals=9)))))
    lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=chain)
    sold = signature("sold")
    account = lst.token_account(OWNER, MINT)
    chain.signatures[account] = [dict(signature=sold, slot=901 * SLOTS + 9, blockTime=stamp(4), err=None)]
    chain.transactions[sold] = token_tx(sold, 901 * SLOTS + 9, 4, 500_000_000, 0)
    assert lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=chain) == dict(gaps=0)
    result = lst.lst_estimates(tmp_path, PROFILE, history)
    assert (result[900]["wallets"], result[901]["wallets"]) == ({OWNER: 600_000_000}, {OWNER: 0})
    chain.calls.clear()
    assert lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=chain) == dict(gaps=0)
    pages = [p[1] for m, p in chain.calls if m == "getSignaturesForAddress"]
    assert pages == [dict(commitment="finalized", limit=lst.PAGE_SIZE, until=sold)]
    assert not [m for m, p in chain.calls if m == "getTransaction"]


def test_an_unreadable_token_transaction_is_given_up_and_leaves_only_its_span_unknown(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic"))
    epochs = [900, 901, 902, 904]
    history = history_of(*epochs)
    chain.rewards = dict.fromkeys(epochs, 3_000_000_000)
    lst.capture_pool_history(tmp_path, VOTE, epochs, call=chain, pause=lambda s: None)
    lst.capture_rate_points(tmp_path, VOTE, epochs, call=chain)      # today's 1.2 SOL per token only
    # 1 → 2 tokens on the 2nd, an unreadable transaction on the 4th, then 3 → 2 tokens on the 6th.
    first, bad, third = signature("first"), signature("unreadable"), signature("third")
    chain.signatures[lst.token_account(OWNER, MINT)] = [
        dict(signature=third, slot=902 * SLOTS + 9, blockTime=stamp(6), err=None),
        dict(signature=bad, slot=901 * SLOTS + 9, blockTime=stamp(4), err=None),
        dict(signature=first, slot=900 * SLOTS + 9, blockTime=stamp(2), err=None)]
    chain.transactions[first] = token_tx(first, 900 * SLOTS + 9, 2, 1_000_000_000, 2_000_000_000)
    chain.transactions[bad] = dict(slot=901 * SLOTS + 9, blockTime=stamp(4), transaction=dict(signatures=[bad]),
                                   meta=dict(err=None))
    chain.transactions[third] = token_tx(third, 902 * SLOTS + 9, 6, 3_000_000_000, 2_000_000_000)

    def reads_of_bad():
        return [p[0] for m, p in chain.calls if m == "getTransaction"].count(bad)

    # Three tries, each a gap; then it is recorded as unreadable, still a gap, and never read again.
    for tries in (1, 2, 3, 3):
        assert lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=chain) == dict(gaps=1)
        assert reads_of_bad() == tries
    result = lst.lst_estimates(tmp_path, PROFILE, history)
    # 900: lowest 1 token x 1.2. 901 and 902: the balance from the 4th to the 6th is unknown.
    # 904: after the next readable transaction, 2 tokens x 1.2 again.
    assert [result[e]["wallets"] for e in epochs] == [{OWNER: 1_200_000_000}, {}, {}, {OWNER: 2_400_000_000}]


def test_network_errors_do_not_use_up_a_token_transactions_tries(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic"))
    history = history_of(900, 901)
    chain.rewards = {900: 3_000_000_000, 901: 3_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [900, 901], call=chain, pause=lambda s: None)
    lst.capture_rate_points(tmp_path, VOTE, [900, 901], call=chain)      # today's 1.2 SOL per token only
    sale = signature("sale")
    chain.signatures[lst.token_account(OWNER, MINT)] = [dict(signature=sale, slot=901 * SLOTS + 9,
                                                             blockTime=stamp(4), err=None)]
    chain.transactions[sale] = token_tx(sale, 901 * SLOTS + 9, 4, 1_000_000_000, 0)
    replies = ["outage"] * (lst.TOKEN_TRIES + 1) + ["garbled"]

    def flaky(raw, archive, method, params):
        if method == "getTransaction" and replies:
            if replies.pop(0) == "outage":
                raise OSError("connection reset")
            return dict(slot=params[0]), "digest"       # one garbled reply: a real, counted try
        return chain(raw, archive, method, params)

    # More failed connections than the tries allowed, then one garbled reply: each fetch is a gap. Only the
    # garbled reply counts as a try, so the transaction is still pending rather than given up.
    for _ in range(lst.TOKEN_TRIES + 2):
        assert lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=flaky) == dict(gaps=1)
    # Once the connection works the transaction is read: 1 token x 1.2 until the 4th, then none.
    assert lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=flaky) == dict(gaps=0)
    result = lst.lst_estimates(tmp_path, PROFILE, history)
    assert (result[900]["wallets"], result[901]["wallets"]) == ({OWNER: 1_200_000_000}, {OWNER: 0})


def test_a_token_balance_that_does_not_chain_leaves_the_wallet_out(tmp_path):
    state = dict(checked_utc="2026-12-01T00:00:00+00:00", pending={}, scan_state="reached start", floor="2026-10-01T00:00:00+00:00", balance=None,
                 transactions={"a": dict(slot=1, timestamp="2026-10-02T00:00:00+00:00", before=1, after=5),
                               "b": dict(slot=2, timestamp="2026-10-06T00:00:00+00:00", before=4, after=2)})
    # The break at the 6th leaves the earlier epoch standing and the epoch around it out.
    assert lst._held(state, utc("2026-10-01T00:00:00Z"), utc("2026-10-03T00:00:00Z")) == 1
    assert lst._held(state, utc("2026-10-05T00:00:00Z"), utc("2026-10-07T00:00:00Z")) is None
    state["transactions"]["b"]["before"] = 5
    assert lst._held(state, utc("2026-10-05T00:00:00Z"), utc("2026-10-07T00:00:00Z")) == 2
    assert lst._held(state, utc("2026-09-29T00:00:00Z"), utc("2026-10-01T00:00:00Z")) is None   # before the floor
    state["scan_state"] = "in progress"                       # an earlier floor still being read
    assert lst._held(state, utc("2026-10-01T00:00:00Z"), utc("2026-10-03T00:00:00Z")) is None


def test_rate_basis_says_how_each_epochs_rate_was_found():
    points = [(900, Decimal("1.1")), (910, Decimal("1.2"))]
    assert [lst.rate_basis(points, e) for e in (900, 905, 910, 899, 915)] == [
        "exact", "interpolated", "exact", lst.EXTENDED, lst.EXTENDED]
    assert lst.EXTENDED == "extended from the nearest point"
    assert lst.rate_basis([], 905) is None


def test_a_period_without_an_exact_point_counts_a_gap_and_says_the_rate_is_extended(tmp_path):
    chain = Chain()
    saved_pool(tmp_path, chain)
    chain.rewards = {904: 4_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [904], call=chain, pause=lambda s: None)
    # Today's point is at epoch 902 and the reserve shows no WithdrawSol near 904.
    assert lst.capture_rate_points(tmp_path, VOTE, [904], call=chain) == dict(gaps=1)
    assert lst.lst_estimates(tmp_path, PROFILE, history_of(904))[904]["rate_basis"] == lst.EXTENDED


def test_the_reserve_scan_resumes_from_its_saved_cursor(tmp_path, monkeypatch):
    monkeypatch.setattr(lst, "RATE_PAGES", 1)
    monkeypatch.setattr(lst, "PAGE_SIZE", 2)
    chain = Chain()
    chain.pool = synthetic_pool_bytes(epoch=950)
    saved_pool(tmp_path, chain)
    sigs = [signature(f"reserve {n}") for n in range(5)]
    slots = [905 * SLOTS, 904 * SLOTS, 903 * SLOTS, 900 * SLOTS + 5, 890 * SLOTS]
    chain.signatures[RESERVE] = [dict(signature=s, slot=slot, blockTime=stamp(1), err=None) for s, slot in zip(sigs, slots)]
    chain.transactions[sigs[3]] = withdraw_tx(sigs[3], slots[3], reserve_post=8_900_000_000, fee=0)

    def pages():
        found = [p[1].get("before") for m, p in chain.calls if m == "getSignaturesForAddress"]
        chain.calls.clear()
        return found

    assert lst.capture_rate_points(tmp_path, VOTE, [900, 901], call=chain) == dict(gaps=1)
    assert pages() == [None]
    assert lst.capture_rate_points(tmp_path, VOTE, [900, 901], call=chain) == dict(gaps=0)
    assert pages() == [sigs[1]]
    lst.capture_rate_points(tmp_path, VOTE, [900, 901], call=chain)
    assert pages() == [sigs[3]]
    lst.capture_rate_points(tmp_path, VOTE, [900, 901], call=chain)
    assert pages() == []                               # the scan already passed the period
    points = lst.lst_estimates(tmp_path, PROFILE, history_of(900, 901))
    assert (points[900]["rate_basis"], points[901]["rate_basis"]) == ("exact", "interpolated")


def test_ownership_dates_apply_through_the_provider_report(tmp_path, monkeypatch):
    """lst_estimates estimates every registered wallet; the stake model's provider_report applies the dates."""
    chain = Chain()
    saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic",
                                     start_date="2026-10-01", end_date="2026-10-04"))
    history = history_of(900, 901, 902)
    chain.rewards = {900: 3_000_000_000, 901: 3_000_000_000, 902: 3_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [900, 901, 902], call=chain, pause=lambda s: None)
    lst.capture_rate_points(tmp_path, VOTE, [900, 901, 902], call=chain)
    chain.token_account = dict(data=dict(parsed=dict(info=dict(mint=MINT, owner=OWNER, tokenAmount=dict(
        amount="1000000000", decimals=9)))))
    lst.capture_wallet_tokens(tmp_path, PROFILE, history, call=chain)
    estimates = lst.lst_estimates(tmp_path, PROFILE, history)
    assert all(estimates[e]["wallets"] == {OWNER: 1_200_000_000} for e in (900, 901, 902))
    monkeypatch.setitem(model.ESTIMATE_BASIS, lst.LST_PROVIDER, ("Synthetic basis",))
    registry = wallets(tmp_path, VOTE)
    reports = {}
    for entry in history["epochs"]:
        start, end = utc(entry["start"]), utc(entry["end"])
        stake = dict(pools={lst.LST_PROVIDER: estimates[entry["epoch"]]["pool_total"]},
                     wallets=[dict(w, ownership_status=_owner_status(w, start, end)) for w in registry])
        reports[entry["epoch"]] = model.provider_report(lst.LST_PROVIDER, [], stake, start, end,
                                                        traced=estimates[entry["epoch"]]["wallets"])
    assert reports[900]["direct_active"] == 1_200_000_000          # owned for the whole epoch
    assert reports[901]["direct_active"] is None                   # ownership ends inside the epoch
    assert (reports[902]["direct_active"], reports[902]["coverage"]) == (0, "outside declared period")


# Fetching: the three stake pool steps run when the operator fetches a reporting period.

FETCH_STEPS = ["Reading Marinade auction results", "Reading liquid staking pool history",
               "Reading your liquid staking token history"]


def sanctum_text():
    return (f'[[sanctum_lst_list]]\nname = "Synthetic"\nsymbol = "synSOL"\nmint = "{MINT}"\n'
            f'pool = {{ program = "SanctumSpl", pool = "{POOL}", vote_account = "{VOTE}" }}\n').encode()


def fetch_example(tmp_path, monkeypatch, marinade_read, *, pool=True, public=False):
    """Fetch a synthetic workspace for VOTE (epochs 800 and 801) through the test server with synthetic readers.

    Returns (root, finished job, progress labels in order)."""
    from functools import partial

    from tests.server import local_server
    from tests.test_dashboard import MONTH, finish_job
    from tests.test_multi_stake import two_epochs
    from validator_ledger import practical_capital_dashboard, practical_marinade, practical_revenue
    from validator_ledger import practical_stake_sources
    from validator_ledger.dashboard_profile import read_profile, write_profile

    root, chain = tmp_path / "synthetic", Chain()
    chain.pool = synthetic_pool_bytes(epoch=801)
    chain.rewards = {800: 3_000_000_000, 801: 2_000_000_000}
    monkeypatch.setattr(practical_revenue, "capture_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(practical_revenue, "source_data", two_epochs)
    monkeypatch.setattr(practical_marinade, "_read", lambda url: (404, b"404: Not Found"))   # for the setup fetch
    sanctum = []

    def read(url):
        if url != lst.SANCTUM_LIST:
            raise OSError("No live stake sources in tests")
        sanctum.append(url)
        return 200, sanctum_text()

    monkeypatch.setattr(practical_stake_sources, "_read", read)
    for name in ("capture_pool_history", "capture_rate_points", "capture_wallet_tokens"):
        monkeypatch.setattr(lst, name, partial(getattr(lst, name), call=chain))
    labels = []
    original = practical_capital_dashboard.capture_personal_sources

    def recorded(root, profile, history, progress, **kwargs):
        def step(label, *args, **more):
            labels.append(label)
            return progress(label, *args, **more)
        return original(root, profile, history, step, **kwargs)

    monkeypatch.setattr(practical_capital_dashboard, "capture_personal_sources", recorded)
    with local_server(tmp_path / "home") as web:
        web.post("/setup", "practical-create", dict(name="Synthetic LST example", directory=str(root), vote=VOTE,
                 start_month=MONTH, end_month=MONTH))
        finish_job(web, root)
        if pool:
            saved_pool(root, chain)
        save_wallet(root, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic",
                                     start_date="2025-01-01"))
        if public:
            write_profile(root, dict(read_profile(root), public_example=True))
        labels.clear()
        sanctum.clear()
        monkeypatch.setattr(practical_marinade, "_read", marinade_read)
        web.post("/settings", "p-retrieve")
        finish_job(web, root)
        assert b"Monthly PnL" in web.get("/overview")
    return root, read_profile(root)["job"], labels, sanctum


@pytest.mark.stake_pool_fetch
def test_fetch_saves_auctions_pool_history_and_token_history(tmp_path, monkeypatch):
    from test_marinade import entry, publish, results
    from validator_ledger import practical_marinade
    from validator_ledger.practical_stake_sources import folder

    auctions = publish({f"{e}.1": results(e, entry(VOTE, bond="100")) for e in (799, 800, 801)})
    root, job, labels, sanctum = fetch_example(tmp_path, monkeypatch, auctions)
    steps = [label for label in labels if label in FETCH_STEPS]
    assert steps == FETCH_STEPS
    assert sanctum == [lst.SANCTUM_LIST]
    assert [r["pool"] for r in lst.saved_list(root, VOTE)] == [POOL]
    assert practical_marinade.bond_lamports(root, VOTE, [800, 801]) == {
        800: ("historical record", 100 * 10**9), 801: ("historical record", 100 * 10**9)}
    state = lst._pool_state(root, VOTE, POOL)
    assert {e: state["epochs"][str(e)]["coverage"] for e in (800, 801)} == {
        800: "historical record", 801: "historical record"}
    assert state["points"]
    assert (folder(root, VOTE, "lst") / f"{OWNER}-{MINT}.json").is_file()
    message = job["message"]
    for note in ("Marinade auction results: no gaps.", "Liquid staking pool history: no gaps.",
                 "Liquid staking token history: no gaps."):
        assert note in message
    assert message.endswith("Liquid staking token history: no gaps.")


@pytest.mark.stake_pool_fetch
def test_without_a_saved_pool_the_steps_say_there_is_nothing_to_read(tmp_path, monkeypatch):
    from test_marinade import publish

    root, job, labels, sanctum = fetch_example(tmp_path, monkeypatch, publish({}), pool=False)
    assert [label for label in labels if label in FETCH_STEPS] == FETCH_STEPS
    assert sanctum == [lst.SANCTUM_LIST]                 # the list is refreshed so a pool can be offered
    assert "No liquid staking pool saved." in job["message"]
    assert "Liquid staking pool history" not in job["message"]
    assert "Liquid staking token history" not in job["message"]


@pytest.mark.stake_pool_fetch
def test_a_public_example_fetches_no_stake_pool_source(tmp_path, monkeypatch):
    def refuse(url):
        raise AssertionError("A public example must not read Marinade auction results")

    root, job, labels, sanctum = fetch_example(tmp_path, monkeypatch, refuse, public=True)
    assert not set(labels) & set(FETCH_STEPS) and sanctum == []


@pytest.mark.stake_pool_fetch
@pytest.mark.parametrize("pool_count", [1, 2])
def test_failing_liquid_staking_sources_are_gaps_and_keep_saved_files(tmp_path, monkeypatch, pool_count):
    from http.client import IncompleteRead

    from validator_ledger import practical_capital_dashboard, practical_marinade

    chain = Chain()
    row = saved_pool(tmp_path, chain)
    save_wallet(tmp_path, VOTE, dict(address=OWNER, label="Synthetic wallet", ownership_declaration="Synthetic",
                                     start_date="2026-10-01"))
    chain.rewards = {900: 3_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [900], call=chain, pause=lambda s: None)
    lst.refresh_list(tmp_path, VOTE, read=lambda url: (200, sanctum_text()))
    listed = lst.saved_list(tmp_path, VOTE)

    def outage(*args, **kwargs):
        raise OSError("synthetic outage")

    def cut_short(url):
        raise IncompleteRead(b"[[sanctum")

    monkeypatch.setattr(practical_marinade, "_read", outage)
    monkeypatch.setattr(lst.sources, "_read", cut_short)
    for name in ("capture_pool_history", "capture_rate_points", "capture_wallet_tokens"):
        monkeypatch.setattr(lst, name, outage)
    if pool_count == 2:
        monkeypatch.setattr(lst, "pools", lambda *args: [row, dict(row, pool=OLD_WALLET)])
    labels = []
    message = practical_capital_dashboard.capture_stake_pools(
        tmp_path, PROFILE, history_of(900, 901), [900, 901], lambda label, *args, **kwargs: labels.append(label))
    assert labels == FETCH_STEPS
    expected = {1: ("Liquid staking pool history: 2 epochs missing. Liquid staking token rates: 1 pool without a rate. "
                    "Liquid staking token history: 1 wallet incomplete."),
                # Several pools: the counts are per pool, and the words say so.
                2: ("Liquid staking pool history: 4 pool epochs missing. Liquid staking token rates: 2 pools without a rate. "
                    "Liquid staking token history: 2 wallet token accounts incomplete.")}
    assert message == ("Marinade auction results: 3 epochs missing. "
                       "Liquid staking token list not refreshed; the saved list is kept. " + expected[pool_count])
    assert lst._pool_state(tmp_path, VOTE, POOL)["epochs"]["900"]["coverage"] == "historical record"
    assert lst.saved_list(tmp_path, VOTE) == listed == [dict(name="Synthetic", symbol="synSOL", mint=MINT, pool=POOL,
                                                             program=SANCTUM)]


@pytest.mark.stake_pool_fetch
@pytest.mark.parametrize("damaged", ["pool", "pool list"])
def test_a_damaged_saved_pool_file_is_named_and_the_fetch_goes_on(tmp_path, monkeypatch, damaged):
    from functools import partial

    from validator_ledger import practical_capital_dashboard
    from validator_ledger.practical_stake_sources import folder

    chain = Chain()
    saved_pool(tmp_path, chain)
    chain.rewards = {900: 3_000_000_000}
    lst.capture_pool_history(tmp_path, VOTE, [900], call=chain, pause=lambda s: None)
    name = f"pool-{POOL}.json" if damaged == "pool" else "lst-pools.json"
    path = folder(tmp_path, VOTE, "lst") / name
    path.write_bytes(b'{"evidence": "not a digest"')
    monkeypatch.setattr(lst, "refresh_list", lambda *args, **kwargs: [])
    for step in ("capture_pool_history", "capture_rate_points"):
        monkeypatch.setattr(lst, step, partial(getattr(lst, step), call=chain))
    message = practical_capital_dashboard.capture_stake_pools(
        tmp_path, PROFILE, history_of(900, 901), [900, 901], lambda *args, **kwargs: None)
    assert f"The saved file lst/{name} couldn’t be read, so liquid staking pools were skipped." in message
    assert path.read_bytes() == b'{"evidence": "not a digest"'          # kept as it was, for a backup to replace


def test_a_list_that_cannot_be_read_is_a_retrieval_error_and_keeps_the_saved_list(tmp_path):
    lst.refresh_list(tmp_path, VOTE, read=lambda url: (200, sanctum_text()))
    with pytest.raises(OSError, match="liquid staking token list"):
        lst.refresh_list(tmp_path, VOTE, read=lambda url: (200, b"\xff\xfe not text"))
    assert [r["pool"] for r in lst.saved_list(tmp_path, VOTE)] == [POOL]



def test_a_corrupt_or_cut_short_compressed_list_is_a_retrieval_error(tmp_path):
    from test_marinade import corrupt_gzip

    lst.refresh_list(tmp_path, VOTE, read=lambda url: (200, sanctum_text()))
    # A gzip header over a broken deflate block, and a gzip body cut short: neither may escape as a crash.
    for body in (corrupt_gzip(sanctum_text()), gzip.compress(sanctum_text())[:-12]):
        with pytest.raises(OSError, match="liquid staking token list"):
            lst.refresh_list(tmp_path, VOTE, read=lambda url, body=body: (200, body))
    assert [r["pool"] for r in lst.saved_list(tmp_path, VOTE)] == [POOL]

@pytest.mark.stake_pool_fetch
def test_a_malformed_list_is_a_gap_but_a_programming_error_fails_the_fetch(tmp_path, monkeypatch):
    from validator_ledger import practical_capital_dashboard, practical_marinade

    chain = Chain()
    saved_pool(tmp_path, chain)
    monkeypatch.setattr(practical_marinade, "_read", lambda url: (404, b"404: Not Found"))
    monkeypatch.setattr(lst.sources, "_read", lambda url: (200, b"\xff\xfe not text"))
    for name in ("capture_pool_history", "capture_rate_points", "capture_wallet_tokens"):
        monkeypatch.setattr(lst, name, partial(getattr(lst, name), call=chain))
    quiet = lambda *args, **kwargs: None
    message = practical_capital_dashboard.capture_stake_pools(tmp_path, PROFILE, history_of(900), [900], quiet)
    assert "Liquid staking token list not refreshed; the saved list is kept." in message

    def planted(*args):
        raise KeyError("planted bug")

    monkeypatch.setattr(lst, "_pool_state", planted)
    with pytest.raises(KeyError, match="planted bug"):
        practical_capital_dashboard.capture_stake_pools(tmp_path, PROFILE, history_of(900), [900], quiet)
