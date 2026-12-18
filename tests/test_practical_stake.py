"""Independent controls for practical, nonposting historical stake scenarios."""
import json
from hashlib import sha256
from io import BytesIO
from urllib.error import HTTPError

import pytest

from tests import public_accounts as public
from validator_ledger.practical_stake import (import_public_epoch, save_stake, save_wallet,
                                            scenario_amounts, stake_report, stake_rows, wallets)
from validator_ledger import practical_stake_sources as sources
from validator_ledger.practical_stake_sources import jpool_composition, pool_name

UNIT = 10**9
VOTE = public.VOTE
START, END = "2025-02-10T00:00:00Z", "2025-02-12T00:00:00Z"


def report(root, epoch=740, start=START, end=END, pools=("Vault",)):
    return stake_report(root, VOTE, epoch, start, end, selected_pools=pools)


def register(root, address, label="Anonymous public example", start="2024-01-01", end=None):
    return save_wallet(root, VOTE, dict(address=address, label=label, start_date=start, end_date=end,
                       ownership_declaration="Synthetic selection of an unrelated public address"))


def bot_sample(wallets=()):
    target = sum(amount for _, amount in wallets)
    return json.dumps({
        "validatorTargets": [{"votePubkey": VOTE, "targetStake": {"directed": target, "bucketDirectedStake": 0},
                              "targetTotalStake": 1000, "existingActiveStake": 900}],
        "directedStakeTargets": [{"votePubkey": VOTE, "sum": target,
                                  "wallets": [{"adress": address, "amount": amount} for address, amount in wallets]}],
    }).encode()


def test_one_vault_index_covers_more_epochs_than_github_anonymous_quota(tmp_path, monkeypatch):
    epochs = range(800, 866)
    revision = "a" * 40
    urls = []
    ref = sources.REPOSITORY + "git/ref/heads/main"
    tree = sources.REPOSITORY + f"git/trees/{revision}?recursive=1"
    unavailable = set()

    class Response(BytesIO):
        status = 200

    class Transport:
        def open(self, request, timeout):
            url = request.full_url
            urls.append(url)
            if url in unavailable:
                raise HTTPError(url, 429, "Synthetic rate limit", {}, BytesIO())
            if url == ref:
                return Response(json.dumps({"object": {"sha": revision}}).encode())
            if url == tree:
                listing = [{"path": f"{epoch}/bot-stats-{offset}.json", "type": "blob"}
                           for epoch in epochs for offset in (300_000, 30_000, 432_000)]
                return Response(json.dumps({"truncated": False, "tree": listing}).encode())
            if url.startswith(f"{sources.RAW}stakebot-data/{revision}/") and url.endswith("/bot-stats-300000.json"):
                return Response(bot_sample())
            raise HTTPError(url, 404, "Synthetic missing auxiliary source", {}, BytesIO())

    monkeypatch.setattr(sources, "build_opener", lambda *_: Transport())
    index = sources.vault_index(tmp_path, VOTE)
    for epoch in epochs:
        sources.capture_vault(tmp_path, VOTE, epoch, "2025-07-20", index=index)
    assert [url for url in urls if url.startswith(sources.REPOSITORY)] == [ref, tree]
    assert index[1] == dict.fromkeys(epochs, 300_000)
    latest = epochs[-1]
    before, read = sources.read_capture(tmp_path, VOTE, latest)
    assert before["offset"] == 300_000
    assert json.loads(read("vault_ref"))["object"]["sha"] == revision
    assert not json.loads(read("vault_tree"))["truncated"]
    unavailable.add(ref)
    sources.capture_vault(tmp_path, VOTE, latest, "2025-07-20")
    after, _ = sources.read_capture(tmp_path, VOTE, latest)
    assert after["failures"]["vault_ref"]["http"] == 429
    assert after["sources"]["bot"] == before["sources"]["bot"]
    assert after["offset"] == before["offset"]


def test_vault_history_gaps_and_fallback_are_auditable(tmp_path, monkeypatch):
    register(tmp_path, public.WALLET)
    register(tmp_path, public.OLD_WALLET)
    revision = "a" * 40
    index = (revision, {740: 100}, {"sources": {}, "failures": {}, "issues": []})
    bot_url = f"{sources.RAW}stakebot-data/{revision}/740/bot-stats-100.json"
    first_holdings = f"{sources.RAW}holdings-data/main/2025-02-10/vSOL-holdings.csv"
    replies = {bot_url: bot_sample([(public.WALLET, 220)]),
               first_holdings: f"wallet,balance\n{public.WALLET},200\n".encode()}

    class Response(BytesIO):
        status = 200

    class Transport:
        def open(self, request, timeout):
            reply = replies.get(request.full_url, 404)
            if isinstance(reply, int):
                raise HTTPError(request.full_url, reply, "Synthetic failure", {}, BytesIO())
            return Response(reply)

    monkeypatch.setattr(sources, "build_opener", lambda *_: Transport())

    def collect(epoch=740):
        sources.capture_vault(tmp_path, VOTE, epoch, "2025-02-11", index=index, start_day="2025-02-10")
        return report(tmp_path, epoch)

    row = collect()
    assert row["holdings_date"] == "2025-02-10"
    assert row["evidence"]["failed_retrievals"]["holdings"]["http"] == 404
    assert row["vault_coverage"] == {"direction": "observed", "holdings": "observed"}
    assert row["personal_directed_lamports"] == 220
    assert row["dependent_target"] == 0 and row["bonus_active_lamports"] is None
    positions = {r["address"]: r for r in row["wallets"]}
    assert positions[public.WALLET]["direction_coverage"] == "observed"
    assert positions[public.OLD_WALLET]["direction_coverage"] == "confirmed_absent"
    assert positions[public.OLD_WALLET]["holdings_coverage"] == "wallet_unlisted"
    assert positions[public.OLD_WALLET]["inclusive_vsol_base_units"] is None

    replies.update({bot_url: b"{}", first_holdings: b"<html>not a CSV</html>"})
    selected = collect()
    assert selected["personal_directed_lamports"] == 220
    assert selected["evidence"]["previous_manifest"] == row["evidence"]["capture_manifest"]
    assert set(selected["evidence"]["rejected_sources"]) == {"bot", "holdings-2025-02-10"}

    index[1][741] = 100
    replies[bot_url.replace("/740/", "/741/")] = 429
    missing = collect(741)
    assert missing["vault_coverage"] == {"direction": "retrieval_failed", "holdings": "unsupported_schema"}
    assert missing["personal_directed_lamports"] is None
    assert all(r["directed_lamports"] is None for r in missing["wallets"])
    replies.clear()
    assert collect(742)["vault_coverage"] == {"direction": "missing_history", "holdings": "missing_history"}


def test_missing_archived_vault_evidence_keeps_manual_epoch_and_baseline(tmp_path):
    register(tmp_path, public.WALLET)
    record = sources.freeze(sources.folder(tmp_path, VOTE, "raw"), bot_sample([(public.WALLET, 220)]), {})
    sources.publish_bundle(tmp_path, VOTE, dict(vote=VOTE, epoch=740, sources={"bot": record},
                                               offset=100, issues=[]))
    missing = sources.folder(tmp_path, VOTE, "raw") / record["sha256"]
    missing.chmod(0o600)   # frozen evidence is read-only, which Windows won't delete
    missing.unlink()
    save_stake(tmp_path, VOTE, dict(epoch=740, pools={"Vault": 900}, personal_active_lamports=100,
                                   evidence="Independent synthetic historical estimate"))
    row = report(tmp_path)
    assert row["vault_coverage"]["direction"] == "evidence_unavailable"
    assert row["personal_directed_lamports"] is None
    assert row["personal_active_lamports"] == 100
    assert scenario_amounts({"inflation": 60}, row, "A") == {"inflation": 60}


def test_independent_90_70_66_65_and_fixed_costs(tmp_path):
    base = dict(epoch=740, validator_active_lamports=100_000 * UNIT, pools={"Vault": 25_000 * UNIT},
                personal_active_lamports=20_000 * UNIT, bonus_active_lamports=4000 * UNIT,
                evidence="Synthetic nonoverlapping effective stakes")
    save_stake(tmp_path, VOTE, base)
    history = report(tmp_path)
    known = dict(inflation=40*UNIT, jito=10*UNIT, leader=50*UNIT, subsidy=0, vote_cost=10*UNIT)
    for mode, net in zip("ABCD", (90, 70, 66, 65)):
        amounts = scenario_amounts(known, history, mode)
        assert sum(amounts[k] for k in ("inflation", "jito", "leader")) - amounts["vote_cost"] == net*UNIT
        assert amounts["vote_cost"] == 10*UNIT
    assert known["inflation"] == 40*UNIT
    fixed = dict(known, subsidy=12*UNIT, reimbursement=3*UNIT, vat=2*UNIT, shared=UNIT)
    adjusted = scenario_amounts(fixed, history, "C")
    assert all(adjusted[k] == fixed[k] for k in ("subsidy", "reimbursement", "vat", "shared"))
    # 50 gross less 1 paid away, times 24% gives 11.76 SOL less retained capacity.
    assert adjusted["leader"] == 38_240_000_000
    assert scenario_amounts(dict(fixed, shared=51*UNIT), history, "B")["leader"] is None
    save_stake(tmp_path, VOTE, dict(epoch=740, validator_active_lamports=100_000 * UNIT,
               pools={"Vault": 25_000 * UNIT}, personal_active_pct="18.25", notes="Edited estimate"))
    assert len(stake_rows(tmp_path, VOTE)) == 1
    updated = report(tmp_path)
    assert updated["personal_active_lamports"] == 18_250 * UNIT
    assert updated["bonus_active_lamports"] is None
    assert scenario_amounts(known, updated, "C")["inflation"] is None
    assert scenario_amounts(known, updated, "B")["inflation"] == 32_700_000_000


def test_manual_bounds_missing_zero_changed_epoch_and_month(tmp_path):
    save_stake(tmp_path, VOTE, dict(month="2025-02", pools={"Jito": 500}, notes="Provider group"))
    current = stake_report(tmp_path, VOTE, 740, START, END, 1000, ["Jito"])
    assert current["excluded_pool_lamports"] == 500 and current["wallets"] == []
    assert current["personal_active_lamports"] is None
    assert report(tmp_path)["excluded_pool_lamports"] is None
    assert report(tmp_path, start="2025-01-31T23:59:59Z", end="2025-02-01T10:00:00Z",
                  pools=["Jito"])["excluded_pool_lamports"] is None
    save_stake(tmp_path, VOTE, dict(epoch=741, pools={"Jito": 0}, notes="Historical confirmed zero"))
    assert report(tmp_path, 741, pools=["Jito"])["excluded_pool_lamports"] == 0
    with pytest.raises(ValueError, match="only once"):
        report(tmp_path, pools=["jito", "Jito"])
    with pytest.raises(ValueError, match="overlap"):
        save_stake(tmp_path, VOTE, dict(epoch=741, pools={"The Vault": 25000},
                   personal_active_lamports=21000, bonus_active_lamports=4100, notes="Overlapping"))
    with pytest.raises(ValueError, match="validator active"):
        save_stake(tmp_path, VOTE, dict(epoch=741, validator_active_lamports=10, pools={"Jito": 7, "JPool": 4},
                                       notes="Invalid groups"))
    save_stake(tmp_path, VOTE, dict(epoch=742, personal_active_lamports=3, notes="No active Vault denominator"))
    assert report(tmp_path, 742)["personal_active_lamports"] is None


def test_public_holdings_direction_activation_and_local_registry(archive, tmp_path):
    register(tmp_path, public.WALLET)
    register(tmp_path, public.OLD_WALLET, label="Other sample")
    register(tmp_path, public.OLD_WALLET, label="Updated sample")
    assert len(wallets(tmp_path, VOTE)) == 2
    imported = import_public_epoch(tmp_path, VOTE, 820, archive)
    assert len(imported["manifest"]) == 64
    start, end = "2025-07-19T01:51:27Z", "2025-07-21T01:18:13Z"
    result = report(tmp_path, 820, start, end)
    wallet = next(r for r in result["wallets"] if r["address"] == public.WALLET)
    assert wallet["inclusive_vsol_base_units"] == 446410644161
    assert wallet["directed_lamports"] == 490464116860
    assert wallet["direction_evidence"] == "finalized instruction and historical bot"
    assert result["total_directed_lamports"] == 490464116860
    assert result["directed_wallet_holdings_vsol_base_units"] == 446410644161
    assert result["personal_wallet_holdings_vsol_base_units"] == 446410644161
    assert result["personal_directed_pct"] == "100"
    assert result["vault_active_lamports"] == 11019414643092
    assert result["vault_transition"] == dict(activating_lamports=0, deactivating_lamports=0)
    assert result["personal_active_lamports"] is None and result["bonus_active_lamports"] is None
    save_stake(tmp_path, VOTE, dict(epoch=820, direct_active_lamports=300*UNIT,
                                   notes="Synthetic epoch-matched active direct tranche"))
    assert report(tmp_path, 820, start, end)["personal_active_lamports"] == 300*UNIT
    register(tmp_path, public.WALLET, start="2025-07-20")
    assert report(tmp_path, 820, start, end)["personal_active_lamports"] is None
    register(tmp_path, public.WALLET, start=None)
    assert report(tmp_path, 820, start, end)["personal_directed_lamports"] is None


def test_public_bonus_removes_all_registered_directions_once(archive, tmp_path):
    register(tmp_path, public.WALLET)
    import_public_epoch(tmp_path, VOTE, 1102, archive)
    start, end = "2026-12-01T06:25:59Z", "2026-12-02T08:09:15Z"
    row = report(tmp_path, 1102, start, end)
    assert (row["rank"], row["rank_without"], row["dependent_target"]) == (11, 18, 0)
    assert row["bonus_active_lamports"] is None
    bot = json.loads((archive / "stake-m00-20261202-v2" / "bot1102.body").read_bytes())
    all_wallets = next(r["wallets"] for r in bot["directedStakeTargets"] if r["votePubkey"] == VOTE)
    second, = [w["adress"] for w in all_wallets if w["adress"] != public.WALLET]
    register(tmp_path, second)
    save_stake(tmp_path, VOTE, dict(epoch=1102, direct_active_lamports=950*UNIT, notes="Illustrative dated tranche"))
    row = report(tmp_path, 1102, start, end)
    assert row["rank_without"] > 100 and row["dependent_target"] == 4328767393960
    assert row["personal_active_lamports"] == 950*UNIT
    assert row["bonus_active_lamports"] is None
    assert row["personal_directed_pct"] == "100"
    eligible = sorted((t for t in bot["validatorTargets"] if t["onAllowList"] and t["meetsDelegationCriteria"]),
                      key=lambda t: -int(t["targetStake"]["directed"]))
    cutoff_vote = eligible[99]["votePubkey"]
    save_wallet(tmp_path, cutoff_vote, dict(address="84VNUpUyHAB9ShaF9WshrwwCfQYU8toXazPaVcZ1p7B",
                label="Anonymous cutoff example", start_date="2024-01-01", ownership_declaration="Synthetic selection"))
    import_public_epoch(tmp_path, cutoff_vote, 1102, archive)
    cutoff = stake_report(tmp_path, cutoff_vote, 1102, start, end)
    assert (cutoff["rank"], cutoff["rank_without"], cutoff["dependent_target"]) == (100, 111, 4328767393960)
    assert cutoff["vault_transition"]["activating_lamports"] == 4329204206679
    assert cutoff["bonus_active_lamports"] is None
    estimated = stake_report(tmp_path, cutoff_vote, 1102, start, end, estimate_vault_targets=True)
    assert estimated["dependent_target"] == 4328767393960
    assert estimated["bonus_active_lamports"] is None


def test_jpool_public_history_voting_epoch_and_group_coverage(archive):
    body = (archive / "jpool-svt-20261202" / "deleg740.body").read_bytes()
    assert sha256(body).hexdigest() == "49db24332284cc982f4f153fbd90147906861f5e8871afc7518bd92145af9946"
    vote = "Chorus6Kis8tFHA7AowrPMcRJk3LbApHTYpgSNXzY5KE"
    pools = jpool_composition(body, vote, 740)
    assert pools["Jito"] == 1001462 and pool_name("The Vault") not in pools
    with pytest.raises(ValueError, match="mismatch"):
        jpool_composition(body, vote, 741)
