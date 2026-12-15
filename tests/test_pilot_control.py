"""Three months, four uneven epochs and a year boundary, checked against independent arithmetic."""
import json
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from tests.public_accounts import WALLET, OLD_WALLET
from tests.server import local_server
from tests.test_dashboard import exported, finish_job, post_and_finish
from unittest.mock import patch
from validator_ledger import practical_revenue, practical_sfdp
from validator_ledger.dashboard_profile import VOTES
from validator_ledger.valuation import Rates

SOL = 10**9
# epoch: (start day, days, inflation, MEV, leader, vote cost, validator stake, USD price,
#         native direct, JPool direct, JPool matching, Foundation stake)
EPOCHS = {
    800: ("2024-12-01", 20, 60, 20, 20, 10, 100_000, 100, 10_000, 4_000, 2_000, 40_000),
    801: ("2024-12-21", 20, 70, 25, 15, 11, 110_000, 120, 12_000, 4_000, 2_000, 44_000),
    802: ("2025-01-10", 22, 66, 30, 24, 12, 120_000, 150, 12_000, 4_000, 3_000, 48_000),
    803: ("2025-02-01", 28, 80, 10, 30, 9, 125_000, 80, 15_000, 4_000, 3_000, 50_000),
}
END = "2025-03-01"
# month: (mainnet, testnet, RPC, other, management invoice or None for the 20% estimate, hours, basis).
# Weekly hours count as hours × 52 working weeks / 12.
MONTHS = {
    "2024-12": (500, 200, 75, 25, 200, 10, "monthly"),
    "2025-01": (520, 200, 80, 0, None, 3, "weekly"),
    "2025-02": (480, 150, 60, 40, 0, 8, "monthly"),
}
RATE = 50


def sources(*args):
    epochs, boundaries, prices = {}, {}, {}
    for epoch, (start, days, inflation, jito, leader, vote, stake, price, *_) in EPOCHS.items():
        numbers = dict(inflation=inflation, jito=jito, leader=leader, vote_cost=vote, subsidy=0, shared=0, active_stake=stake)
        epochs[epoch] = dict(ref="Synthetic pilot control", observations={
            k: dict(source="Synthetic financial fixture", field=k, status="provider-reported", lamports=n * SOL,
                    evidence=["Synthetic pilot control"]) for k, n in numbers.items()})
        boundaries[epoch] = (start + "T00:00:00Z", "Synthetic boundary")
        prices[epoch] = dict(price=str(price), time=start + "T12:00:00Z", evidence="Synthetic USD fixing")
    boundaries[max(EPOCHS) + 1] = (END + "T00:00:00Z", "Synthetic boundary")
    return epochs, boundaries, [], prices, {}, {}, [], Rates({}, {}, {}), {}


def build(web, root, monkeypatch):
    def capture(root, vote, epoch):
        rows = [dict(vote_account=vote, epoch=epoch, stake_type=t, stake_amount=sol * SOL)
                for t, sol in (("foundation", EPOCHS[epoch][11]), ("jpool", 16_000))]
        return {"sources": {"jpool": {"sha256": "d" * 64}}}, lambda key: json.dumps(rows).encode()
    monkeypatch.setattr(practical_sfdp, "read_capture", capture)
    with patch.object(practical_revenue, "capture_history", return_value=[]), \
            patch.object(practical_revenue, "source_data", sources):
        web.post("/setup", "practical-create", dict(name="Synthetic pilot control", directory=str(root),
                 vote=VOTES["public-kurash"], start_month="2024-12", end_month="2025-02"))
        finish_job(web, root)
    for month, (mainnet, testnet, rpc, other, invoice, hours, basis) in MONTHS.items():
        web.post("/monthly?month=" + month, "p-month", dict(
            mainnet_usd=str(mainnet), testnet_usd=str(testnet), rpc_software_usd=str(rpc), other_usd=str(other),
            management_usd="" if invoice is None else str(invoice), management_estimate_pct="20",
            workload_basis=basis, **{basis + "_hours": str(hours)}, compensation_basis="hourly", hourly_usd=str(RATE),
            evidence="Synthetic invoices", labor_evidence="Synthetic operator estimate"))
    for address, label in ((WALLET, "Synthetic wallet A"), (OLD_WALLET, "Synthetic wallet B")):
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=address, label=label, start_date="2024-11-01",
                        ownership_declaration="Synthetic inclusion for arithmetic only"))
    for epoch, row in EPOCHS.items():
        native, jpool, matching = row[8:11]
        base = dict(epoch=str(epoch), coverage="historical record", evidence="Synthetic historical record")
        web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider="Native", wallet=WALLET, position_ids=f"native-{epoch}",
                 exposure=str(native), direct_active=str(native), matching_active="0", matching_target="0", pool_total=""))
        web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider="JPool", wallet=OLD_WALLET, position_ids=f"jsol-{epoch}",
                 exposure=str(jpool), direct_active=str(jpool), matching_active=str(matching),
                 matching_target=str(matching), pool_total="16000"))
        web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider="Native", wallet=OLD_WALLET, coverage="confirmed absent"))
        web.post("/stake?view=epochs", "p-provider-observation", dict(base, provider="JPool", wallet=WALLET, coverage="confirmed absent"))
    web.post("/stake", "p-provider-selection", dict(Native="yes", JPool="yes", direct="yes", pool_matching="yes",
                                                    sfdp="yes", estimate_stake_gaps="yes"))


def expected(mode):
    """Monthly figures from the tables above with exact fractions. No application code is used."""
    def days_in(month, start, days):
        year, mon = map(int, month.split("-"))
        first = date(year, mon, 1)
        nxt = date(year + mon // 12, mon % 12 + 1, 1)
        begin = date.fromisoformat(start)
        return max(0, (min(nxt, begin + timedelta(days)) - max(first, begin)).days)

    removed, targets = {}, {}
    for epoch, (_, _, _, _, _, _, stake, _, native, jpool, matching, foundation) in EPOCHS.items():
        amount = Fraction(native + jpool) + (matching if mode in "CE" else 0)
        # Epochs 800–803 fall in the published 100% / 100,000 SOL matching period.
        outside = stake - foundation
        targets[epoch] = (min(100_000, outside), min(100_000, outside) - min(100_000, outside - amount))
        if mode == "E":
            # Allocation two epochs earlier, or the previous epoch at the period start. None for the first epoch.
            lag = epoch - 2 if epoch - 2 in targets else epoch - 1
            if lag in targets:
                target, marginal = targets[lag]
                amount += Fraction(min(foundation, target) * marginal, target)
        removed[epoch] = Fraction(0) if mode == "A" else amount
    result = {}
    for month, (mainnet, testnet, rpc, other, invoice, hours, basis) in MONTHS.items():
        weekly = basis == "weekly"
        gross = cost = gross_usd = net_usd = recorded_gross_usd = Fraction(0)
        for epoch, (start, days, inflation, jito, leader, vote, stake, price, *_) in EPOCHS.items():
            share = Fraction(days_in(month, start, days), days)
            earned = (inflation + jito + leader) * share
            kept = earned * (1 - removed[epoch] / stake)
            gross += kept
            cost += vote * share
            gross_usd += kept * price
            net_usd += (kept - vote * share) * price
            recorded_gross_usd += earned * price
        # The fallback fee is 20% of recorded gross revenue in every view. An invoice replaces it, even at zero.
        management = recorded_gross_usd / 5 if invoice is None else Fraction(invoice)
        expenses = mainnet + testnet + rpc + other + management
        labor_hours = Fraction(hours * 52, 12) if weekly else Fraction(hours)
        surplus = net_usd - expenses
        result[month] = dict(gross_sol=gross, network_cost_sol=cost, net_sol=gross - cost, gross_usd=gross_usd,
                             net_usd=net_usd, management_cost_usd=management, known_expenses_usd=expenses,
                             operating_surplus_usd=surplus, labor_value_usd=labor_hours * RATE,
                             economic_profit_usd=surplus - labor_hours * RATE)
    return result


def close(actual, wanted):
    # Each stream is rounded to a lamport before it is summed and priced.
    return abs(Fraction(Decimal(actual)) - wanted) <= Fraction(1, 10**6)


def test_monthly_and_annual_results_match_independent_arithmetic(tmp_path, monkeypatch):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "synthetic", monkeypatch)
        scenarios = {(r["mode"], r["month"]): r for r in exported(web, "scenarios")}
        for mode in "ABCE":
            wanted = expected(mode)
            monthly = {r["month"]: r for r in exported(web, "monthly&mode=" + mode)}
            assert list(monthly) == list(MONTHS)
            for month, figures in wanted.items():
                for key, value in figures.items():
                    assert close(monthly[month][key], value), (mode, month, key, monthly[month][key], float(value))
                    assert scenarios[mode, month][key] == monthly[month][key]
            annual = {r["month"]: r for r in exported(web, "annual&mode=" + mode)}
            assert list(annual) == ["2024", "2025"]
            for year, row in annual.items():
                for key in next(iter(wanted.values())):
                    total = sum(figures[key] for month, figures in wanted.items() if month.startswith(year))
                    assert close(row[key], total), (mode, year, key, row[key], float(total))
        # Hand-checked anchors for the recorded view: December, and 2025 at 24,108 surplus less 13 + 8 hours at USD 50.
        december = exported(web, "monthly")[0]
        assert (december["gross_sol"], december["net_usd"], december["economic_profit_usd"]) == ("160.500000000", "15534", "14034")
        assert exported(web, "annual")[1]["economic_profit_usd"] == "23058"
        # The first epoch has no earlier allocation, so its SFDP matching is left out and named.
        all_stake = {r["month"]: r for r in exported(web, "monthly&mode=E")}
        assert "Missing coverage includes SFDP matching" in all_stake["2024-12"]["gaps"]
        assert "Missing coverage" not in all_stake["2025-01"]["gaps"] + all_stake["2025-02"]["gaps"]
        # The printed statement lists months. The overview totals the period: 14,034 + 15,308 + 7,750.
        assert b"+15,308.00" in web.get("/download?kind=print")
        overview = web.get("/overview")
        assert b"+37,092.00" in overview and b"+23,058.00" in overview and b"45,960.00" in overview
