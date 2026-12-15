"""Public and synthetic controls for optional pool observations."""
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from validator_ledger import practical_capital_dashboard as dashboard
from validator_ledger import practical_jpool as jpool
from validator_ledger import practical_kamino_positions, practical_native_stake, practical_stake_sources
from validator_ledger import practical_pool_sources as pools
from validator_ledger.practical_stake_sources import folder

VOTE = "Chorus6Kis8tFHA7AowrPMcRJk3LbApHTYpgSNXzY5KE"
WALLET = "11111111111111111111111111111111"
OTHER = "So11111111111111111111111111111111111111112"


def test_binding_reserves_all_manual_positions_and_does_not_double_count_portfolio(tmp_path, monkeypatch):
    def get(url):
        if "jsol-balances" in url:
            data = {"total": {WALLET: 17_000_000_000}}
        elif url.endswith("/pool-info"):
            data = dict(poolMint="7Q2afV64in6N6SeZsAAB81TJzwDoD6zpqmHkzi9Dcavn",
                        connectionLost=False, totalLamports=18, poolTokenSupply=12)
        elif "/find?" in url:
            data = [dict(id=i, wallet=WALLET, voteId=v, strategyId=s, availableAmount=a)
                    for i, v, s, a in [(1, VOTE, None, "2000000000"), (2, OTHER, None, "3000000000"),
                                       (3, None, 1, "1000000000")]]
        elif "wallet-binding" in url:
            data = dict(wallet=WALLET, voteId=VOTE)
        else:
            data = dict(validator=dict(vote_account=VOTE), epoch=1130, stake=dict(active=200_000_000_000))
        return 200, json.dumps(data).encode()

    monkeypatch.setattr(pools, "_read", get)
    result = pools.capture_current(tmp_path, VOTE, "JPool", WALLET)
    assert result["coverage"] == "current only" and WALLET not in str(result)
    item, = pools.current_observations(tmp_path, VOTE, confidential=True)
    assert item["facts"]["direct_jsol_base_units"] == 13_000_000_000
    assert item["facts"]["direct_exposure_lamports"] == 19_500_000_000
    assert item["facts"]["pool_active_lamports"] == 200_000_000_000
    assert item["wallet"] == WALLET and len(item["sources"]) == 5
    assert pools.jpool_epoch_observation(tmp_path, VOTE, 1130) == {}


def test_current_target_failure_and_empty_are_separate_and_frozen(tmp_path, monkeypatch):
    for status, body, expected in [(200, b'{"status":"success","stakes":[]}', "current only"),
                                   (403, b'{"error":"forbidden"}', "unavailable"),
                                   (200, b'{"success":false}', "unavailable")]:
        monkeypatch.setattr(pools, "_read", lambda url: (status, body))
        assert pools.capture_current(tmp_path, VOTE, "SolBlaze", WALLET)["coverage"] == expected
        item = pools.current_observations(tmp_path, VOTE, confidential=True)[0]
        record = item["sources"]["CLS targets"]
        assert record["http"] == status and record["sha256"] == sha256(body).hexdigest()
        assert (folder(tmp_path, VOTE, "raw") / record["sha256"]).read_bytes() == body
        assert item["facts"].get("direct_target_lamports") == (0 if expected == "current only" else None)
    assert pools._cls({"success": True, "stakes": {VOTE: "3.000000001"}}, VOTE, WALLET) == {
        "direct_target_lamports": 3_000_000_001}


def test_latest_wallet_amounts_preserve_the_last_usable_number(tmp_path, monkeypatch):
    observed = datetime(2026, 12, 4, tzinfo=timezone.utc)

    class CaptureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return observed.astimezone(tz)

    monkeypatch.setattr(pools, "datetime", CaptureClock)
    monkeypatch.setattr(pools, "_read", lambda _: (200, json.dumps({"success": True, "stakes": {VOTE: "12.5"}}).encode()))
    pools.capture_current(tmp_path, VOTE, "SolBlaze", WALLET)
    observed += timedelta(days=1)
    monkeypatch.setattr(pools, "_read", lambda _: (503, b'{}'))
    pools.capture_current(tmp_path, VOTE, "SolBlaze", WALLET)
    pools.capture_current(tmp_path, VOTE, "Definity", WALLET)

    item, = pools.latest_directed_wallet_amounts(tmp_path, VOTE, {WALLET})
    assert (item["wallet"], item["provider"], item["lamports"]) == (WALLET, "SolBlaze", 12_500_000_000)
    assert item["observed_at"].startswith("2026-12-04")
    assert pools.latest_directed_wallet_amounts(tmp_path, VOTE, {OTHER}) == []


def test_reporting_fetch_archives_new_directed_pool_snapshots_but_reuses_fresh_checks(tmp_path, monkeypatch):
    observed = datetime.now(timezone.utc) - timedelta(days=2)

    class CaptureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return observed.astimezone(tz)

    monkeypatch.setattr(pools, "datetime", CaptureClock)
    monkeypatch.setattr(dashboard, "datetime", CaptureClock)
    checked = []

    def get(url):
        checked.append(url)
        if "cls_user_target" in url:
            return 200, json.dumps({"success": True, "stakes": {VOTE: "3.25"}}).encode()
        return 503, b'{}'

    monkeypatch.setattr(pools, "_read", get)
    for provider in ("SolBlaze", "JPool", "Definity"):
        pools.capture_current(tmp_path, VOTE, provider, WALLET)
    expected_pool_checks = checked.copy()
    checked.clear()
    monkeypatch.setattr(practical_kamino_positions, "discovery_index", lambda *_: ([], {WALLET: "saved"}))
    monkeypatch.setattr(practical_native_stake, "capture_native", lambda *_: {"coverage": "current only"})
    observed += timedelta(days=2)

    profile, history = {"vote": VOTE, "start_month": "2025-01", "end_month": "2025-01"}, {"epochs": []}
    monkeypatch.setattr(dashboard, "wallets", lambda *_: [{"address": WALLET}])
    monkeypatch.setattr(dashboard, "capture_directed_history", lambda *_, **__: "")
    for expected in (expected_pool_checks, []):
        dashboard.capture_personal_sources(tmp_path, profile, history, lambda *_: None, reingest=False)
        assert sorted(checked) == sorted(expected)
        checked.clear()
    archived = pools.current_observations(tmp_path, VOTE, confidential=True)
    for provider in ("SolBlaze", "JPool", "Definity"):
        rows = [r for r in archived if r["provider"] == provider]
        assert len(rows) == 2 and rows[0]["observed_at"] != rows[1]["observed_at"]
        facts = {"direct_target_lamports": 3_250_000_000} if provider == "SolBlaze" else {}
        assert all(r["facts"] == facts for r in rows)


def test_definity_matching_stays_separate_from_curve_and_activation(tmp_path, monkeypatch):
    position = dict(vote=VOTE, directedDefinsol=10, directedValueSol="12.0000000009", matchedPlannedSol=30, matchedDeployedSol=14)
    def get(url):
        data = (dict(wallet=WALLET, positions=[position]) if "balance?" in url else
                dict(source="live", epoch=1101, stale=False, validators=[
                    dict(vote=VOTE, totalSol=100, directedSol=40, curveSol=60, stale=False)]))
        return 200, json.dumps(data).encode()
    monkeypatch.setattr(pools, "_read", get)
    pools.capture_current(tmp_path, VOTE, "Definity", WALLET)
    row = pools.current_observations(tmp_path, VOTE, confidential=True)[0]["facts"]
    assert row["direct_exposure_lamports"] == 12_000_000_000
    assert row["matched_deployed_lamports"] == 14_000_000_000
    assert row["pool_curve_lamports"] == 60_000_000_000 and "personal_active_lamports" not in row


def test_historical_allocation_is_validator_wide_and_survives_failed_refresh(tmp_path, monkeypatch):
    data = dict(validator=dict(vote_account=VOTE), epoch=1102, stake=dict(active=150, target=300),
                allocations=[dict(bucket="direct_stake", target=100, actual=70)])
    monkeypatch.setattr(pools, "_read", lambda _: (200, json.dumps(data).encode()))
    observed = pools.capture_jpool_epoch(tmp_path, VOTE, 1102)
    assert observed["allocations"]["direct_stake"] == {"target_lamports": 100, "actual_lamports": 70}
    monkeypatch.setattr(pools, "_read", lambda _: (404, b'{"error":"missing"}'))
    assert pools.capture_jpool_epoch(tmp_path, VOTE, 1102)["coverage"] == "unavailable"
    assert pools.jpool_epoch_observation(tmp_path, VOTE, 1102) == observed
    assert pools.capture_jpool_epoch(tmp_path, VOTE, 740)["coverage"] == "unavailable"


def test_jpool_html_challenge_remains_unavailable_and_relabels_archived_errors(tmp_path, monkeypatch):
    body = b"<!DOCTYPE html><html><head><title>CrowdSec Captcha</title></head></html>"
    monkeypatch.setattr(pools, "_read", lambda _: (200, body))
    archive = folder(tmp_path, VOTE, "raw")
    source = pools.freeze(archive, body, {"http": 200})
    old = {"epoch": 1100, "detail": "Unrecognized historical allocation response", "coverage": "unavailable"}
    envelope = pools.freeze(archive, json.dumps({"vote": VOTE, "summary": old, "source": source}).encode(), {})
    (folder(tmp_path, VOTE, "jpool-allocation") / "1100.failed.json").write_text(json.dumps({"evidence": envelope["sha256"]}))

    for row in (pools.capture_jpool_epoch(tmp_path, VOTE, 1101), pools.jpool_epoch_observation(tmp_path, VOTE, 1100)):
        assert row["coverage"] == "unavailable" and "pool_active_lamports" not in row
        assert row["detail"] == "JPool returned an anti-bot challenge"
    assert not pools.has_jpool_capture(tmp_path, VOTE, 1100)
    assert not pools.has_jpool_capture(tmp_path, VOTE, 1101)


def test_reporting_fetch_pauses_jpool_on_challenge_but_continues_other_sources(tmp_path, monkeypatch, jpool_clock):
    from validator_ledger import practical_jobs

    requests, continued = [], []
    blocked = True
    html = b"<!DOCTYPE html><html><head><title>CrowdSec Captcha</title></head></html>"

    def read(url):
        def allocation(epoch):
            return {"epoch": epoch, "validator": {"vote_account": VOTE}, "stake": {"active": 150, "target": 200}}

        if "/allocation/validators/" in url:
            requests.append("range")
            if blocked:
                return 403, html
            data = [allocation(epoch) for epoch in (1102, 1101, 1100)]
        else:
            epoch = int(url.split("/")[5])
            requests.append(epoch)
            data = allocation(epoch)
        return 200, json.dumps(data).encode()

    monkeypatch.setattr(pools, "_read", read)
    monkeypatch.setattr(practical_jobs, "capture_delegation", lambda *_, **__: "")
    monkeypatch.setattr(dashboard, "capture_kamino_history", lambda *_, **__: continued.append(True) or "")
    profile = {"vote": VOTE, "start_month": "2025-01", "end_month": "2025-01"}
    history = {"epochs": [dict(epoch=e, end="2025-01-03T00:00:00Z") for e in (1100, 1101, 1102)]}
    history["epochs"].append(dict(epoch=1103, end="2099-01-03T00:00:00Z"))

    notice = dashboard.capture_personal_sources(tmp_path, profile, history, lambda *_: None, reingest=False)
    assert requests == ["range"]
    assert "JPool returned an anti-bot challenge" in notice and continued == [True]
    assert not any(pools.jpool_epoch_observation(tmp_path, VOTE, e) for e in (1100, 1101, 1102))
    assert (folder(tmp_path, VOTE, "raw") / sha256(html).hexdigest()).read_bytes() == html

    blocked = False
    jpool_clock(jpool.CHALLENGE_COOLDOWN - 1)
    dashboard.capture_personal_sources(tmp_path, profile, history, lambda *_: None, reingest=True)
    assert requests == ["range"] and continued == [True, True]
    jpool_clock(1)
    dashboard.capture_personal_sources(tmp_path, profile, history, lambda *_: None, reingest=False)
    assert requests == ["range", "range", 1100, 1101, 1102]
    assert all(pools.jpool_epoch_observation(tmp_path, VOTE, e)["coverage"] == "validator only" for e in (1100, 1101, 1102))
    assert not pools.jpool_epoch_observation(tmp_path, VOTE, 1103)


def test_reporting_fetch_skips_unlisted_jpool_epochs_before_fetching_detail(tmp_path, monkeypatch):
    from validator_ledger import practical_jobs

    profile = {"vote": VOTE, "start_month": "2025-01", "end_month": "2025-01"}
    history = {"epochs": [dict(epoch=e, end="2025-01-03T00:00:00Z") for e in range(1098, 1102)]}
    row = {"epoch": 1101, "validator": {"vote_account": VOTE}, "stake": {"active": 150, "target": 200}}
    response = json.dumps([row]).encode()
    requests = []

    def read(url):
        requests.append(url)
        if f"/validators/{VOTE}/delegations?from=1098&to=1101&limit=4" in url:
            return 200, response
        if f"/epochs/1101/delegations/{VOTE}" in url:
            detailed = dict(row, allocations=[dict(bucket="direct_stake", target=100, actual=70)])
            return 200, json.dumps(detailed).encode()
        return 404, b'{}'

    monkeypatch.setattr(pools, "_read", read)
    monkeypatch.setattr(practical_jobs, "capture_delegation", lambda *_, **__: "")
    monkeypatch.setattr(dashboard, "capture_kamino_history", lambda *_, **__: "")
    notice = dashboard.capture_personal_sources(tmp_path, profile, history, lambda *_: None, reingest=False)
    available = pools.jpool_epoch_observation(tmp_path, VOTE, 1101)
    assert available.get("pool_active_lamports") == 150
    assert available["allocations"]["direct_stake"]["actual_lamports"] == 70
    assert "1 of 4 checked epochs" in notice and "paused" not in notice
    assert len(requests) == 2
    for epoch in (1098, 1099, 1100):
        missing = pools.jpool_epoch_observation(tmp_path, VOTE, epoch)
        assert missing["coverage"] == "unavailable" and "pool_active_lamports" not in missing
        raw = folder(tmp_path, VOTE, "raw")
        receipt = json.loads((raw / missing["evidence"]).read_bytes())
        assert receipt["source"]["url"] == requests[0]
        assert (raw / receipt["source"]["sha256"]).read_bytes() == response
    dashboard.capture_personal_sources(tmp_path, profile, history, lambda *_: None, reingest=False)
    assert len(requests) == 2


def test_jpool_routes_share_pacing_and_pause_after_repeated_404s(tmp_path, monkeypatch, jpool_clock):
    calls = []

    def missing(url):
        calls.append((url, jpool.monotonic()))
        jpool_clock(.25)  # The pause starts after the response finishes.
        return 404, b'{}'

    monkeypatch.setattr(pools, "_read", missing)
    monkeypatch.setattr(practical_stake_sources, "_read", missing)
    raw = folder(tmp_path, VOTE, "raw")
    bundle = dict(sources={}, failures={}, issues=[])
    url = f"https://api.jpool.one/delegation?vote={VOTE}&epoch=1100"
    assert practical_stake_sources._get(raw, bundle, "jpool", url) is None
    pools.capture_jpool_epoch(tmp_path, VOTE, 1101)
    pools.capture_jpool_epoch(tmp_path, VOTE, 1102)
    assert [time for _, time in calls] == [0, 1.25, 2.5]
    result = pools.capture_jpool_epoch(tmp_path, VOTE, 1103)
    assert result["deferred"] and result["detail"] == jpool.MISSING
    assert not pools.jpool_epoch_observation(tmp_path, VOTE, 1103)
    jpool_clock(jpool.SHORT_COOLDOWN)
    pools.capture_jpool_epoch(tmp_path, VOTE, 1103)
    assert len(calls) == 4


def test_legacy_jpool_challenge_recovers_without_fetching_vault_again(tmp_path, monkeypatch, jpool_clock):
    from validator_ledger import practical_jobs

    raw = folder(tmp_path, VOTE, "raw")
    vault = practical_stake_sources.freeze(raw, b"vault fixture", {})
    body = b"<!DOCTYPE html><html><head><title>CrowdSec Captcha</title></head></html>"
    monkeypatch.setattr(practical_stake_sources, "_read", lambda _: (200, body))
    bundle = dict(vote=VOTE, epoch=1101, sources={"holdings": vault}, failures={}, issues=[],
                  rejected_sources={}, source_coverage={})
    practical_stake_sources._capture_jpool_composition(raw, bundle, VOTE, 1101)
    before = practical_stake_sources.publish_bundle(tmp_path, VOTE, bundle)["manifest"]
    monkeypatch.setattr(pools, "_read", lambda _: pytest.fail("Allocation must respect the same cooldown"))
    assert pools.capture_jpool_epoch(tmp_path, VOTE, 1101)["detail"] == jpool.CHALLENGE

    jpool_clock(jpool.CHALLENGE_COOLDOWN)
    data = [dict(vote_account=VOTE, epoch=1101, stake_type="jpool", stake_amount=150)]

    def read(url):
        assert url.startswith("https://api.jpool.one/delegation?")
        return 200, json.dumps(data).encode()

    monkeypatch.setattr(practical_stake_sources, "_read", read)
    epochs = [dict(epoch=1101, start="2025-01-01T00:00:00Z", end="2025-01-03T00:00:00Z")]
    practical_jobs.capture_delegation(tmp_path, VOTE, epochs, lambda *_: None)
    after, archived = practical_stake_sources.read_capture(tmp_path, VOTE, 1101)
    assert after["previous_manifest"] == before and after["sources"]["holdings"] == vault
    assert practical_stake_sources.jpool_composition(archived("jpool"), VOTE, 1101) == {"JPool": 150}


def test_unbound_wallet_and_strategy_bindings_never_assign_residual_to_vote():
    assert pools._binding(None, VOTE, WALLET) == {"binding_matches_vote": False}
    assert pools._binding(dict(wallet=WALLET, voteId=None, strategyId=2), VOTE, WALLET) == {
        "binding_matches_vote": False}


def test_duplicate_jpool_assignment_preserves_portfolio_but_blocks_combined_exposure(tmp_path, monkeypatch):
    def get(url):
        if "/find?" in url:
            row = dict(wallet=WALLET, id=1, voteId=VOTE, availableAmount="5000000000")
            return 200, json.dumps([row, row]).encode()
        if "jsol-balances" in url:
            return 200, json.dumps({"total": {WALLET: 10_000_000_000}}).encode()
        return 503, b'{}'
    monkeypatch.setattr(pools, "_read", get)
    result = pools.capture_current(tmp_path, VOTE, "JPool", WALLET)
    assert result["coverage"] == "partial current coverage"
    row, = pools.current_observations(tmp_path, VOTE, confidential=True)
    assert row["facts"] == {"portfolio_jsol_base_units": 10_000_000_000}
