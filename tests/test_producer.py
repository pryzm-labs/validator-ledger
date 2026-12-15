"""Public controls use independently published counts and finalized block amounts."""
import hashlib

import pytest

from validator_ledger import producer


class ReadOnlyStore:
    def __init__(self, path):
        self.path = path
        self.metadata = {}

    def file(self, bundle, filename, digest):
        raw = (self.path / bundle / filename).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        return raw

    def meta(self, key, record):
        self.metadata[key] = record


def test_frozen_census(archive):
    store = ReadOnlyStore(archive)
    credits, cover, estimates = producer.load(store)
    coverage = {(c["vote"], c["epoch"]): c for c in cover}
    control = [row for row in credits if row["vote"] == producer.KURASH]
    assert [(r["slot"], r["lamports"]) for r in control] == [
        (319866472, 71841046), (319866473, 79040924),
        (319866474, 50945703), (319866475, 40110281),
    ]
    assert sum(r["charged_lamports"] for r in control) == 483875906
    assert {r["fee_rule"] for r in control} == {"pre-SIMD-0096"}
    kurash = coverage[producer.KURASH, 740]
    assert (kurash["status"], kurash["checked"], kurash["produced"], kurash["observed_lamports"]) == (
        "complete", 4, 4, 241937954)
    assert any("marinade-auction-" in ref for ref in kurash["evidence"])
    chorus = producer.onchain.VOTE
    for epoch, expected in {
        740: (904, 900, 97, 3483549224),
        741: (1000, 1000, 1, 149267136),
        742: (924, 922, 1, 31526077),
        1102: (1716, 1716, 3, 13905676),
    }.items():
        c = coverage[chorus, epoch]
        assert c["status"] == "partial"
        assert (c["assigned"], c["produced"], c["checked"], c["observed_lamports"]) == expected
    historical = coverage[chorus, 740]
    assert (historical["skipped"], historical["unverified"]) == (4, 803)
    assert historical["unavailable_candidate_slots"] == list(range(319719344, 319719348))
    assert historical["unavailable_candidates"] == 4
    modern = coverage[chorus, 1102]
    assert (modern["indexed"], modern["trillium_minus_index_lamports"]) == (1716, 3252663)
    assert len({c["slot"] for c in credits}) == len(credits)
    for row in credits + cover + estimates:
        assert row["evidence"] and all(ref in store.metadata for ref in row["evidence"])
    amounts = {(o["epoch"], o["source"]): o["lamports"] for o in estimates
               if o["vote"] == chorus and o["stream"] == "leader"}
    assert amounts[740, "Trillium"] == 57808860000
    assert (amounts[1102, "ValidBlocks"], amounts[1102, "Trillium"]) == (9428647337, 9431900000)
    fee_rule_sample = next(c for c in credits if c["epoch"] == 741)
    assert len([r for r in fee_rule_sample["evidence"] if "precompile-" in r]) == 2
    assert {c["fee_rule"] for c in credits if c["epoch"] in (741, 742)} == {"SIMD-0096"}


def test_recipient_change_duplicate_and_conflicting_credit():
    def block(recipient, amount):
        return {"blockhash": "example", "blockTime": 1,
                "rewards": [{"rewardType": "Fee", "pubkey": recipient, "lamports": amount}]}

    credits = {}
    first_slot = 741 * producer.SLOTS
    previous = producer._credit(credits, 740, "vote", "old", first_slot - 1, block("old", 2), ["old header"])
    assert previous["account"] == "old"
    assert producer._credit(credits, 741, "vote", "new", first_slot, block("old", 9), ["other"]) is None
    changed = producer._credit(credits, 741, "vote", "new", first_slot, block("new", 3), ["new header"])
    producer._credit(credits, 741, "vote", "new", first_slot, block("new", 3), ["other read"])
    assert changed["evidence"] == ["new header", "other read"]
    assert sum(c["lamports"] for c in credits.values()) == 5
    with pytest.raises(ValueError, match="Conflicting"):
        producer._credit(credits, 741, "vote", "new", first_slot, block("new", 4), ["mismatch"])
    with pytest.raises(ValueError, match="outside collector epoch"):
        producer._credit(credits, 740, "vote", "old", first_slot, block("old", 2), ["misdated"])


def test_finalized_parent_skip_vs_unavailable_rpc_and_recovered_retry():
    # All three requests initially failed. A retry returned block 103 with parent 101.
    # That proves 102 was absent from the finalized chain and says nothing about 104.
    assert producer._candidate_gaps({103: 101}, {102, 103, 104}) == ([102], [104])


def test_block_batch_ties_reordered_replies_to_finalized_requests():
    slot = 740 * producer.SLOTS
    requests = [{"id": i, "method": "getBlock", "params": [slot + i, {
        "commitment": "finalized", "rewards": True}]} for i in (0, 1)]
    replies = [{"id": 1, "error": {"code": 429}}, {"id": 0, "result": {"blockhash": "example"}}]

    class Capture:
        records = {"batch": {"url": producer.onchain.RPC, "http": 200, "request": requests}}

        def read(self, filename):
            return replies, "source"

    assert list(producer._headers(Capture(), ["batch"], 740)) == [
        (slot + 1, None, "source"), (slot, {"blockhash": "example"}, "source")]
    replies[0]["id"] = 0
    with pytest.raises(ValueError, match="Incomplete block batch"):
        list(producer._headers(Capture(), ["batch"], 740))
