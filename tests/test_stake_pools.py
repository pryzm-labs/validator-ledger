"""Stake-pool account decoding and program-derived addresses, from synthetic bytes."""
import struct

import pytest

from validator_ledger.claims import decode58
from validator_ledger.stake_pools import (
    POOL_PROGRAMS, RENT_RESERVE_FALLBACK, decode_pool, decode_validator_list, encode58, find_program_address, on_curve,
    pool_stake_history, stake_account_facts, validator_stake_address, withdraw_authority)

from public_accounts import OLD_WALLET, VOTE, WALLET


def synthetic_pool_bytes(total=1_200_000_000_000, supply=1_000_000_000_000, epoch=900, bump=254,
                         fee=(7, 100), account_type=1):
    data = bytearray(400)
    data[0] = account_type
    data[97] = bump
    data[98:130] = decode58(WALLET)       # validator list
    data[130:162] = decode58(VOTE)        # reserve stake
    data[162:194] = decode58(WALLET)      # pool mint
    struct.pack_into("<QQQ", data, 258, total, supply, epoch)
    struct.pack_into("<QQ", data, 330, fee[1], fee[0])
    return bytes(data)


def synthetic_list_bytes(entries=None, maximum=10, account_type=2, length=None):
    """entries: dicts with optional vote, active, transient, epoch, transient_seed, seed, status."""
    entries = [{}] if entries is None else entries
    count = len(entries) if length is None else length
    data = bytearray(struct.pack("<BII", account_type, maximum, count))
    for entry in entries:
        item = bytearray(73)
        struct.pack_into("<QQQQ", item, 0, entry.get("active", 5_000_000_000), entry.get("transient", 0),
                         entry.get("epoch", 900), entry.get("transient_seed", 0))
        struct.pack_into("<I", item, 36, entry.get("seed", 0))
        item[40] = entry.get("status", 0)
        item[41:73] = decode58(entry.get("vote", VOTE))
        data += item
    return bytes(data)


def test_bonds_authority_matches_the_public_address():
    config = decode58("vbMaRfmTCg92HWGzmd53APkMNpPnGVGZTUHwUJQkXAU")
    address, _ = find_program_address([b"bonds_authority", config], "vBoNdEvzMrSai7is21XgVYik65mqtaKXuSdMBJ1xkW4")
    assert address == "7cgg6KhPd1G8oaoB48RyPDWu7uZs51jUpDYB3eq4VebH"


def test_found_addresses_are_off_curve_and_base58_round_trips():
    address, bump = find_program_address([b"x"], POOL_PROGRAMS[0])
    assert not on_curve(decode58(address)) and 0 <= bump <= 255
    assert encode58(decode58(address)) == address and encode58(b"\0\0\1") == "112"
    assert encode58(b"") == ""


def test_known_on_curve_points():
    assert on_curve(bytes([1]) + bytes(31))           # the identity point (y = 1)
    assert not on_curve(bytes([2]) + bytes(31))       # y = 2 has no square root
    assert not on_curve(b"\xff" * 31 + b"\x7f")       # y >= p is refused


def test_pool_and_validator_list_decode_from_synthetic_bytes():
    pool = decode_pool(synthetic_pool_bytes())
    assert (pool["total_lamports"], pool["pool_token_supply"], pool["last_update_epoch"]) == (
        1_200_000_000_000, 1_000_000_000_000, 900)
    assert (pool["withdraw_bump"], pool["epoch_fee"]) == (254, (7, 100))
    assert (pool["validator_list"], pool["reserve_stake"], pool["pool_mint"]) == (WALLET, VOTE, WALLET)
    entry, = decode_validator_list(synthetic_list_bytes())
    assert (entry["vote"], entry["active_lamports"], entry["validator_seed"]) == (VOTE, 5_000_000_000, 0)
    assert (entry["transient_lamports"], entry["last_update_epoch"], entry["transient_seed"], entry["status"]) == (
        0, 900, 0, 0)


def test_validator_list_reads_every_entry_and_field():
    rows = decode_validator_list(synthetic_list_bytes([
        {"active": 3, "transient": 4, "epoch": 5, "transient_seed": 6, "seed": 7, "status": 1, "vote": WALLET},
        {"vote": VOTE}]))
    assert [r["vote"] for r in rows] == [WALLET, VOTE]
    assert (rows[0]["active_lamports"], rows[0]["transient_lamports"], rows[0]["last_update_epoch"],
            rows[0]["transient_seed"], rows[0]["validator_seed"], rows[0]["status"]) == (3, 4, 5, 6, 7, 1)


def test_short_or_wrong_type_data_is_refused():
    with pytest.raises(ValueError):
        decode_pool(b"\1" * 100)
    with pytest.raises(ValueError):
        decode_pool(synthetic_pool_bytes(account_type=2))
    with pytest.raises(ValueError):
        decode_validator_list(b"\x09" + b"\0" * 8)
    with pytest.raises(ValueError):
        decode_validator_list(synthetic_list_bytes(maximum=0))                  # len > max
    with pytest.raises(ValueError):
        decode_validator_list(synthetic_list_bytes(length=2)[:-1])              # truncated entries
    with pytest.raises(ValueError):
        decode_validator_list(b"\2\0")


def test_derived_stake_addresses_follow_the_seed_rule():
    program = POOL_PROGRAMS[0]
    plain = validator_stake_address(WALLET, VOTE, 0, program)
    expected, _ = find_program_address([decode58(VOTE), decode58(WALLET)], program)
    assert plain == expected
    seeded, _ = find_program_address([decode58(VOTE), decode58(WALLET), struct.pack("<I", 3)], program)
    assert validator_stake_address(WALLET, VOTE, 3, program) == seeded != plain
    authority, _ = find_program_address([decode58(WALLET), b"withdraw"], program)
    assert withdraw_authority(WALLET, program) == authority


RENT = 2_282_880


def fake_rpc(replies):
    """Mimic practical_directed_history._rpc: record the request, append an archive record with http."""
    calls = []

    def call(raw, archive, method, params):
        calls.append((method, params))
        reply = replies.pop(0) if replies else [{"postBalance": 5_002_282_880}] * len(params[0])
        record = {"http": 429 if reply == 429 else 200}
        archive.append(record)
        if reply == 429:
            raise OSError("Solana archive HTTP failure")
        return reply, "sha"
    return call, calls


def run_history(addresses, epochs, replies):
    call, calls = fake_rpc(replies)
    pauses, archive = [], []
    result = pool_stake_history({}, archive, addresses, epochs, call=call, pause=pauses.append)
    return result, calls, pauses


def test_one_batched_call_per_epoch_with_post_balance_less_rent():
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT},
                 OLD_WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}
    result, calls, pauses = run_history(addresses, [900, 901], [])
    assert len(calls) == 2
    for method, params in calls:
        assert method == "getInflationReward" and params[0] == [WALLET, OLD_WALLET]
    assert [c[1][1] for c in calls] == [{"epoch": 900, "commitment": "finalized"},
                                        {"epoch": 901, "commitment": "finalized"}]
    assert result[900][WALLET] == {"coverage": "historical record", "lamports": 5_000_000_000}
    assert result[901][OLD_WALLET]["lamports"] == 5_000_000_000
    assert sum(pauses) >= 0.3


def test_post_balance_below_rent_floors_at_zero():
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}
    result, _, _ = run_history(addresses, [900], [[{"postBalance": 1_000}]])
    assert result[900][WALLET] == {"coverage": "historical record", "lamports": 0}


def test_null_up_to_the_activation_epoch_is_zero_and_after_it_is_missing():
    addresses = {WALLET: {"activation_epoch": 901, "rent_reserve": RENT}}
    result, _, _ = run_history(addresses, [900, 901, 902], [[None], [None], [None]])
    assert result[900][WALLET] == {"coverage": "confirmed absent", "lamports": 0}
    # Stake delegated in epoch 901 is still activating there, with no active stake and so no reward.
    assert result[901][WALLET] == {"coverage": "confirmed absent", "lamports": 0}
    assert result[902][WALLET] == {"coverage": "missing history", "lamports": None}


def test_rate_limit_retries_then_marks_the_epoch_failed():
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}
    result, calls, pauses = run_history(addresses, [900, 901], [429] * 5)
    assert result[900][WALLET] == {"coverage": "retrieval failed", "lamports": None}
    assert result[901][WALLET]["coverage"] == "historical record"
    assert len(calls) == 6
    assert [p for p in pauses if p >= 2] == [2, 4, 8, 16]


def test_rate_limit_recovers_when_a_retry_succeeds():
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}
    result, calls, pauses = run_history(addresses, [900], [429, [{"postBalance": 3_002_282_880}]])
    assert result[900][WALLET]["lamports"] == 3_000_000_000
    assert len(calls) == 2 and 2 in pauses


def test_other_failure_is_not_retried():
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}

    def call(raw, archive, method, params):
        archive.append({"http": 500})
        raise OSError("Solana archive HTTP failure")
    result = pool_stake_history({}, [], addresses, [900], call=call, pause=lambda s: None)
    assert result[900][WALLET]["coverage"] == "retrieval failed"


def test_stake_account_facts_reads_the_parsed_account():
    seen = []

    def call(raw, archive, method, params):
        seen.append((method, params))
        info = {"meta": {"rentExemptReserve": "2282880", "authorized": {"withdrawer": OLD_WALLET}},
                "stake": {"delegation": {"activationEpoch": "812", "voter": VOTE}}}
        return {"value": {"data": {"parsed": {"info": info}}}}, "sha"
    facts = stake_account_facts({}, [], WALLET, call=call)
    assert facts == {"activation_epoch": 812, "rent_reserve": 2_282_880, "voter": VOTE, "withdrawer": OLD_WALLET}
    assert seen == [("getAccountInfo", [WALLET, {"encoding": "jsonParsed", "commitment": "finalized"}])]


def test_stake_account_facts_falls_back_on_missing_rent_reserve():
    def call(raw, archive, method, params):
        info = {"meta": {"authorized": {"withdrawer": OLD_WALLET}},
                "stake": {"delegation": {"activationEpoch": "812", "voter": VOTE}}}
        return {"value": {"data": {"parsed": {"info": info}}}}, "sha"
    assert stake_account_facts({}, [], WALLET, call=call)["rent_reserve"] == RENT_RESERVE_FALLBACK == RENT


def test_reward_row_without_post_balance_is_a_failed_epoch_not_a_crash():
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}
    result, _, _ = run_history(addresses, [900, 901], [[{}]])
    assert result[900][WALLET] == {"coverage": "retrieval failed", "lamports": None}
    assert result[901][WALLET]["coverage"] == "historical record"


@pytest.mark.parametrize("error", [KeyError("jsonrpc"), TypeError("not an object")])
def test_malformed_reply_fails_that_epoch_and_the_next_still_runs(error):
    addresses = {WALLET: {"activation_epoch": 100, "rent_reserve": RENT}}
    state = {"n": 0}

    def call(raw, archive, method, params):
        state["n"] += 1
        archive.append({"http": 200})
        if state["n"] == 1:
            raise error
        return [{"postBalance": 5_002_282_880}], "sha"
    result = pool_stake_history({}, [], addresses, [900, 901], call=call, pause=lambda s: None)
    assert result[900][WALLET] == {"coverage": "retrieval failed", "lamports": None}
    assert result[901][WALLET]["lamports"] == 5_000_000_000
