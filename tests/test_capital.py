"""Financial controls through the authenticated personal stake forms and ordinary exports."""
import json
from decimal import Decimal as D
from threading import Event
from unittest.mock import patch
from urllib.parse import urlsplit

from tests.public_accounts import MARKET, OBLIGATION, OLD_WALLET, VSOL, WALLET, WSOL
from tests.server import local_server
from tests.test_dashboard import exported, finish_job, synthetic_example, post_and_finish
from tests.test_kamino_sources import fake, response_data
from validator_ledger import practical_capital as capital
from validator_ledger import practical_kamino_positions, practical_kamino_sources
from validator_ledger import practical_statement
from validator_ledger.allocation import utc
from validator_ledger.dashboard_profile import VOTES

PAGE = "/stake?view=capital"


def test_discovery_keeps_stake_and_kamino_views_available(tmp_path, monkeypatch):
    started, release = Event(), Event()

    def discover(*_):
        started.set()
        assert release.wait(5)
        return {"coverage": "Synthetic discovery result"}

    with local_server(tmp_path / "home") as web:
        root = tmp_path / "synthetic"
        demo(web, root)
        monkeypatch.setattr(practical_kamino_positions, "discover_positions", discover)
        web.post("/settings", "p-wallet-refresh")
        try:
            assert started.wait(5)
            assert b"Monthly effect of selected stake" in web.get("/stake")
            page = web.get(PAGE)
            assert b'data-retrieval=' in page and b"Latest cumulative Kamino PnL" in page
            assert b"data-discover-on-open" not in page
        finally:
            release.set()
        finish_job(web, root)


def demo(web, root):
    synthetic_example(web, root)
    post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Pilot wallet", start_date="2025-01-01",
             ownership_declaration="Synthetic inclusion only"))
    selection = dict(wallet=WALLET, market=MARKET, obligation=OBLIGATION, provider="Vault", allocation_pct="50",
                     start_date="2025-02-01", end_date="2025-03-01", evidence="Synthetic directed vSOL collateral")
    post_and_finish(web, PAGE, "p-capital-position", selection)
    post_and_finish(web, PAGE, "p-capital-position", selection)
    post_and_finish(web, PAGE, "p-capital-settings", dict(valuation="oracle", enabled="yes"))
    web.post(PAGE, "p-capital-override", dict(obligation=OBLIGATION, start_date="2025-02-01", end_date="2025-03-01",
             pnl_sol="-30", pnl_usd="-5000", evidence="Synthetic reviewed historical interval loss"))
    web.post(PAGE, "p-capital-cost", dict(month="2025-02", avoidable_expenses_usd="100",
             evidence="USD 100 of existing invoices attributable to selected personal stake"))


def test_capital_control_and_counterfactual(tmp_path):
    with local_server(tmp_path / "home") as web:
        demo(web, tmp_path / "synthetic")
        original = web.get("/download?kind=monthly")
        for period in ("monthly", "annual"):
            row, = exported(web, period + "&performance=1")
            # 90 SOL net at $100, less $1,000 booked invoices and $500 imputed labor.
            # Remove $2,000 validator earnings, avoid $100 costs, and retain no position P&L in the comparison.
            for k, expected in dict(operating_surplus_usd=8000, economic_profit_usd=7500,
                    pnl_sol=-30, allocated_pnl_sol=-15, allocated_pnl_usd=-2500, combined_return_usd=5000,
                    without_capital_return_usd=5600, capital_contribution_usd=-600, attributable_revenue_usd=2000,
                    attributable_revenue_sol=20, direct_active_sol=20000, operating_surplus_sol=80,
                    economic_profit_sol=75, combined_return_sol=60).items():
                assert D(row[k]) == expected, k
            assert D(row["gross_usd"]) == 10000 and row["position_equity_usd"] == ""
        assert b"After Kamino" in web.get(PAGE)
        assert b'Validator return with Kamino' in web.get("/monthly?view=results")
        assert b"Personal capital performance" in web.get("/download?kind=print&performance=1")
        private = json.loads(web.get("/download?kind=capital"))["capital_performance"]
        assert len(private["positions"]) == 1 and len(private["periods"]) == 1
        assert private["periods"][0]["manual"]["evidence_digest"]
        assert b"Synthetic reviewed" not in web.get("/download?kind=monthly&performance=1")
        post_and_finish(web, PAGE, "p-capital-settings", dict(valuation="stake", enabled="yes"))
        assert exported(web, "monthly&performance=1")[0]["allocated_pnl_usd"] == ""
        post_and_finish(web, PAGE, "p-capital-position", dict(wallet=WALLET, market=MARKET, obligation=OBLIGATION,
                 provider="Vault", allocation_pct="0", start_date="2025-02-01", end_date="2025-03-01",
                 evidence="No validator-related investment share in this interval"))
        row, = exported(web, "monthly&performance=1")
        assert row["pnl_usd"] == "" and D(row["allocated_pnl_usd"]) == 0
        post_and_finish(web, PAGE, "p-capital-settings", dict(valuation="oracle"))
        assert web.get("/download?kind=monthly") == original
        assert "capital_performance" not in json.loads(web.get("/download?kind=capital"))


def test_the_kamino_section_shows_only_in_the_recorded_view(tmp_path):
    from tests.test_dashboard import show_without_stake
    with local_server(tmp_path / "home") as web:
        demo(web, tmp_path / "synthetic")
        section = b"<summary>Validator return with Kamino"
        assert section in web.get("/monthly")
        # The Kamino comparison is drawn from recorded results, so the stake-adjusted view leaves it out.
        show_without_stake(web)
        adjusted = web.get("/monthly")
        assert b"Showing results without your stake and matching." in adjusted
        assert section not in adjusted
        show_without_stake(web, False)
        assert section in web.get("/monthly")


def test_kamino_section_values_every_month_and_history_skips_the_statement(tmp_path):
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic", last_month="2025-03")
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Pilot wallet", start_date="2025-01-01",
                 ownership_declaration="Synthetic inclusion only"))
        post_and_finish(web, PAGE, "p-capital-position", dict(wallet=WALLET, market=MARKET, obligation=OBLIGATION, provider="Vault"))
        post_and_finish(web, PAGE, "p-capital-settings", dict(valuation="oracle", enabled="yes"))
        with patch.object(capital, "_position_slices", wraps=capital._position_slices) as slices:
            page = web.get("/monthly?month=2025-02")
            assert b"<summary>Validator return with Kamino" in page
            # The section covers each month of the period, whichever month is open.
            assert [call.args[4].strftime("%Y-%m-%d") for call in slices.call_args_list] == ["2025-02-01", "2025-03-01"]
        with patch.object(practical_statement, "revenue", side_effect=AssertionError("Unneeded revenue evidence")):
            page = web.get(PAGE + "&history=" + OBLIGATION)
            assert b"<h1>Kamino position history</h1>" in page
            assert b'class="parent-page" href="/stake?view=capital#included-positions"' in page


def test_rollup_separates_flows_stocks_and_mean_stake():
    row = dict.fromkeys((*capital.BALANCES, *capital.FLOWS, *capital.STAKE, "operating_surplus_usd", "economic_profit_usd"), D(100))
    jan = dict(row, days=31, capital_coverage="covered")
    feb = dict(row, days=28, capital_coverage="covered", pnl_usd=D(-30), gross_usd=D(240), direct_active_sol=D(41))
    out = capital.rollup([jan, feb])
    assert out["pnl_usd"] == 70 and out["gross_usd"] == 240
    assert out["direct_active_sol"] == 72
    assert capital.rollup([jan, dict(feb, pnl_usd=None)])["pnl_usd"] is None


def test_sol_conversion_uses_historical_fixings_and_preserves_missing_returns():
    actual = dict(net=10_000_000_000, known_expenses_usd=D(100), missing_expenses=[], labor_value_usd=D(25))
    history = dict(epochs=[dict(epoch_price=dict(time="2025-03-01T04:00:00Z", price="150"),
                                daily_prices={"2025-02-25": "40", "2025-02-28": "50"})])
    fixings = capital._month_fixings(history)
    assert fixings["2025-02"]["date"] == "2025-02-28"
    # 10 native SOL less $100 / 50 and $25 / 50, then a 3 SOL position loss.
    result = capital._validator_returns_sol(actual, fixings["2025-02"], D(-3))
    assert (result["operating_surplus_sol"], result["economic_profit_sol"], result["combined_return_sol"]) == (
        8, D("7.5"), D("4.5"))
    assert capital._validator_returns_sol(actual, None, D(-3))["combined_return_sol"] is None
    assert capital._validator_returns_sol(actual, fixings["2025-02"], None)["combined_return_sol"] is None


def test_fetched_cashflows_and_dated_allocations_through_reports(tmp_path, monkeypatch):
    docs = response_data()
    history, metrics = [], []
    for when, kind, sol, usd, principal in (
            ("2025-01-31T23:45:00Z", "mark-to-market", -5, -30, 200),
            ("2025-02-10T10:00:00Z", "deposit", -5, -30, 400),
            ("2025-02-14T23:45:00Z", "mark-to-market", -4, -10, 400),
            ("2025-02-28T23:45:00Z", "mark-to-market", 0, -50, 400)):
        history.append(dict(timestamp=int(utc(when).timestamp() * 1000), type=kind, pnl=dict(sol=sol, usd=usd),
                            investment=dict(sol=principal, usd=100*principal),
                            positionValue=dict(sol=principal+sol, usd=100*principal+usd)))
        metrics.append(dict(docs["metrics/history"]["history"][0], timestamp=when))
    docs["metrics/history"]["history"] = metrics
    docs["pnl/history"]["history"] = history
    calls = []
    monkeypatch.setattr(practical_kamino_sources, "_read", fake(docs, calls))
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "synthetic"
        demo(web, root)
        p = dict(wallet=WALLET, market=MARKET, obligation=OBLIGATION, provider="Vault", evidence="Synthetic split")
        for start, end, share in (("2025-02-01", "2025-02-15", "100"), ("2025-02-15", "2025-03-01", "25")):
            post_and_finish(web, PAGE, "p-capital-position", dict(p, start_date=start, end_date=end, allocation_pct=share))
        assert [route for route, params in calls] == ["pnl", "pnl/history", "metrics/history"]
        row, = exported(web, "annual&performance=1")
        # USD gains 20 and loses 40. SOL gains 1 and 4. Only the second interval is quarter-weighted.
        assert D(row["pnl_usd"]) == -20 and D(row["allocated_pnl_usd"]) == 10
        assert D(row["pnl_sol"]) == 5 and D(row["allocated_pnl_sol"]) == 2
        assert D(row["combined_return_usd"]) == 7510 and D(row["capital_contribution_usd"]) == 1910
        assert D(row["position_invested_usd"]) == 40000 and D(row["position_equity_usd"]) == 39950
        assert row["capital_valuation"] == "Market prices"
        private = json.loads(web.get("/download?kind=capital"))["capital_performance"]
        first, second = private["periods"]
        assert first["closing_mark"] == second["opening_mark"] and not second["manual_applied"]
        assert private["current"][OBLIGATION]["summary"]["pnl_usd"] == "401"
        page = web.get(PAGE)
        assert b'Monthly validator return and Kamino change in SOL' in page
        assert b"2025-02-14T23:45:00.000Z" in page


def test_include_discovered_position_loads_history_without_allocation_fields(tmp_path, monkeypatch):
    pair = dict(lendingMarket=MARKET, collateralReserve=VSOL, borrowReserve=WSOL, collateralMint=VSOL, debtMint=WSOL)
    test_routes = {
        "/markets/multiply-pairs": {"multiplyPairs": [pair]},
        f"/kamino-market/{MARKET}/users/{WALLET}/obligations": [
            dict(obligationAddress=OBLIGATION, state=dict(owner=WALLET, lendingMarket=MARKET, tag=1,
                 deposits=[dict(depositReserve=VSOL, depositedAmount="100")],
                 borrows=[dict(borrowReserve=WSOL, borrowedAmountSf="100")]))],
        f"/v3/kamino-market/users/{WALLET}/transaction-history": {"transactions": []},
        f"/kamino-market/{MARKET}/users/{OLD_WALLET}/obligations": [],
        f"/v3/kamino-market/users/{OLD_WALLET}/transaction-history": {"transactions": []},
    }
    discovery_calls = []

    def discover(url):
        path = urlsplit(url).path
        discovery_calls.append(path)
        return 200, json.dumps(test_routes[path]).encode()

    docs, calls = response_data(), []
    docs["pnl"]["sol"] = "-79"
    mark = docs["pnl/history"]["history"][0]
    docs["pnl/history"]["history"] = [
        dict(mark, timestamp=int(utc(when).timestamp() * 1000), type=event, pnl=dict(sol=sol, usd="0"))
        for when, event, sol in (
            ("2024-12-20T00:00:00Z", "create", "0"), ("2025-01-31T23:45:00Z", "mark-to-market", "-120"),
            ("2025-02-28T23:45:00Z", "mark-to-market", "-79"),
        )
    ] + [mark]
    monkeypatch.setattr(practical_kamino_positions, "_read", discover)
    monkeypatch.setattr(practical_kamino_sources, "_read", fake(docs, calls))
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "synthetic"
        vote = VOTES["public-kurash"]
        synthetic_example(web, root)
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Pilot wallet", start_date="2025-01-01",
                 end_date="2025-06-01", ownership_declaration="Synthetic inclusion only"))
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=OLD_WALLET, label="Second wallet", start_date="2025-01-01",
                 ownership_declaration="Synthetic empty wallet"))
        assert all(path in discovery_calls for path in test_routes)
        assert practical_kamino_positions.positions(root, vote) == []
        assert calls == []
        discovered = web.get(PAGE)
        assert b"Include &amp; load history" in discovered and b"/retrieval-progress.js" not in discovered
        request_count = len(discovery_calls)
        web.get(PAGE)
        assert len(discovery_calls) == request_count
        post_and_finish(web, "/settings", "p-wallet-refresh")
        assert len(discovery_calls) == 2 * request_count
        web.post(PAGE, "p-capital-include")
        finish_job(web, root)
        p, = practical_kamino_positions.positions(root, vote)
        a, = p["allocations"]
        assert (a["start_date"], a["end_date"], a["allocation_pct"]) == ("2025-01-01", "2025-06-01", "100")
        assert a["discovery_evidence"]
        assert [route for route, _ in calls] == ["pnl", "pnl/history", "metrics/history"]
        assert all("start" not in params and "end" not in params for _, params in calls)
        page = web.get(PAGE)
        assert b"Latest cumulative Kamino PnL" in page and b'<span class="pnl-loss">-79.00</span> SOL' in page
        assert b"Kamino change" in page and b'<span class="pnl-gain">+41.00</span>' in page
        assert b"Closing exposure USD" not in page
        history_page = web.get(PAGE + "&history=" + OBLIGATION)
        assert b"PnL observations from 2024-12-20 through 2025-07-20 (UTC)" in history_page
        assert b"2024-12-20T00:00:00.000Z" in history_page and b"2025-07-20T00:00:00.000Z" in history_page
        assert b"Include &amp; load history" not in web.get(PAGE)
        edit = PAGE + "&candidate=" + OBLIGATION + "&from=2025-01-01"
        post_and_finish(web, edit, "p-capital-position", dict(wallet=WALLET, market=MARKET, obligation=OBLIGATION,
                 provider="Vault", allocation_pct="25", start_date="2025-02-01"))
        p, = practical_kamino_positions.positions(root, vote)
        a, = p["allocations"]
        assert (a["start_date"], a["end_date"], a["allocation_pct"]) == ("2025-02-01", "2025-06-01", "25")


def test_refused_kamino_saves_return_to_their_forms_and_change_nothing(tmp_path):
    from urllib.parse import urlencode
    from tests.server import Forms
    from tests.test_forms import GENERIC, form_markup, stored
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "synthetic"
        demo(web, root)
        before = stored(root)
        cost = web.post(PAGE, "p-capital-cost", dict(month="2024-12", avoidable_expenses_usd="12",
                        evidence="Kept cost basis"), expected=400).decode()
        again = form_markup(cost, "p-capital-cost")
        assert "Select a reporting month" in again and 'value="Kept cost basis"' in again and 'value="12"' in again
        override = web.post(PAGE, "p-capital-override", dict(obligation="not an obligation", start_date="2025-02-01",
                            end_date="2025-03-01", pnl_sol="1", evidence="Kept override basis"), expected=400).decode()
        again = form_markup(override, "p-capital-override")
        assert "Choose a selected obligation" in again and 'value="Kept override basis"' in again
        # No discovered position is offered, so a forged include request has no form to return to. It carries the
        # stamp of the position form, which guards the same record, so it reaches the include check itself.
        forged = dict(Forms(web.get(PAGE)).actions["p-capital-position"], action="p-capital-include", obligation="not an obligation")
        status, body = web.request("POST", "/action", urlencode(forged),
                                   {"Content-Type": "application/x-www-form-urlencoded",
                                    "Origin": "http://127.0.0.1:" + str(web.server.server_port)})
        assert status == 400 and GENERIC.encode() in body and b"not an obligation" not in body
        assert stored(root) == before
        web.post(PAGE, "p-capital-cost", dict(month="2025-02", avoidable_expenses_usd="100", evidence="Corrected basis"))
        assert stored(root) != before
