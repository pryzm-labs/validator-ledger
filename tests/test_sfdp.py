import json

import pytest

from validator_ledger.practical_sfdp import calculate_sfdp, read_sfdp, save_sfdp


SOL = 10**9
VOTE = "1" * 32


def observation(epoch=900, **overrides):
    row = dict(epoch=epoch, policy="matching", eligibility="eligible", evidence="Synthetic allocation record",
               eligible_external_lamports=113_862_880_000_000)
    return dict(row, **overrides)


@pytest.mark.parametrize(("epoch", "pct", "cap"), [
    (577, None, None), (578, 100, 100_000), (864, 100, 100_000), (865, 90, 90_000),
    (871, 90, 90_000), (872, 80, 80_000), (878, 80, 80_000), (879, 70, 70_000),
    (885, 70, 70_000), (886, 60, 60_000), (892, 60, 60_000), (893, 50, 50_000),
])
def test_published_epoch_boundaries(epoch, pct, cap):
    result = calculate_sfdp(epoch, observation(epoch), 0)
    assert result["matching_ratio_percent"] == pct
    assert result["matching_cap_lamports"] == (cap * SOL if cap is not None else None)


def test_marginal_targets_are_not_active():
    result = calculate_sfdp(900, observation(), 50_000 * SOL)
    assert result["original_target_lamports"] == 50_000 * SOL
    assert result["adjusted_target_lamports"] == 31_931_440_000_000
    assert result["dependent_target_lamports"] == 18_068_560_000_000
    assert result["dependent_active_lamports"] is None
    assert calculate_sfdp(900, observation(), 2_000 * SOL)["dependent_target_lamports"] == 0
    uncapped = calculate_sfdp(900, observation(eligible_external_lamports=21), 8)
    assert (uncapped["original_target_lamports"], uncapped["adjusted_target_lamports"]) == (10, 6)


def test_total_cap_requires_epoch_policy_and_distinct_residual():
    row = observation(1079, policy="total", residual_target_lamports=5_000 * SOL)
    assert calculate_sfdp(1079, row, 50_000 * SOL)["dependent_target_lamports"] is None
    row["policy_evidence"] = "Synthetic post-transition award specifies the total cap"
    result = calculate_sfdp(1079, row, 50_000 * SOL)
    assert result["original_target_lamports"] == 45_000 * SOL
    assert result["dependent_target_lamports"] == 13_068_560_000_000
    row.pop("residual_target_lamports")
    assert calculate_sfdp(1079, row, 0)["dependent_target_lamports"] is None
    with pytest.raises(ValueError):
        calculate_sfdp(900, observation(policy="total"), 0)


def test_lagged_proportional_activation_changes_with_selection():
    prior = calculate_sfdp(900, observation(), 50_000 * SOL)
    active = observation(902, foundation_active_lamports=40_000 * SOL, residual_active_lamports=15_000 * SOL,
                         active_target_epoch=900, eligibility="ineligible")
    result = calculate_sfdp(902, active, None, active_target=prior)
    assert result["dependent_target_lamports"] == 0
    assert result["activation_marginal_lamports"] == 18_068_560_000_000
    assert result["dependent_active_lamports"] == 9_034_280_000_000
    assert "modeled" in result["active_basis"]
    smaller = calculate_sfdp(900, observation(), 100 * SOL)
    assert calculate_sfdp(902, active, None, active_target=smaller)["dependent_active_lamports"] == 0
    assert calculate_sfdp(902, active, 0)["dependent_active_lamports"] is None
    del active["residual_active_lamports"]
    assert calculate_sfdp(902, active, 0, active_target=prior)["dependent_active_lamports"] is None


def test_missing_history_overallocation_and_observed_zero():
    assert calculate_sfdp(900, {}, None)["dependent_target_lamports"] is None
    for row in (observation(eligibility="unknown"), observation(policy="unknown"),
                observation(eligible_external_lamports=None), observation(eligible_external_lamports=3)):
        result = calculate_sfdp(900, row, 4)
        assert result["dependent_target_lamports"] is None
        assert result["issues"]
    assert calculate_sfdp(900, observation(foundation_active_lamports=0), None)["dependent_active_lamports"] == 0
    with pytest.raises(ValueError):
        calculate_sfdp(900, observation(active_target_epoch=900), 0)


@pytest.mark.parametrize(("external", "foundation", "residual"), [
    (11, None, None), (None, 11, 11), (7, 4, 4), (7, None, 4),
])
def test_impossible_active_composition_blocks_both_outputs(tmp_path, external, foundation, residual):
    save_sfdp(tmp_path, VOTE, observation(eligible_external_lamports=external,
              foundation_active_lamports=foundation, residual_active_lamports=residual))
    row = read_sfdp(tmp_path, VOTE, 900, validator_active_lamports=10)
    result = calculate_sfdp(900, row, 0)
    assert result["dependent_active_lamports"] is None
    assert result["dependent_target_lamports"] is None
    assert result["issues"] and "exceed" in result["issues"][0]


def test_private_epoch_replacement_validates_before_writing(tmp_path):
    assert read_sfdp(tmp_path, VOTE, 900) == {}
    clean = save_sfdp(tmp_path, VOTE, observation())
    with pytest.raises(ValueError):
        save_sfdp(tmp_path, VOTE, observation(residual_active_lamports=3, foundation_active_lamports=2))
    with pytest.raises(ValueError):
        save_sfdp(tmp_path, VOTE, observation(eligible_external_lamports=1.5))
    assert read_sfdp(tmp_path, VOTE, 900) == clean
    save_sfdp(tmp_path, VOTE, observation(eligibility="unknown", eligible_external_lamports=None))
    assert "eligible_external_lamports" not in read_sfdp(tmp_path, VOTE, 900)
    old_revision = tmp_path / "practical-stake" / VOTE / "sfdp-revisions" / clean["revision"]
    assert json.loads(old_revision.read_bytes())["inputs"]["eligible_external_lamports"] == 113_862_880_000_000


def test_indexed_external_requires_reconciled_explicit_sfdp_and_same_vote_epoch(tmp_path, monkeypatch):
    source = {"sha256": "a" * 64}
    groups = [dict(vote_account=VOTE, epoch=900, stake_type="sfdp", stake_amount=10),
              dict(vote_account=VOTE, epoch=900, stake_type="other", stake_amount=90)]
    monkeypatch.setattr("validator_ledger.practical_sfdp.read_capture",
                        lambda *args: ({"sources": {"jpool": source}}, lambda key: json.dumps(groups).encode()))
    save_sfdp(tmp_path, VOTE, observation(eligible_external_lamports=None, use_jpool_composition=True))

    def report(total):
        return calculate_sfdp(900, read_sfdp(tmp_path, VOTE, 900, validator_active_lamports=total), 20)

    result = report(100)
    assert (result["eligible_external_lamports"], result["foundation_active_lamports"]) == (90, 10)
    assert result["composition_evidence"] == source
    assert result["dependent_target_lamports"] == 10
    assert result["dependent_active_lamports"] is None
    assert report(99)["dependent_target_lamports"] is None
    groups[0]["epoch"] = 901
    assert report(100)["dependent_target_lamports"] is None
    groups.pop(0)
    assert report(90)["dependent_target_lamports"] is None


def test_estimate_fills_missing_epochs_from_the_saved_jpool_breakdown(tmp_path, monkeypatch):
    # Real JPool responses label Foundation stake "foundation".
    breakdowns = {
        1000: [("foundation", 40_000), ("vault", 100_000)],
        1002: [("foundation", 40_000), ("vault", 100_000)],
        1004: [("vault", 100_000)],
        1006: [("foundation", 150_000), ("vault", 100_000)],
    }

    def capture(root, vote, epoch):
        if epoch not in breakdowns:
            raise ValueError("No saved breakdown")
        rows = [dict(vote_account=VOTE, epoch=epoch, stake_type=t, stake_amount=sol * SOL) for t, sol in breakdowns[epoch]]
        return {"sources": {"jpool": {"sha256": "b" * 64}}}, lambda key: json.dumps(rows).encode()
    monkeypatch.setattr("validator_ledger.practical_sfdp.read_capture", capture)
    # As in real JPool data, untagged native stake (60,000 SOL here) is not listed.
    total = 200_000 * SOL

    def estimate(epoch):
        return read_sfdp(tmp_path, VOTE, epoch, validator_active_lamports=total, estimate=True)
    assert read_sfdp(tmp_path, VOTE, 1000, validator_active_lamports=total) == {}
    assert "Fetch new data" in calculate_sfdp(1001, estimate(1001), 0)["issues"][0]
    assert "exceeds" in calculate_sfdp(1006, estimate(1006), 0)["issues"][0]
    assert calculate_sfdp(1006, estimate(1006), 0)["dependent_active_lamports"] is None
    early, late = estimate(1000), estimate(1002)
    assert (early["foundation_active_lamports"], early["eligible_external_lamports"]) == (40_000 * SOL, 160_000 * SOL)
    assert late["active_target_epoch"] == 1000 and late["estimated"]

    # 1000: 50% of 160,000 = 80,000, capped at 50,000. Removing 80,000 leaves 80,000 → 40,000. Marginal 10,000.
    removed = 80_000 * SOL
    target = calculate_sfdp(1000, early, removed)
    assert (target["original_target_lamports"], target["dependent_target_lamports"]) == (50_000 * SOL, 10_000 * SOL)
    # 1002: 40,000 Foundation stake, none treated as residual, so min(40,000, 50,000) × 10,000 / 50,000 = 8,000.
    active = calculate_sfdp(1002, late, removed, active_target=target)
    assert active["dependent_active_lamports"] == 8_000 * SOL and active["estimated"]
    # Without Foundation stake there is no matching to attribute.
    assert calculate_sfdp(1004, estimate(1004), removed)["dependent_active_lamports"] == 0
    # A saved input takes precedence over the estimate.
    save_sfdp(tmp_path, VOTE, observation(1002, eligible_external_lamports=1))
    assert "estimated" not in estimate(1002)
