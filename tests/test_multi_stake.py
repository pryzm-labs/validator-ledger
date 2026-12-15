"""Two earning epochs, two declared wallets and independent controls through authenticated forms."""
import json
import re
from decimal import Decimal

from tests.public_accounts import WALLET, OLD_WALLET
from tests.server import local_server
from tests.test_dashboard import (HISTORICAL_REVIEW, MONTHLY_RESULTS, SCENARIOS, SOL, show_without_stake, earned_section, exported,
                                            post_and_finish, synthetic_example, synthetic_sources)
from validator_ledger.dashboard_profile import read_profile, write_profile


def two_epochs(*args):
    epochs, boundaries, obs, prices, a, b, c, rates, d = synthetic_sources(*args)
    epochs[801] = epochs[800].copy()
    prices[801] = prices[800].copy()
    prices[800]["time"] = "2025-02-14T00:00:00Z"
    boundaries.update({801: ("2025-02-15T00:00:00Z", "Synthetic mid-month boundary"),
                       802: ("2025-03-01T00:00:00Z", "Synthetic month end")})
    return epochs, boundaries, obs, prices, a, b, c, rates, d


def combined_example(web, root):
    synthetic_example(web, root, source_data=two_epochs)
    for address, label in ((WALLET, "Synthetic wallet A"), (OLD_WALLET, "Synthetic wallet B")):
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=address, label=label, start_date="2025-01-01",
                 ownership_declaration="Synthetic inclusion for arithmetic only"))
    for epoch in (800, 801):
        base = dict(epoch=str(epoch), coverage="historical record", evidence="Synthetic historical vote and activation record")
        for provider, wallet, exposure, direct, bonus, ids in (
                ("Native", WALLET, 10000, 10000, 0, "native-account-a"),
                ("JPool", OLD_WALLET, 5000, 4000, 2000, "jsol-position-b,matching-allocation-b")):
            web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider=provider, wallet=wallet,
                     position_ids=ids, exposure=str(exposure), direct_active=str(direct),
                     matching_active=str(bonus), matching_target=str(3000 if bonus else 0),
                     pool_total="16000" if provider == "JPool" else ""))
            other = OLD_WALLET if wallet == WALLET else WALLET
            web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider=provider, wallet=other,
                     coverage="confirmed absent"))
        web.post("/stake?view=epochs", "p-sfdp", dict(epoch=str(epoch), eligibility="eligible", policy="matching",
                 eligible_external_lamports="50000", foundation_active_lamports="50000",
                 residual_active_lamports="50000" if epoch == 800 else "10000",
                 active_target_epoch="" if epoch == 800 else "800", evidence="Synthetic SFDP stake and timing"))
    web.post("/stake", "p-provider-selection", dict(Native="yes", JPool="yes", direct="yes", pool_matching="yes", sfdp="yes"))


def test_combined_monthly_selection_and_gaps(tmp_path):
    with local_server(tmp_path / "home") as web:
        combined_example(web, tmp_path / "synthetic")
        original = web.get("/download?kind=monthly")
        capital = json.loads(web.get("/download?kind=capital"))
        early, late = sorted(capital["epochs"], key=lambda e: e["epoch"])
        # First epoch has no active matching beyond residual. Second has 40,000 matching active.
        # Removing 16,000 from the previous 50,000 target assigns 32% of that 40,000 to the removal.
        assert early["combined_active_lamports"] == 16_000 * SOL
        assert late["sfdp"]["dependent_active_lamports"] == 12_800 * SOL
        assert late["combined_active_pct"] == "28.8"
        assert sum(late["combined_revenue_lamports"].values()) == 28_800_000_000
        # Each epoch earns 100 SOL less 10 in fixed voting fees. The selected loss is 16 + 28.8.
        adjusted, = exported(web, "monthly&mode=E")
        assert Decimal(adjusted["net_sol"]) == Decimal("135.2")
        assert Decimal(adjusted["economic_profit_usd"]) == 12020
        assert b"13,520.00" in web.get("/stake")
        # A whole-pool scenario includes the same direct position. It cannot change E.
        web.post("/stake?view=scenarios", "p-pools", {"pools": "JPool"})
        assert Decimal(exported(web, "monthly&mode=D")[0]["net_sol"]) == 148
        assert exported(web, "monthly&mode=E")[0]["net_sol"] == adjusted["net_sol"]
        # The same economic position cannot be reintroduced under another wallet/binding.
        web.post("/stake?view=epochs", "p-provider-observation", dict(epoch="801", provider="JPool", wallet=WALLET,
                 coverage="manual estimate", evidence="Synthetic competing binding", position_ids="jsol-position-b",
                 direct_active="4000"), expected=400)
        web.post("/stake", "p-provider-selection", dict(Native="yes", JPool="yes", SolBlaze="yes", direct="yes"))
        # Unknown SolBlaze is left out: 10,000 Native + 4,000 JPool remove 14 of 100 SOL in each of two epochs.
        partial, = exported(web, "monthly&mode=E")
        assert partial["net_sol"] == "152.000000000" and "Missing coverage includes SolBlaze" in json.dumps(partial)
        assert web.get("/download?kind=monthly") == original


def test_financial_views_adjust_for_all_personal_stake_and_matching(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        combined_example(web, root)
        recorded = web.get("/download?kind=monthly")
        web.post("/stake", "p-provider-selection", dict(Native="yes", direct="yes"))
        assert Decimal(exported(web, "monthly&mode=E")[0]["net_sol"]) == 160
        assert b'name="estimate" value="yes">' in web.get(SCENARIOS)
        recorded_revenue = earned_section(web)
        # A view saved by an older version as C is read as the without-stake results.
        write_profile(root, dict(read_profile(root), financial_view="C"))
        assert b"Showing results without your stake and matching." in web.get("/overview")
        show_without_stake(web)
        # 40,000 covered SOL in the first epoch and 16,000 in the second. The first epoch's
        # covered removal also accounts for 32,000 active SFDP SOL in the second (40/50 * 40,000).
        partial = web.get("/overview")
        assert b'status-partial">Partial</span> Revenue and PnL reflect the stake deductions' in partial and b"Definity" in partial
        assert b"18,000.00" in partial and b"9,200.00" in partial and b"7,700.00" in partial

        for epoch in (800, 801):
            web.post(HISTORICAL_REVIEW, "p-stake", dict(period=str(epoch), personal_active="20000",
                     direct_active="20000", bonus_active="4000", pools="Vault=30000", notes="Synthetic Vault allocation"))
            base = dict(epoch=str(epoch), evidence="Synthetic historical position")
            for provider, direct, bonus in (("SolBlaze", 3000, 1000), ("Definity", 2000, 0)):
                web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider=provider, wallet=WALLET,
                         coverage="historical record", position_ids=provider, exposure=str(direct),
                         direct_active=str(direct), matching_active=str(bonus), pool_total="10000"))
                web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider=provider, wallet=OLD_WALLET,
                         coverage="confirmed absent"))

        # 46,000 direct and pool-matched SOL reduce both epochs. In the second epoch, 36,800 more
        # SOL are attributable via SFDP (46,000 / 50,000 of 40,000 matching SOL). Vote fees stay fixed.
        for path in ("/overview", MONTHLY_RESULTS):
            page = web.get(path)
            assert b"Showing results without your stake and matching." in page
            assert b"<td>18,000.00</td><td>5,120.00</td>" in page
            assert b"3,620.00" in page
        earned = earned_section(web)
        assert earned == recorded_revenue
        assert b"<summary>Earned revenue" in earned and b"18,000.00" in earned
        assert b"Revenue view" not in earned and b"Estimated earned revenue breakdown" not in earned
        assert Decimal(exported(web, "monthly&mode=E")[0]["net_sol"]) == 160
        assert web.get("/download?kind=monthly") == recorded


def test_adjusted_ledger_retains_vault_deductions_with_an_uncovered_epoch(tmp_path):
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic", source_data=two_epochs)
        web.post("/monthly?month=2025-02", "p-month", dict(mainnet_usd="15000"))
        recorded = web.get("/download?kind=monthly")
        assert Decimal(exported(web, "monthly")[0]["economic_profit_usd"]) == 2000
        show_without_stake(web)
        # The first epoch has 24% Vault stake including its bonus. The second has no covered stake.
        for path in ("/overview", MONTHLY_RESULTS):
            page = web.get(path)
            assert b'status-partial">Partial</span> Revenue and PnL reflect the stake deductions' in page and b"SFDP matching" in page
            assert b"18,000.00" in page and b"15,600.00" in page
            assert b"Operating PnL" in page and b"PnL after operator time" in page
            assert b'<span class="pnl-gain">+100.00</span>' in page
            assert b'<span class="pnl-loss">-400.00</span>' in page
        earned = earned_section(web)
        assert b"18,000.00" in earned and b"15,600.00" not in earned
        assert b'status-partial">Partial</span> Revenue and PnL' not in earned
        assert web.get("/download?kind=monthly") == recorded
        web.post("/monthly?month=2025-02", "p-month", dict(mainnet_usd="15100"))
        # Expenses of 15,600 equal the estimated net: operating PnL 0, then 500 of operator time.
        assert b'<td>0.00</td><td>500.00</td><td><span class="pnl-loss">-500.00</span></td>' in web.get(MONTHLY_RESULTS)


def test_blazestake_historical_pool_alias():
    from validator_ledger.practical_stake_sources import jpool_composition
    body = json.dumps([dict(vote_account=WALLET, epoch=740, stake_type="blazestake", stake_amount=123)]).encode()
    assert jpool_composition(body, WALLET, 740) == {"SolBlaze": 123}


def test_current_target_and_historical_allocation_remain_separate(tmp_path, monkeypatch):
    from validator_ledger import practical_pool_sources as pools, practical_revenue
    from validator_ledger.dashboard_profile import VOTES

    root = tmp_path / "synthetic"
    vote = VOTES["public-kurash"]
    calls = []

    def read(url):
        calls.append(url)
        if "cls_user_target" in url:
            return 200, json.dumps({"success": True, "stakes": {vote: 123}}).encode()
        if f"/epochs/800/delegations/{vote}" not in url:
            raise OSError("Unconfigured synthetic provider")
        return 200, json.dumps({"validator": {"vote_account": vote}, "epoch": 800,
                                "stake": {"active": 20 * SOL, "target": 25 * SOL},
                                "allocations": [{"bucket": "direct", "target": 5 * SOL, "actual": 2 * SOL}]}).encode()

    monkeypatch.setattr(pools, "_read", read)
    with local_server(tmp_path / "dashboard") as web:
        synthetic_example(web, root)
        baseline = web.get("/download?kind=monthly")
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Synthetic account",
                 ownership_declaration="Synthetic control", start_date="2025-01-01"))
        assert sum("/epochs/800/delegations/" in url for url in calls) == 1
        assert sum("cls_user_target" in url for url in calls) == 1
        prior_calls = list(calls)
        page = web.get("/stake?epoch=800")
        assert b"Fetch JPool allocation" not in page and b"Current provider lookups" not in page
        assert b"Inspect epoch" not in page and b"data-auto-submit>" in page
        assert b'<noscript><button type="submit">Open epoch</button></noscript>' in page
        epoch = page.split(b'id="provider-coverage"', 1)[1].split(b"</section>", 1)[0]
        assert b"Only the pool\xe2\x80\x99s total is known" in epoch.split(b"<td>JPool", 1)[1].split(b"</tr>", 1)[0]
        assert b"No history for your wallets" in epoch.split(b"<td>SolBlaze", 1)[1].split(b"</tr>", 1)[0]
        assert "JPool’s allocation covers the whole validator".encode() in page
        assert calls == prior_calls
        requested = []

        def capture(_root, _vote, first, last, **kwargs):
            requested.append((first, last, kwargs["reingest"]))
            return []

        monkeypatch.setattr(practical_revenue, "capture_history", capture)
        monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)
        post_and_finish(web, "/settings", "p-retrieve")
        assert requested == [("2025-02", "2025-02", False)] and calls == prior_calls
        web.post("/stake", "p-provider-selection", dict(SolBlaze="yes", JPool="yes", direct="yes"))
        capital = json.loads(web.get("/download?kind=capital"))
        observation, = (r for r in capital["current_observations"] if r["provider"] == "SolBlaze")
        assert observation["wallet"] == WALLET and observation["facts"]["direct_target_lamports"] == 123 * SOL
        epoch, = capital["epochs"]
        assert epoch["providers"]["JPool"]["pool_total"] == 20 * SOL
        assert epoch["providers"]["SolBlaze"]["exposure"] is None
        assert epoch["combined_active_lamports"] == 0 and epoch["uncovered_providers"] == ["SolBlaze", "JPool"]
        assert web.get("/download?kind=monthly") == baseline
        web.post("/stake", "p-provider-selection", dict(sfdp="yes"))
        assert exported(web, "monthly&mode=E")[0]["net_sol"] == "90.000000000"
        post_and_finish(web, "/settings", "p-period", dict(name="Synthetic longer period",
                        start_month="2025-02", end_month="2025-03"))
        assert requested[-1] == ("2025-02", "2025-03", False) and calls == prior_calls


def test_isolated_jpool_gap_and_two_epoch_gap_are_distinct(tmp_path):
    def six_epochs(*args):
        epochs, boundaries, comparisons, prices, *rest = synthetic_sources(*args)
        for i, date in enumerate(("05", "10", "15", "20", "25"), 801):
            epochs[i] = epochs[800]
            boundaries[i] = (f"2025-02-{date}T00:00:00Z", "Synthetic boundary")
            prices[i] = prices[800]
        boundaries[806] = ("2025-03-01T00:00:00Z", "Synthetic boundary")
        for i in epochs:
            prices[i] = dict(prices[i], time=boundaries[i][0])
        return epochs, boundaries, comparisons, prices, *rest

    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root, source_data=six_epochs)
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Synthetic account",
                        ownership_declaration="Synthetic control", start_date="2025-01-01"))
        for epoch, amount in ((800, 4), (802, 0), (805, 8)):
            web.post("/stake?view=epochs", "p-provider-observation", dict(provider="JPool", wallet=WALLET, epoch=str(epoch),
                     exposure=str(amount), direct_active=str(amount), pool_total="20", matching_active="0",
                     coverage="historical record", position_ids="synthetic-jsol", evidence="Synthetic dated evidence"))
        web.post("/stake?view=scenarios", "p-pools", {"pools": "JPool"})
        web.post("/stake", "p-provider-selection", {"JPool": "yes", "direct": "yes", "estimate_stake_gaps": "yes"})
        epochs = {r["epoch"]: r for r in json.loads(web.get("/download?kind=capital"))["epochs"]}
        assert epochs[801]["providers"]["JPool"]["gap_estimate"]["epoch"] == 800
        assert epochs[801]["combined_active_lamports"] == 4 * SOL
        assert epochs[801]["excluded_pool_lamports"] == 20 * SOL
        assert epochs[802]["providers"]["JPool"]["direct_active"] == 0
        for epoch in (803, 804):
            # A two-epoch gap is not estimated; the unknown JPool stake is left out of the minimum.
            assert epochs[epoch]["providers"]["JPool"]["direct_active"] is None
            assert epochs[epoch]["combined_active_lamports"] == 0 and epochs[epoch]["uncovered_providers"] == ["JPool"]
            assert epochs[epoch]["excluded_pool_lamports"] is None


def _definity(pool, traced, records=()):
    from datetime import datetime, timezone
    from validator_ledger.practical_multi_stake import provider_report
    owned = "operator-declared for the whole epoch"
    stake = dict(pools={} if pool is None else {"Definity": pool},
                 wallets=[dict(address=WALLET, ownership_status=owned), dict(address=OLD_WALLET, ownership_status=owned)])
    start, end = datetime(2025, 2, 1, tzinfo=timezone.utc), datetime(2025, 2, 3, tzinfo=timezone.utc)
    return provider_report("Definity", list(records), stake, start, end, traced=traced)


def test_traced_definity_principal_fills_direct_active_within_the_observed_pool():
    from validator_ledger.practical_multi_stake import AMOUNTS
    absent = dict(provider="Definity", wallet=OLD_WALLET, coverage="confirmed absent", **dict.fromkeys(AMOUNTS, 0))
    absent["pool_total"] = None
    # 3,000 SOL traced in wallet A, wallet B confirmed absent, 20,000 SOL Definity stake observed.
    report = _definity(20_000 * SOL, {WALLET: 3_000 * SOL}, [absent])
    assert report["direct_active"] == 3_000 * SOL and report["matching_active"] is None
    assert report["traced_estimate"]["capped"] is False and not report["issues"]
    # Traced principal larger than the observed pool stake is capped at the pool: 1,200 SOL.
    report = _definity(1_200 * SOL, {WALLET: 3_000 * SOL}, [absent])
    assert report["direct_active"] == 1_200 * SOL and report["traced_estimate"]["capped"] is True
    # Two traced wallets: 3,000 + 4,000 = 7,000, capped at 5,000.
    report = _definity(5_000 * SOL, {WALLET: 3_000 * SOL, OLD_WALLET: 4_000 * SOL})
    assert report["direct_active"] == 5_000 * SOL and report["traced_estimate"]["capped"] is True
    # Without an observed pool total there is nothing to check the estimate against.
    report = _definity(None, {WALLET: 3_000 * SOL}, [absent])
    assert report["direct_active"] is None and "traced_estimate" not in report
    # An untraced wallet keeps the provider total unknown.
    report = _definity(20_000 * SOL, {WALLET: 3_000 * SOL})
    assert report["direct_active"] is None and "traced_estimate" not in report
    # A saved historical record takes precedence over the traced estimate.
    record = dict(absent, wallet=WALLET, coverage="historical record", direct_active=1_000 * SOL, matching_active=None,
                  exposure=None, matching_target=None)
    report = _definity(20_000 * SOL, {WALLET: 3_000 * SOL}, [record, absent])
    assert report["direct_active"] == 1_000 * SOL and "traced_estimate" not in report


def test_traced_definity_principal_reduces_the_stake_view_only_when_estimates_are_enabled(tmp_path, monkeypatch):
    from validator_ledger import practical_multi_stake
    from tests.test_dashboard import HISTORICAL_REVIEW as REVIEW

    monkeypatch.setattr(practical_multi_stake, "wallet_stake_estimates",
                        lambda root, profile, history: {800: {"Definity": {WALLET: 3_000 * SOL},
                                                              "Native": {WALLET: 1_000 * SOL, OLD_WALLET: 0}}})
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic")
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Synthetic wallet A", start_date="2025-01-01",
                 ownership_declaration="Synthetic inclusion for arithmetic only"))
        web.post(REVIEW, "p-stake", dict(period="800", pools="Definity=20000", validator_active="100000",
                 notes="Synthetic Definity stake on the validator"))
        web.post("/stake", "p-provider-selection", dict(Definity="yes", direct="yes"))
        # Without the estimate nothing selected is known, so there is no useful adjusted figure.
        recorded = exported(web, "monthly&mode=E")[0]
        assert recorded["net_sol"] == "" and "wallet history" not in json.dumps(recorded)
        web.post("/stake", "p-provider-selection", dict(Definity="yes", direct="yes", estimate_stake_gaps="yes"))
        # 3,000 of 100,000 SOL is 3% of the 100 SOL of stake-dependent earnings; the 10 SOL vote cost is fixed.
        adjusted = exported(web, "monthly&mode=E")[0]
        assert adjusted["net_sol"] == "87.000000000"
        assert "Definity direct stake estimated from wallet history and snapshots" in json.dumps(adjusted)
        page = web.get("/stake?epoch=800")
        epoch = page.split(b'id="provider-coverage"', 1)[1].split(b"</section>", 1)[0]
        row = epoch.split(b"<td>Definity</td>", 1)[1].split(b"</tr>", 1)[0]
        assert row.startswith(b"<td>3,000.00 SOL</td>") and b"<td>20,000.00 SOL</td>" in row
        assert b'status-estimated">Estimated</span> from your wallet history' in row
        assert b"Your direct stake</span><strong>3,000.00 SOL" in epoch and b"Included stake: <strong>3,000.00 SOL" in epoch
        capital = json.loads(web.get("/download?kind=capital"))
        assert capital["epochs"][0]["providers"]["Definity"]["direct_active"] == 3_000 * SOL
        # A second wallet without a Definity estimate blocks that total and is named; Native stays known.
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=OLD_WALLET, label="Synthetic wallet B", start_date="2025-01-01",
                 ownership_declaration="Synthetic inclusion for arithmetic only"))
        web.post("/stake", "p-provider-selection", dict(Definity="yes", Native="yes", direct="yes", estimate_stake_gaps="yes"))
        epoch = web.get("/stake?epoch=800").split(b'id="provider-coverage"', 1)[1].split(b"</section>", 1)[0]
        assert b"Included stake: <strong>1,000.00 SOL</strong>" in epoch
        assert b"<td>Definity</td>" in epoch and b'Not counted</span> because unknown: Definity direct stake' in epoch
        definity = epoch.split(b"<td>Definity</td>", 1)[1].split(b"</tr>", 1)[0]
        assert b"No record or estimate for Synthetic wallet B" in definity
        assert b'status-uncounted">Not counted</span>' in definity
        native = epoch.split(b"<td>Native</td>", 1)[1].split(b"</tr>", 1)[0]
        assert native.startswith(b"<td>1,000.00 SOL</td>") and b'Estimated</span> from your current stake accounts' in native
        # With nothing selected the cards say so instead of showing zero.
        web.post("/stake", "p-provider-selection", dict(estimate_stake_gaps="yes"))
        epoch = web.get("/stake?epoch=800").split(b'id="provider-coverage"', 1)[1].split(b"</section>", 1)[0]
        assert b"No stake is included yet" in epoch and b'Your direct stake</span><strong><span class="status status-uncounted">Not counted' in epoch


def test_jpool_composition_and_allocation_totals_agree_within_tolerance():
    from datetime import datetime, timezone
    from validator_ledger.practical_multi_stake import provider_report
    day = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 3, tzinfo=timezone.utc)
    # Public StakeCraft epoch 1101: /delegation reports 40,928.871386937 and /allocation 40,928.873053177 SOL.
    stake = dict(pools={"JPool": 40_928_871_386_937}, wallets=[])
    report = provider_report("JPool", [], stake, *day, dict(pool_active_lamports=40_928_873_053_177))
    assert report["pool_total"] == 40_928_871_386_937 and not report["issues"]
    # A 10 SOL disagreement (above max(1 SOL, 0.01% = 4.09 SOL)) is still a conflict.
    report = provider_report("JPool", [], stake, *day, dict(pool_active_lamports=40_938_871_386_937))
    assert report["pool_total"] is None and report["issues"]


def test_wallet_estimates_from_history_and_current_snapshots(monkeypatch):
    from validator_ledger import (practical_directed_estimates, practical_directed_history, practical_multi_stake,
                                  practical_pool_sources)
    vote = "Vote111111111111111111111111111111111111111"
    epochs = [dict(epoch=e, start=f"2025-02-0{d}T00:00:00Z", end=f"2025-02-0{d + 2}T00:00:00Z")
              for e, d in ((800, 1), (801, 3), (802, 5), (803, 7))]
    complete = dict(scan_state="reached start", pending={})

    def scan(wallet, state="reached start", events=(), **extra):
        return dict(wallet=wallet, start="2025-02-01", end="2025-02-08", scan_state=state, pending={},
                    events=list(events), **extra)
    deposit = dict(provider="Definity", action="Directed deposit", target_vote=vote, timestamp="2025-02-04T12:00:00Z")
    elsewhere = dict(deposit, target_vote="Other11111111111111111111111111111111111111", timestamp="2025-02-01T12:00:00Z")
    scans = [scan("A", events=[deposit]), scan("B", events=[elsewhere]),
             scan("C", state="in progress", definsol_scan=complete), scan("E", state="in progress")]

    def snapshot(wallet, provider, **facts):
        return None, dict(wallet=wallet, facts=facts, summary=dict(provider=provider, coverage="current only",
                                                                   observed_at="2026-12-01T00:00:00+00:00"))
    never = 2**64 - 1
    snapshots = [snapshot("B", "SolBlaze", direct_target_lamports=0), snapshot("B", "JPool", direct_exposure_lamports=0),
                 snapshot("C", "SolBlaze", direct_target_lamports=0), snapshot("A", "SolBlaze", direct_target_lamports=5),
                 snapshot("D", "Native", observation_epoch=801, positions=[
                     dict(authority_roles=["staker", "withdrawer"], delegated_lamports=500 * SOL, activation_epoch=799, deactivation_epoch=800),
                     dict(authority_roles=["staker"], delegated_lamports=200 * SOL, activation_epoch=800, deactivation_epoch=never),
                     dict(authority_roles=["withdrawer"], delegated_lamports=999 * SOL, activation_epoch=700, deactivation_epoch=never)])]
    monkeypatch.setattr(practical_multi_stake, "wallets", lambda root, v: [])
    monkeypatch.setattr(practical_multi_stake, "_kamino_bsol_holdings", lambda *_: {})
    monkeypatch.setattr(practical_directed_history, "saved_wallet_history", lambda *_: scans)
    monkeypatch.setattr(practical_pool_sources, "_observation_envelopes", lambda *_: iter(snapshots))
    monkeypatch.setattr(practical_directed_estimates, "wallet_estimates", lambda *_, **__: {
        802: {"Definity": [dict(wallet="A", estimated_principal_lamports=1_000 * SOL)]}})
    estimates = practical_multi_stake.wallet_stake_estimates(None, dict(vote=vote), dict(epochs=epochs))
    # Definity: A is zero until the epoch after its deposit starts; C's definSOL account history is complete.
    # B has no CLS target or JPool direction and no events, so both are zero; A still has a CLS target.
    # Native: 500 SOL active in 800 (deactivating at 800), 200 SOL from 801; withdraw authority alone is excluded.
    pools = {"Definity": {"A": 0, "B": 0, "C": 0}, "SolBlaze": {"B": 0}, "JPool": {"B": 0}}
    # Epoch 803 starts before the checked history ends on 8 February and ends after it, so the zero rules
    # still apply. A's deposit has no traced principal for 803, so A stays open there.
    later = dict(pools, Definity={"B": 0, "C": 0})
    assert estimates == {800: dict(pools, Native={"D": 500 * SOL}), 801: dict(pools, Native={"D": 200 * SOL}),
                         802: dict(pools, Definity={"A": 1_000 * SOL, "B": 0, "C": 0}), 803: later}


def test_kamino_bsol_collateral_backs_the_current_cls_target(monkeypatch):
    from validator_ledger import (practical_directed_estimates, practical_directed_history, practical_kamino_positions,
                                  practical_kamino_sources, practical_multi_stake, practical_pool_sources)
    bsol = practical_kamino_sources.PROVIDER_MINTS["SolBlaze"]
    epochs = [dict(epoch=e, start=f"2025-02-0{d}T00:00:00Z", end=f"2025-02-0{d + 2}T00:00:00Z")
              for e, d in ((800, 1), (801, 3), (802, 5), (803, 7))]

    def mark(when, sol):
        return dict(timestamp=when, deposit_mints=[bsol] if sol else [], gross_sol=sol)

    def position(wallet, obligation, start="2025-01-01"):
        return dict(provider="SolBlaze", wallet=wallet, obligation=obligation, allocations=[
            dict(ownership_covered=True, effective_start_date=start, effective_end_date=None)])
    captures = {
        # K: empty on 31 January, then 40, 25, 50, 45 and 60 SOL of bSOL collateral.
        "obK": dict(multiply_verified=True, metrics=[
            mark("2025-01-31T00:00:00.000Z", None), mark("2025-02-02T00:00:00.000Z", "40.0000000005"),
            mark("2025-02-04T00:00:00.000Z", "25"), mark("2025-02-05T00:00:00.000Z", "50"),
            mark("2025-02-06T12:00:00.000Z", "45"), mark("2025-02-08T00:00:00.000Z", "60")]),
        # An unverified product is ignored even with a large balance.
        "obK2": dict(multiply_verified=False, metrics=[mark("2025-01-01T00:00:00.000Z", "999")]),
        # N holds 5 SOL from 1 February, but the position is only included from 6 February.
        "obN": dict(multiply_verified=True, metrics=[mark("2025-02-01T00:00:00.000Z", "5")]),
        # L has collateral but a zero CLS target.
        "obL": dict(multiply_verified=True, metrics=[mark("2025-01-01T00:00:00.000Z", "70")]),
    }
    monkeypatch.setattr(practical_kamino_positions, "positions", lambda root, vote: [
        position("K", "obK"), position("K", "obK2"), position("N", "obN", "2025-02-06"), position("L", "obL")])
    monkeypatch.setattr(practical_kamino_positions, "candidates", lambda root, vote: [])
    monkeypatch.setattr(practical_kamino_sources, "read_position", lambda root, vote, p, rate: captures[p["obligation"]])

    def snapshot(wallet, target):
        return None, dict(wallet=wallet, facts=dict(direct_target_lamports=target), summary=dict(
            provider="SolBlaze", coverage="current only", observed_at="2026-12-01T00:00:00+00:00"))
    snapshots = [snapshot("K", 30 * SOL), snapshot("N", 10 * SOL), snapshot("L", 0)]
    monkeypatch.setattr(practical_multi_stake, "wallets", lambda root, v: [])
    monkeypatch.setattr(practical_directed_history, "saved_wallet_history", lambda *_: [])
    monkeypatch.setattr(practical_pool_sources, "_observation_envelopes", lambda *_: iter(snapshots))
    monkeypatch.setattr(practical_directed_estimates, "wallet_estimates", lambda *_, **__: {
        801: {"SolBlaze": [dict(wallet="K", estimated_principal_lamports=3 * SOL)]}})
    estimates = practical_multi_stake.wallet_stake_estimates(None, dict(vote="Vote1"), dict(epochs=epochs))
    # K's unbroken holdings start on 2 February, after epoch 800 starts, so 800 has no estimate.
    # 801: lowest collateral is 25 SOL, plus 3 SOL traced in the wallet: 28 SOL, under the 30 SOL target.
    # 802: lowest is 45 SOL and 803 opens at 45 SOL; both are capped at the 30 SOL target.
    # N counts only once its position is included for the whole epoch: 5 SOL in 803.
    assert estimates == {801: {"SolBlaze": {"K": 28 * SOL}}, 802: {"SolBlaze": {"K": 30 * SOL}},
                         803: {"SolBlaze": {"K": 30 * SOL, "N": 5 * SOL}}}


def test_kamino_bsol_note_names_each_reason():
    from datetime import datetime, timezone
    from validator_ledger.practical_multi_stake import kamino_bsol_note

    def at(day):
        return datetime(2025, 2, day, tzinfo=timezone.utc)
    observed, start, end = datetime(2026, 12, 1, tzinfo=timezone.utc), at(5), at(7)
    found = dict(included=False, captured=False, verified=False, marks=[], windows=[])
    pending = dict(found, included=True)
    unverified = dict(pending, captured=True)
    held = dict(unverified, verified=True, windows=[(at(1), None)], marks=[(at(2), 40 * SOL), (at(6), 25 * SOL)])
    late = dict(held, marks=[(at(4), 0), (at(6), 25 * SOL)])
    assert kamino_bsol_note([held], 0, observed, start, end) == (
        "SolBlaze reports no CLS target to this validator (checked 2026-12-01)")
    assert kamino_bsol_note([held], None, None, start, end) == "no SolBlaze check yet, use Fetch new data"
    assert kamino_bsol_note([found], SOL, observed, start, end) == "position found but not included"
    assert kamino_bsol_note([pending], SOL, observed, start, end) == "history not fetched, use Fetch new data"
    assert kamino_bsol_note([unverified], SOL, observed, start, end) == "not confirmed as bSOL Multiply"
    # Collateral was zero on 4 February and positive from 6 February, after epoch start on the 5th.
    assert kamino_bsol_note([late], SOL, observed, start, end) == "counted from 2025-02-06"
    # Lowest collateral across 5–7 February: 40 SOL at the start, then 25 SOL.
    assert kamino_bsol_note([held], SOL, observed, start, end) == "25.00 SOL counted"


def test_sfdp_estimate_from_the_saved_jpool_breakdown_through_the_dashboard(tmp_path, monkeypatch):
    from validator_ledger import practical_sfdp
    from validator_ledger.practical_stake_sources import folder

    def capture(root, vote, epoch):
        rows = [dict(vote_account=vote, epoch=epoch, stake_type=t, stake_amount=sol * SOL)
                for t, sol in (("foundation", 40_000), ("jpool", 10_000))]
        return {"sources": {"jpool": {"sha256": "c" * 64}}}, lambda key: json.dumps(rows).encode()
    monkeypatch.setattr(practical_sfdp, "read_capture", capture)
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        combined_example(web, root)
        vote = read_profile(root)["vote"]
        for path in folder(root, vote, "sfdp").glob("*.json"):
            path.unlink()
        epochs = {r["epoch"]: r for r in json.loads(web.get("/download?kind=capital"))["epochs"]}
        assert epochs[801]["sfdp"]["dependent_active_lamports"] is None
        web.post("/stake", "p-provider-selection", dict(Native="yes", JPool="yes", direct="yes", pool_matching="yes",
                                                        sfdp="yes", estimate_stake_gaps="yes"))
        epochs = {r["epoch"]: r for r in json.loads(web.get("/download?kind=capital"))["epochs"]}
        # 800 is the 100% / 100,000 SOL cap period. 60,000 SOL outside the Foundation gives a 60,000 SOL target;
        # removing the 16,000 SOL selected leaves 44,000, so 16,000 is marginal. 800 has no earlier allocation.
        assert epochs[800]["sfdp"]["dependent_target_lamports"] == 16_000 * SOL
        assert epochs[800]["sfdp"]["dependent_active_lamports"] is None
        # 801 uses 800 at the period start: 40,000 × 16,000 / 60,000 = 10,666.666666667 SOL.
        late = epochs[801]
        assert late["sfdp_input"]["active_target_epoch"] == 800 and late["sfdp"]["estimated"]
        assert late["sfdp"]["dependent_active_lamports"] == 10_666_666_666_667
        assert late["combined_active_lamports"] == 16_000 * SOL + 10_666_666_666_667
        page = web.get("/stake?epoch=801")
        assert "Your SFDP matching" in page.decode() and b'title="10,666.666666667">10,666.67</span> SOL' in page
        # Foundation 40,000; the epoch-800 target was 60,000 and 44,000 without the selected stake.
        assert 'status-estimated">Estimated</span>' in page.decode()
        for line in ("Foundation stake on this validator: 40,000.00 SOL",
                     "Matching target (epoch 800): 60,000.00 SOL", "Target without your stake: 44,000.00 SOL"):
            assert line in page.decode()
        assert "Residual, kept either way" not in page.decode()
        adjusted, = exported(web, "monthly&mode=E")
        assert "SFDP matching estimated from the saved JPool breakdown" in adjusted["warnings"]
