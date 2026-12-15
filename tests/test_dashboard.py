"""Public replay and an independent 100-SOL control through authenticated dashboard forms."""
import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from unittest.mock import patch

import pytest

from tests.server import Forms, local_server
from validator_ledger import allocation, evidence, practical_capital_dashboard, practical_revenue
from validator_ledger.dashboard_profile import read_profile, write_profile
from validator_ledger.dashboard_profile import VOTES
from validator_ledger.valuation import Rates


SOL = 10**9
MONTH = "2025-02"
HISTORICAL_REVIEW = "/reports?detail=historical"
MONTHLY_EDIT = "/monthly?month=" + MONTH
MONTHLY_RESULTS = "/monthly?view=results"
EARNED_REVENUE = "/monthly?view=revenue"
SCENARIOS = "/stake?view=scenarios"


def show_without_stake(web, on=True):
    """Turn the without-stake results on or off where the setting lives, on Your stake → Scenarios."""
    web.post(SCENARIOS, "p-financial-view", {"estimate": "yes"} if on else {})


def earned_section(web):
    """The Earned revenue section of the Monthly ledger."""
    return web.get(EARNED_REVENUE).split(b'<details id="earned-revenue"')[1].split(b"</details>")[0]


def exported(web, kind):
    return list(csv.DictReader(io.StringIO(web.get("/download?kind=" + kind).decode())))


def finish_job(web, root):
    worker = web.server.app.worker
    worker.join(60)
    assert not worker.is_alive()
    assert read_profile(root)["job"]["state"] == "Complete"


def post_and_finish(web, url, action, changes=None):
    app = web.server.app
    before = app.worker
    web.post(url, action, changes)
    if app.worker is not before:
        finish_job(web, app.root)


def test_first_retrieval_replaces_empty_views_and_reports_live_work(tmp_path, monkeypatch):
    root = tmp_path / "new"
    started, count_known, advanced, finish = (Event() for _ in range(4))

    def capture(*args, on_progress, **kwargs):
        on_progress("Looking up the first epoch in the reporting period")
        started.set()
        assert count_known.wait(20)
        on_progress("Checking Trillium rewards for epoch 800", 3, 10)
        advanced.set()
        assert finish.wait(20)
        return []

    monkeypatch.setattr(practical_revenue, "capture_history", capture)
    monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)
    with local_server(tmp_path / "home") as web:
        web.post("/setup", "practical-create", dict(name="Public progress control", directory=str(root),
                 vote=VOTES["public-kurash"], start_month=MONTH, end_month=MONTH))
        try:
            assert started.wait(5)
            job_id = read_profile(root)["job"]["id"]
            status = "/retrieval-status?job=" + job_id
            for path in ("/overview", "/stake", "/reports", "/monthly", "/stake?view=scenarios", "/settings"):
                page = web.get(path)
                assert b"Fetching historical revenue" in page and b"retrieval-progress.js" in page
                assert b'<progress id="retrieval-meter" aria-label="Fetch progress"></progress>' in page
                assert b"<table" not in page and b"/download?" not in page and b"<form" not in page
            assert web.request("GET", status, headers={"Authorization": ""})[0] == 401
            assert json.loads(web.get(status))["total"] is None
            assert json.loads(web.get("/retrieval-status?job=earlier")) == {"state": "Finished"}
            count_known.set()
            assert advanced.wait(5)
            snapshot = json.loads(web.get(status))
            assert (snapshot["completed"], snapshot["total"], snapshot["message"]) == (3, 10, "Checking Trillium rewards for epoch 800")
            assert b'max="10" value="3"' in web.get("/stake")
        finally:
            count_known.set()
            finish.set()
        finish_job(web, root)
        assert json.loads(web.get(status))["state"] == "Finished"
        result = web.get("/overview?retrieval=" + job_id)
        assert b"Historical revenue updated." in result and b"Monthly PnL" in result
        assert b"retrieval-progress.js" not in result


def test_reporting_period_rejects_an_open_utc_month_before_starting_retrieval(tmp_path, monkeypatch):
    class DecemberClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 6, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(allocation, "datetime", DecemberClock)
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        saved = read_profile(root)
        worker = web.server.app.worker
        rejection = web.post("/settings", "p-period", dict(name=saved["name"], start_month=MONTH, end_month="2026-12"),
                             expected=400)
        assert b"November 2026 is the latest completed month" in rejection
        assert read_profile(root) == saved
        assert web.server.app.worker is worker
        settings = web.get("/settings")
        assert re.search(rb'name="end_month"[^>]*max="2026-11"', settings)
        assert b"November 2026 is the latest completed month" in settings
        assert b"Monthly PnL" in web.get("/overview")

        # A previous version saved the open month before the worker failed.
        saved["end_month"] = "2026-12"
        saved["job"].update(state="Failed", message="Retrieval stopped. Last step: Preparing the reporting period.")
        write_profile(root, saved)
        overview = web.get("/overview")
        assert b"November 2026 is the latest completed month" in overview
        assert b'href="/settings#period">Edit reporting period' in overview
        assert b"Preparing the reporting period" not in overview
        stale_settings = web.get("/settings")
        assert b'role="alert" id="completed-month-note"' in stale_settings
        assert stale_settings.count(b"November 2026 is the latest completed month") == 1
        assert b"November 2026 is the latest completed month" in web.post("/settings", "p-retrieve", expected=400)
        assert web.server.app.worker is worker

        started, finish = Event(), Event()

        def capture(_, vote, first, last, *, on_progress, **kwargs):
            assert (first, last) == (MONTH, "2026-11")
            on_progress("Looking up the last epoch in the reporting period")
            started.set()
            assert finish.wait(20)
            return []

        monkeypatch.setattr(practical_revenue, "capture_history", capture)
        monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)
        monkeypatch.setattr(practical_capital_dashboard, "capture_personal_sources", lambda *args, **kwargs: "")
        web.post("/settings", "p-period", dict(name=saved["name"], start_month=MONTH, end_month="2026-11"))
        try:
            assert started.wait(5)
            progress = web.get("/overview")
            assert b'id="retrieval-meter"' in progress
            assert b"Looking up the last epoch in the reporting period" in progress
            earned = web.get(EARNED_REVENUE)
            assert b'id="retrieval-meter"' in earned
            # The page itself stays in place during a fetch, from the last saved statement.
            assert b'id="months"' in earned and b'id="earned-revenue"' in earned
        finally:
            finish.set()
        finish_job(web, root)
        assert read_profile(root)["end_month"] == "2026-11"



def test_stake_progress_counts_attempts_and_discloses_gaps(tmp_path, monkeypatch):
    from tests.test_multi_stake import two_epochs
    from validator_ledger import practical_stake
    root = tmp_path / "public"
    waiting, finish = Event(), Event()
    checked = []
    index_calls = []
    index_data = object()

    def vault_index(root, vote):
        index_calls.append(vote)
        return index_data

    def capture(root, vote, epoch, day, *, index, on_progress, start_day):
        assert index is index_data
        checked.append(epoch)
        if len(checked) == 1:
            raise ValueError("Synthetic unavailable epoch")
        if len(checked) == 2:
            on_progress("Reading Vault vSOL holdings")
            waiting.set()
            assert finish.wait(20)
        return {"issues": []}

    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root, source_data=two_epochs)
        monkeypatch.setattr(practical_revenue, "capture_history", lambda *args, **kwargs: [])
        monkeypatch.setattr(practical_revenue, "source_data", two_epochs)
        monkeypatch.setattr(practical_stake, "vault_index", vault_index)
        monkeypatch.setattr(practical_stake, "capture_vault", capture)
        web.post("/settings", "p-reingest")
        try:
            assert waiting.wait(5)
            task = read_profile(root)["job"]
            snapshot = json.loads(web.get("/retrieval-status?job=" + task["id"]))
            assert (snapshot["completed"], snapshot["total"], snapshot["gaps"]) == (1, 2, 1)
            page = web.get("/stake")
            assert b"1 of 2 epochs checked" in page and b"Reading Vault vSOL holdings" in page
            assert b"1 epoch with coverage gaps" in page
            assert b"Monthly effect of selected stake" in page
            assert b"Monthly PnL" in web.get("/overview")
        finally:
            finish.set()
        finish_job(web, root)
        outcome = web.get("/stake?retrieval=" + task["id"])
        assert b"Saved historical delegation records for 1 of 2 epochs. 1 epoch has coverage gaps." in outcome
        assert index_calls == [VOTES["public-kurash"]]
        records = web.get("/stake?view=epochs")
        assert b"Vault snapshots available for 0 of 2." in records
        assert b"Vault delegation by epoch (2)" in records
        def unavailable(*args, **kwargs):
            raise ValueError("Synthetic unavailable epoch")
        monkeypatch.setattr(practical_stake, "capture_vault", unavailable)
        post_and_finish(web, "/settings", "p-reingest")
        task = read_profile(root)["job"]
        assert "0 of 2 epochs" in task["message"]


def public_example(web, root):
    if not evidence.PUBLIC_ARCHIVE.is_dir():
        pytest.skip("needs the frozen public evidence archive")
    web.post("/setup", "practical-demo", {"directory": str(root)})
    finish_job(web, root)


def test_month_editor_opens_one_month_and_saves_only_that_month(tmp_path):
    with local_server(tmp_path / "home") as web:
        public_example(web, tmp_path / "public")
        post_and_finish(web, "/settings", "p-period", dict(name="Public month picker", start_month="2025-01", end_month=MONTH))
        assert "p-month" not in Forms(web.get("/monthly")).actions
        january = "/monthly?month=2025-01"
        web.post(january, "p-month", dict(mainnet_usd="25", workload_basis="weekly", weekly_hours="4",
                 compensation_basis="hourly", hourly_usd="60"))
        first_save = Forms(web.get(january)).actions["p-month"]
        assert web.server.app.apply(dict(first_save, mainnet_usd="30"), {}) == "/monthly?month=2025-01&saved=2025-01#month-2025-01"
        forms = Forms(web.get(january)).actions
        assert forms["p-month"]["month"] == "2025-01" and "p-financial-view" not in forms
        months = {r["month"]: r for r in exported(web, "inputs")}
        assert months["2025-01"]["mainnet_usd"] == "30"
        assert months["2025-01"]["weekly_hours"] == "4" and months["2025-01"]["hourly_usd"] == "60"
        assert months[MONTH]["mainnet_usd"] == "1000" and months[MONTH]["monthly_hours"] == "28"


def synthetic_sources(*args):
    numbers = dict(inflation=60, jito=20, leader=20, vote_cost=10, subsidy=0, shared=0, active_stake=100000)
    obs = {k: dict(source="Synthetic financial fixture", field=k, status="provider-reported",
                   lamports=n * SOL, evidence=["Synthetic 100-SOL ledger"]) for k, n in numbers.items()}
    epochs = {800: dict(observations=obs, ref="Synthetic 100-SOL ledger")}
    boundaries = {800: ("2025-02-01T00:00:00Z", "Synthetic boundary"),
                  801: ("2025-03-01T00:00:00Z", "Synthetic boundary")}
    prices = {800: dict(price="100", time="2025-02-28T00:00:00Z", evidence="Synthetic USD 100 fixing")}
    return epochs, boundaries, [], prices, {}, {}, [], Rates({}, {}, {}), {}


def synthetic_example(web, root, *, last_month=MONTH, source_data=synthetic_sources):
    with patch.object(practical_revenue, "capture_history", return_value=[]), \
            patch.object(practical_revenue, "source_data", source_data):
        web.post("/setup", "practical-create", dict(name="Synthetic dependency example", directory=str(root),
                 vote=VOTES["public-kurash"], start_month=MONTH, end_month=last_month))
        finish_job(web, root)
    web.post("/monthly?month=" + last_month, "p-month", dict(mainnet_usd="500", testnet_usd="200", management_usd="200",
             rpc_software_usd="75", other_usd="25", monthly_hours="10", workload_basis="monthly",
             compensation_basis="hourly", hourly_usd="50", management_estimate_pct="20",
             evidence="Synthetic invoice packet", labor_evidence="Synthetic operator estimate"))
    web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", pools="Vault=25000", validator_active="100000",
             direct_active="20000", personal_active="20000", bonus_active="4000",
             notes="Synthetic active stake tranches, including a separate dependent bonus."))
    web.post("/stake?view=scenarios", "p-pools", {"pools": "Vault"})


def test_stake_and_revenue_views_load_holdings_only_when_requested(tmp_path):
    from tests.public_accounts import WALLET
    from validator_ledger import practical_stake, practical_statement
    from validator_ledger.practical_stake_sources import folder, freeze, publish_bundle

    root = tmp_path / "synthetic"
    vote = VOTES["public-kurash"]
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Pilot wallet", start_date="2025-01-01",
                 ownership_declaration="Synthetic inclusion only"))
        raw = folder(root, vote, "raw")
        holdings = freeze(raw, f"wallet,balance\n{WALLET},52000000000\n".encode(), {})
        publish_bundle(root, vote, dict(vote=vote, epoch=800, day="2025-02-02", issues=[],
                                       sources={"holdings": holdings}))
        with patch.object(practical_stake, "holdings_balances", wraps=practical_stake.holdings_balances) as read:
            stake = web.get("/stake")
            assert b'href="/stake" aria-current="page" data-swap=".page">Summary' in stake
            assert b'View wallet holdings' in web.get("/stake?view=epochs")
            with patch.object(practical_statement, "stake_history", side_effect=AssertionError("Unneeded attribution")):
                capital = web.get("/stake?view=capital")
            assert b'href="/stake?view=capital" aria-current="page" data-swap=".page">Kamino<' in capital
            assert b"<h1>Your stake</h1>" in capital
            for on in (False, True):
                show_without_stake(web, on)
                for page in ("/overview", MONTHLY_RESULTS):
                    assert (b'class="view-line"' in web.get(page)) == on
            assert b"<summary>Earned revenue" in web.get(EARNED_REVENUE)
            assert b"Revenue scenarios" in web.get("/stake?view=scenarios")
            read.assert_not_called()
            evidence = web.get("/stake?holdings=1")
            assert b"<td>52.00</td>" in evidence
            assert read.call_count == 1
            private = json.loads(web.get("/download?kind=capital"))
            assert private["epochs"][0]["wallets"][0]["inclusive_vsol_base_units"] == 52_000_000_000
            assert read.call_count == 2


def test_settings_offer_a_separate_reingest_action(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        original = web.get("/download?kind=monthly")
        with patch.object(practical_revenue, "capture_history", return_value=[]) as revenue, \
                patch.object(practical_revenue, "source_data", synthetic_sources), \
                patch("validator_ledger.practical_capital_dashboard.capture_personal_sources", return_value="") as stake:
            assert b"Fetch new data" in web.get("/settings")
            assert b"Fetch the period again" in web.get("/settings")
            assert b"Your stake" in web.get("/stake?view=capital")
            revenue.assert_not_called()
            stake.assert_not_called()
            for action, force in (("p-retrieve", False), ("p-reingest", True)):
                web.post("/settings", action)
                finish_job(web, root)
                assert revenue.call_args.kwargs["reingest"] is force
                assert stake.call_args.kwargs["reingest"] is force
            assert web.get("/download?kind=monthly") == original


def test_dashboard_loads_only_the_requested_evidence_and_editors(tmp_path):
    from tests.public_accounts import WALLET
    from validator_ledger import practical_statement

    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        overview = web.get("/reports")
        advanced_actions = {"p-thresholds", "p-payer", "p-verify", "p-map", "p-stake"}
        assert advanced_actions.isdisjoint(Forms(web.get("/settings")).actions)
        assert b'<nav class="view-nav" aria-label="Report views">' in overview
        tabs = overview.split(b'<nav class="view-nav"', 1)[1].split(b"</nav>", 1)[0]
        assert re.findall(rb'href="([^"]+)"', tabs) == [b"/reports", b"/reports?view=sources", b"/reports?view=prices",
                                                          HISTORICAL_REVIEW.encode()]
        assert b'href="/reports" aria-current="page" data-swap=".page">Statements' in tabs
        assert b'id="statements"' in overview and b'id="basis"' in overview
        assert b'id="market-prices"' not in overview and b'id="source-differences"' not in overview
        assert b'/settings#assumption' not in web.get("/stake?view=epochs")
        assert f'href="{HISTORICAL_REVIEW}#assumption"'.encode() in web.get("/stake?view=epochs")
        assert b"Within one month" not in overview
        with patch.object(practical_statement, "statement", side_effect=AssertionError("Unneeded financial statement")):
            sources = web.get("/reports?view=sources")
            assert b'href="/reports?view=sources" aria-current="page" data-swap=".page">Source comparisons' in sources
            assert b'id="source-differences"' in sources and b'href="/reports?detail=epochs"' in sources
            assert b'id="statements"' not in sources and b'id="market-prices"' not in sources
            prices = web.get("/reports?view=prices")
            assert b'href="/reports?view=prices" aria-current="page" data-swap=".page">Market prices' in prices
            assert b'id="market-prices"' in prices and b'id="source-differences"' not in prices
            review = web.get(HISTORICAL_REVIEW)
            assert f'href="{HISTORICAL_REVIEW}" aria-current="page" data-swap=".page">Historical review'.encode() in review
            assert advanced_actions <= Forms(review).actions.keys()
            saved_stake = web.get(HISTORICAL_REVIEW + "&edit=800")
            assert b'<details open><summary>Historical stake overrides</summary><div id="assumption">' in saved_stake
            assert b'name="personal_active" type="number" value="20000' in saved_stake
            details = web.get("/reports?detail=epochs")
            assert b"<h1>Epoch evidence</h1>" in details
            assert b'class="parent-page" href="/reports?view=sources"' in details
            assert b"Within one month" in details and b"Inflation commission" in details
        with patch.object(practical_revenue, "capture_history", return_value=[]) as capture, \
                patch.object(practical_revenue, "source_data", synthetic_sources):
            post_and_finish(web, HISTORICAL_REVIEW, "p-verify", {"epoch": "800"})
            assert capture.call_args.kwargs["verify_epochs"] == (800,)
            job = read_profile(root)["job"]
            assert b"Historical revenue updated." in web.get(HISTORICAL_REVIEW + "&retrieval=" + job["id"])
        with patch.object(practical_statement, "revenue", side_effect=AssertionError("Unneeded revenue evidence")):
            assert "p-retrieve" in Forms(web.get("/settings")).actions
            post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Pilot wallet",
                     start_date="2025-01-01", ownership_declaration="Synthetic inclusion only"))
        assert b'Pilot wallet' in web.get("/stake?wallet=" + WALLET)


def test_monthly_profit_shows_fee_used_and_names_what_blocks_a_complete_result(tmp_path):
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic")
        web.post(MONTHLY_EDIT, "p-month", dict(management_usd="", rpc_software_usd=""))
        overview = web.get("/overview")
        # 100 SOL gross at USD 100, less 10 SOL of network charges and a 20% management fee.
        assert b'2,000.00<button type="button" class="table-info"' in overview
        assert b'aria-label="Estimated from gross revenue"' in overview
        assert b"<td>7,000.00</td>" in overview
        assert "After known costs only · 6,275.00 USD".encode() in overview
        assert b"Missing RPC and software" in overview and b"Needs operating result" in overview
        ledger = web.get(MONTHLY_RESULTS)
        assert b"<summary>Expense breakdown" in ledger and b"<summary>Earned revenue" in ledger
        assert "p-month" not in Forms(ledger).actions
        assert b"<th scope=\"col\">Management fee used" in ledger
        web.post(MONTHLY_EDIT, "p-month", dict(rpc_software_usd="0", monthly_hours=""))
        overview = web.get("/overview")
        assert b'<td><span class="pnl-gain">+6,275.00</span></td>' in overview and b"Needs operator time inputs" in overview
        web.post(MONTHLY_EDIT, "p-month", dict(monthly_hours="10"))
        assert b'<td><span class="pnl-gain">+5,775.00</span></td>' in web.get("/overview")
        web.post(MONTHLY_EDIT, "p-month", dict(management_usd="0"))
        overview = web.get("/overview")
        assert b'0.00<button type="button" class="table-info"' in overview
        assert b'aria-label="Invoice amount"' in overview
        assert b"<td>9,000.00</td>" in overview


def test_public_month_finance_controls_exports_and_stale_edits(tmp_path):
    root = tmp_path / "chorus"
    with local_server(tmp_path / "home") as web:
        assert web.request("GET", "/overview", headers={"Authorization": ""})[0] == 401
        public_example(web, root)
        initial = web.get("/download?kind=inputs")
        row, = exported(web, "inputs")
        assert row["monthly_hours"] == "28" and row["workload_basis"] == "monthly"
        assert row["compensation_basis"] == "central"
        initial_statement, = exported(web, "monthly")
        annual, = exported(web, "annual")
        # Documented commission totals are independently reproduced in the public February evidence.
        # 392.167769935 inflation + 643.853933249 MEV + 702.275850965 indexed leader revenue.
        assert Decimal(initial_statement["net_sol"]) == Decimal("1708.007942650")
        assert Decimal(initial_statement["operating_surplus_usd"]).quantize(Decimal(".01")) == Decimal("314402.57")
        assert Decimal(initial_statement["labor_value_usd"]).quantize(Decimal(".01")) == Decimal("2019.23")
        assert Decimal(initial_statement["economic_profit_usd"]).quantize(Decimal(".01")) == Decimal("312383.34")
        assert annual["economic_profit_usd"] == initial_statement["economic_profit_usd"]
        for page in ["/overview", MONTHLY_RESULTS, "/download?kind=print"]:
            assert b"312,383.34" in web.get(page)
        overview = web.get("/overview")
        assert b"Change reporting period, 2025-02" in overview
        assert b"Internal analysis" not in overview and b"class=\"local-status\"" not in overview
        assert b"sharing" in web.get("/reports").lower()
        assert b"Data quality" not in web.get("/overview")
        assert b"Assumptions and open items" in web.get("/reports")

        stale = Forms(web.get(MONTHLY_EDIT)).actions["p-month"]
        web.post(MONTHLY_EDIT, "p-month", dict(mainnet_usd="", evidence="Synthetic local reference"))
        with_blank, = exported(web, "monthly")
        assert with_blank["operating_surplus_usd"] == with_blank["economic_profit_usd"] == ""
        web.post(MONTHLY_EDIT, "p-month", dict(stale, mainnet_usd="12345"), expected=400)
        web.post(MONTHLY_EDIT, "p-month", dict(mainnet_usd="0", management_estimate_pct="20"))
        with_zero, = exported(web, "monthly")
        assert Decimal(with_zero["economic_profit_usd"]) - Decimal(initial_statement["economic_profit_usd"]) == 1000
        assert Decimal(with_zero["management_cost_usd"]) == 500
        assert b"Synthetic local reference" not in web.get("/download?kind=print")
        web.post(MONTHLY_EDIT, "p-fx", dict(expense_field="management_usd", currency="CHF", amount="80.25",
                 invoice_date="2025-02-20", usd_per_unit="1.10", evidence="Fictional original invoice and fixing"))
        with_fx, = exported(web, "monthly")
        assert Decimal(with_fx["management_cost_usd"]) == Decimal("88.28")
        assert Decimal(with_fx["economic_profit_usd"]) - Decimal(with_zero["economic_profit_usd"]) == Decimal("411.72")
        assert b"Fictional original invoice and fixing" not in web.get("/download?kind=print")
        web.post("/monthly", "p-inputs", uploads=[("csv", "monthly.csv", initial)])
        assert web.get("/download?kind=inputs") == initial
        restored, = exported(web, "monthly")
        assert restored["economic_profit_usd"] == initial_statement["economic_profit_usd"]


def test_detailed_scenarios_through_monthly_epoch_and_pool_forms(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        actual, = exported(web, "monthly")
        rows = {r["mode"]: r for r in exported(web, "scenarios")}
        # 100 SOL * (1 - 0%, 20%, 24%, 25%) less the unchanged 10 SOL of voting fees.
        # At $100/SOL each statement then charges $1,000 invoices and $500 imputed labor.
        for mode, net, profit in (("A", 90, 7500), ("B", 70, 5500), ("C", 66, 5100), ("D", 65, 5000)):
            row = rows[mode]
            assert Decimal(row["net_sol"]) == net
            assert Decimal(row["economic_profit_usd"]) == profit
            assert Decimal(row["known_expenses_usd"]) == 1000
            assert Decimal(row["labor_value_usd"]) == 500
        assert actual["economic_profit_usd"] == rows["A"]["economic_profit_usd"]
        ui = web.get("/stake?view=scenarios")
        assert all(f"{x:,.2f}".encode() in ui for x in (7500, 5500, 5100, 5000))
        assert (b"<td>2025-02</td><td>90.00</td><td>70.00</td><td>20.00</td>"
                b"<td>9,000.00</td><td>7,000.00</td><td>2,000.00</td>") in ui
        assert b"<td>With personal stake</td><td>90.00</td><td>9,000.00</td>" in ui
        assert b"<td>Estimated without personal stake</td><td>70.00</td><td>7,000.00</td>" in ui
        assert b"<td>Estimated difference</td><td>20.00</td><td>2,000.00</td>" in ui
        assert "p-stake" not in Forms(web.get("/stake")).actions and "p-stake" not in Forms(ui).actions
        assert "p-stake" in Forms(web.get(HISTORICAL_REVIEW)).actions
        assert b"Synthetic invoice packet" not in web.get("/download?kind=print")
        assert b"manual" in web.get("/download?kind=capital").lower()

        show_without_stake(web)
        monthly = MONTHLY_RESULTS + "&month=2025-02"
        for path in ("/overview", monthly):
            page = web.get(path)
            assert (b'<p class="view-line">Showing results without your stake and matching. '
                    b'<a href="/stake?view=scenarios#revenue-view">Change</a></p>') in page
            assert b'status-partial">Partial</span> Revenue and PnL reflect the stake deductions' in page and b"6,600.00" in page
        controls = Forms(web.get(SCENARIOS)).actions["p-financial-view"]
        assert web.server.app.apply(dict(controls), {}) == "/stake?view=scenarios#revenue-view"
        assert b'class="view-line"' not in web.get("/overview")
        # Net 9,000 beside the month's expenses: 500 + 200 + 200 + 75 + 25 = 1,000.
        assert b"<td>9,000.00</td><td>1,000.00</td>" in web.get(monthly)
        assert exported(web, "monthly") == [actual]


def publish_synthetic_wallet_direction(root, web, epochs, *, leaders=False, unreconciled=()):
    from tests.public_accounts import WALLET
    from validator_ledger.practical_stake_sources import folder, freeze, publish_bundle

    vote = VOTES["public-kurash"]
    post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Example wallet", start_date="2025-01-01",
             ownership_declaration="Synthetic dated ownership"))
    snapshot = {
        "validatorTargets": [{"votePubkey": vote, "targetStake": {"directed": 20000 * SOL},
                              "targetTotalStake": 25000 * SOL, "existingActiveStake": 25000 * SOL}],
        "directedStakeTargets": [{"votePubkey": vote, "sum": 20000 * SOL,
                                  "wallets": [{"adress": WALLET, "amount": 20000 * SOL}]}],
    }
    if leaders:
        target = snapshot["validatorTargets"][0]
        target.update(onAllowList=True, meetsDelegationCriteria=True)
        target["targetStake"]["bucketDirectedStake"] = 4000 * SOL
        snapshot["validatorTargets"].extend(
            dict(votePubkey=f"synthetic-competitor-{i}", onAllowList=True, meetsDelegationCriteria=True,
                 targetStake=dict(directed=(1000-i) * SOL, bucketDirectedStake=4000 * SOL if i < 99 else 0))
            for i in range(100))
    body = json.dumps(snapshot).encode()
    raw = folder(root, vote, "raw")
    bot = freeze(raw, body, {})
    if unreconciled:
        # A highly ranked eligible validator received no award under the historical rules.
        snapshot["validatorTargets"][-1]["targetStake"]["directed"] = 25_001 * SOL
        unsupported = freeze(raw, json.dumps(snapshot).encode(), {})
    for epoch in epochs:
        selected = unsupported if epoch in unreconciled else bot
        publish_bundle(root, vote, dict(epoch=epoch, vote=vote, offset=300000, sources={"bot": selected}, issues=[]))


def test_wallet_directions_without_active_stake_leave_the_comparison_unavailable(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        publish_synthetic_wallet_direction(root, web, (800,))
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", notes="Synthetic allocation without active attribution"))
        page = web.get("/stake?view=scenarios")
        assert b"<td>With personal stake</td><td>90.00</td><td>9,000.00</td>" in page
        assert b"<td>Estimated without personal stake</td><td>Unavailable</td><td>Unavailable</td>" in page
        assert b"Active Vault stake share known for 0 of 1 epoch." in page
        assert b"Vault wallet directions are available for 1 of 1 epoch." in page
        assert "p-stake" not in Forms(page).actions
        assert b"Estimated difference</td>" not in page
        assert b'<details id="vault-records"><summary>Vault records</summary>' in web.get("/stake?view=epochs")
        before = web.get("/download?kind=monthly")
        web.post("/stake", "p-vault-estimate", {"enabled": "yes"})
        assert b'role="switch" aria-checked="true"' in web.get("/stake")
        page = web.get("/stake?view=scenarios")
        assert b"Estimated active stake for 1 of 1 epoch." in page
        assert b"<td>Estimated without personal stake</td><td>70.00</td><td>7,000.00</td>" in page
        assert b"Vault target estimate on." in web.get("/stake?view=scenarios")
        assert b"The Vault target estimate assumes" in web.get("/download?kind=print&mode=B")
        assert web.get("/download?kind=monthly") == before
        capital = json.loads(web.get("/download?kind=capital"))
        row, = capital["epochs"]
        assert row["period_target_estimate"] and row["bonus_active_lamports"] is None

        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", personal_active="10000", bonus_active="1000",
                 notes="Synthetic observed amounts take precedence"))
        assert b"<td>Estimated without personal stake</td><td>80.00</td><td>8,000.00</td>" in web.get("/stake?view=scenarios")
        row, = json.loads(web.get("/download?kind=capital"))["epochs"]
        assert not row["period_target_estimate"] and row["bonus_active_lamports"] == 1000 * SOL

        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", bonus_active="10000",
                 notes="Synthetic observed bonus overlaps the fitted direct allocation"))
        row, = json.loads(web.get("/download?kind=capital"))["epochs"]
        assert row["personal_active_lamports"] is None and row["bonus_active_lamports"] == 10000 * SOL

        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", notes="Synthetic allocation without active attribution"))
        web.post("/stake", "p-vault-estimate", {"enabled": "no"})
        assert b'role="switch" aria-checked="false"' in web.get("/stake")
        page = web.get("/stake?view=scenarios")
        assert b"<td>Estimated without personal stake</td><td>Unavailable</td><td>Unavailable</td>" in page


def test_period_vault_estimate_spans_months_and_compares_only_matching_coverage(tmp_path):
    from validator_ledger.practical_statement import vault_estimate_enabled

    def three_month_sources(*args):
        epochs, boundaries, comparisons, prices, *rest = synthetic_sources(*args)
        for epoch, (end, fixing) in enumerate((("2025-04-01", "2025-03-31"), ("2025-05-01", "2025-04-30")), 801):
            epochs[epoch] = synthetic_sources(*args)[0][800]
            boundaries[epoch + 1] = (end + "T00:00:00Z", "Synthetic boundary")
            prices[epoch] = dict(prices[800], time=fixing + "T00:00:00Z")
        return epochs, boundaries, comparisons, prices, *rest

    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root, last_month="2025-04", source_data=three_month_sources)
        publish_synthetic_wallet_direction(root, web, (800, 802))
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", notes="Synthetic allocation without active attribution"))
        web.post("/stake", "p-vault-estimate", {"enabled": "yes"})
        page = web.get("/stake?view=scenarios")
        # Two matched months with net revenue of $9,000 each. The 20% personal stake earns $2,000 each.
        assert b"Estimated active stake for 2 of 3 epochs." in page
        assert b"Partial comparison.</strong> The table covers 2 of 3 months" in page
        assert b"<strong>March 2025</strong> is missing a usable Vault snapshot for epoch 801." in page
        assert b"<td>With personal stake</td><td>180.00</td><td>18,000.00</td>" in page
        assert b"<td>Estimated without personal stake</td><td>140.00</td><td>14,000.00</td>" in page
        assert b"<td>Estimated difference</td><td>40.00</td><td>4,000.00</td>" in page
        results = {r["month"]: r["net_usd"] for r in exported(web, "scenarios") if r["mode"] == "B"}
        assert results == {"2025-02": "7000", "2025-03": "", "2025-04": "7000"}
        profile = read_profile(root)
        assert vault_estimate_enabled(profile)
        assert not vault_estimate_enabled(dict(profile, end_month="2025-03"))
        assert b"Missing a usable Vault snapshot for epoch 801" in web.get("/stake?view=scenarios")
        recorded = web.get("/download?kind=monthly")
        web.post("/stake", "p-provider-selection", {"Vault": "yes", "direct": "yes", "estimate_stake_gaps": "yes"})
        rows = {r["month"]: r for r in exported(web, "monthly&mode=B")}
        assert rows["2025-03"]["net_usd"] == "7000"
        assert "Vault stake for epoch 801 estimated from epoch 800" in rows["2025-03"]["warnings"]
        assert b"Vault stake for epoch 801 estimated from epoch 800" in web.get("/stake?view=scenarios")
        by_epoch = {r["epoch"]: r for r in json.loads(web.get("/download?kind=capital"))["epochs"]}
        assert by_epoch[801]["providers"]["Vault"]["gap_estimate"]["epoch"] == 800
        assert by_epoch[801]["target_slot"] is None
        assert web.get("/download?kind=monthly") == recorded


def test_vault_top_100_bonus_is_estimated_separately_and_updates_profit(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        publish_synthetic_wallet_direction(root, web, (800,), leaders=True)
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", notes="Synthetic allocation"))
        row, = json.loads(web.get("/download?kind=capital"))["epochs"]
        assert row["dependent_target"] == 4000 * SOL and row["bonus_active_lamports"] is None

        web.post("/stake", "p-vault-estimate", {"enabled": "yes"})
        row, = json.loads(web.get("/download?kind=capital"))["epochs"]
        assert (row["rank"], row["rank_without"]) == (1, 101)
        assert row["personal_active_lamports"] == 20000 * SOL
        assert row["bonus_active_lamports"] == 4000 * SOL
        assert b"<td>Estimated earnings from pool matching</td><td>4.00</td><td>400.00</td>" in web.get("/stake?view=scenarios")
        # 24% of 100 SOL, plus a fixed 10 SOL of network charges, leaves 66 SOL.
        scenario, = exported(web, "monthly&mode=C")
        assert Decimal(scenario["net_usd"]) == 6600 and Decimal(scenario["management_cost_usd"]) == 200
        assert Decimal(scenario["operating_surplus_usd"]) == 5600 and Decimal(scenario["economic_profit_usd"]) == 5100


def test_vault_leaders_gap_uses_supported_bonus_and_rank_on_both_sides(tmp_path):
    def historical_sources(*args):
        epochs, _, comparisons, prices, *rest = synthetic_sources(*args)
        start = datetime(2025, 2, 1, tzinfo=timezone.utc)
        boundaries = {e: ((start + timedelta(hours=12 * (e - 1000))).isoformat(), "Synthetic boundary")
                      for e in range(1000, 1053)}
        boundaries[1053] = ("2025-03-01T00:00:00Z", "Synthetic boundary")
        return ({e: epochs[800] for e in range(1000, 1053)}, boundaries, comparisons,
                {e: dict(prices[800], time=boundaries[e][0]) for e in range(1000, 1053)}, *rest)

    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root, source_data=historical_sources)
        publish_synthetic_wallet_direction(root, web, range(1000, 1053), leaders=True, unreconciled=range(1001, 1052))
        web.post("/stake", "p-vault-estimate", {"enabled": "yes"})
        before = web.get("/download?kind=monthly")
        # Without gap estimates only the bonus at 1000 and 1052 is known: 53 × $7,000 less 2 × $400, marked partial.
        partial, = exported(web, "monthly&mode=C")
        assert Decimal(partial["net_usd"]) == 53 * 7_000 - 2 * 400 and "Missing coverage includes Vault" in json.dumps(partial)
        web.post("/stake", "p-provider-selection", {"Vault": "yes", "direct": "yes", "estimate_stake_gaps": "yes"})
        adjusted, = exported(web, "monthly&mode=C")
        # Across 53 epochs, each 100 SOL gross loses 24 SOL, plus a fixed 10 SOL of costs.
        assert Decimal(adjusted["net_sol"]) == 53 * 66
        assert Decimal(adjusted["net_usd"]) == 53 * 6_600
        assert "Vault bonus stake" in adjusted["warnings"] and "1052" in adjusted["warnings"]
        direct_only, = exported(web, "monthly&mode=B")
        assert Decimal(direct_only["net_usd"]) == 53 * 7_000 and "Vault bonus stake" not in direct_only["warnings"]
        epochs = {r["epoch"]: r for r in json.loads(web.get("/download?kind=capital"))["epochs"]}
        for epoch in (1001, 1026, 1051):
            row = epochs[epoch]
            assert (row["rank"], row["rank_without"], row["bonus_active_lamports"]) == (1, 101, 4000 * SOL)
            assert row["ranking_gap_estimate"] == {"epoch": 1000, "following_epoch": 1052}
        printable = web.get("/download?kind=print&mode=C")
        assert b"349,800.00" in printable and b"Vault bonus stake" in printable
        assert b"Vault ranking and dependent target. Estimated from epoch 1000" in web.get("/stake?epoch=1026")
        assert web.get("/download?kind=monthly") == before

        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="1026", pools="Vault=23000", personal_active="20000",
                 direct_active="20000", notes="Smaller active Vault pool"))
        assert Decimal(exported(web, "monthly&mode=C")[0]["net_usd"]) == 349_800 + 100
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="1026", bonus_active="0", notes="Observed absence"))
        assert Decimal(exported(web, "monthly&mode=C")[0]["net_usd"]) == 349_800 + 400
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="1052", bonus_active="0", notes="Different closing bonus"))
        # The gap is no longer estimated. Only the bonus at 1000 (−$400) is known; 1026 and 1052 are zero.
        assert Decimal(exported(web, "monthly&mode=C")[0]["net_usd"]) == 53 * 7_000 - 400


def test_missing_stake_estimates_leave_recorded_revenue_visible(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", notes="Synthetic stake attribution unavailable"))
        actual = web.get("/download?kind=monthly")
        show_without_stake(web)
        # Overview shows net beside the 200 management fee; the ledger shows it beside the month's 1,000 of expenses.
        for path, figures in (("/overview", b"<td>9,000.00</td><td>200.00"),
                              (MONTHLY_RESULTS, b"<td>9,000.00</td><td>1,000.00</td>")):
            page = web.get(path)
            # The setting is on but no month supports it: one line says recorded results are shown instead.
            assert (b'<p class="view-line">Results without your stake and matching are unavailable for this period, '
                    b'so recorded results are shown. <a href="/stake?view=scenarios#revenue-view">Change</a></p>') in page
            assert b"Revenue view" not in page and b'class="notice"' not in page
            assert figures in page
        recorded = earned_section(web)
        assert b"<td>60.00</td><td>20.00</td><td>20.00</td><td>100.00</td><td>10.00</td>" in recorded
        publish_synthetic_wallet_direction(root, web, (800,))
        web.post("/stake", "p-vault-estimate", {"enabled": "yes"})
        # The direct estimate is now supported. The fixture has no historical bonus cohort.
        adjusted = web.get(MONTHLY_RESULTS)
        assert b'status-partial">Partial</span> Revenue and PnL reflect the stake deductions' in adjusted and b"7,000.00" in adjusted
        assert Decimal(exported(web, "monthly&mode=B")[0]["net_usd"]) == 7000
        # Unknown Vault matching is left out of C, which is marked as partial.
        without_matching, = exported(web, "monthly&mode=C")
        assert Decimal(without_matching["net_usd"]) == 7000 and "Missing coverage includes Vault" in json.dumps(without_matching)
        assert web.get("/download?kind=monthly") == actual


def test_saved_legacy_daily_prices_and_dated_payer_through_historical_review(tmp_path):
    from validator_ledger import practical_actions, practical_statement

    root = tmp_path / "chorus"
    with local_server(tmp_path / "home") as web:
        public_example(web, root)
        rates = ("date,sol_usd\n" + "".join(f"2025-02-{d:02},10\n" for d in range(1, 29))).encode()
        profile = read_profile(root)
        practical_actions.prices(root, profile, dict(provider="Synthetic historical prices", method="UTC daily control",
                                   rights="Synthetic internal test", source="https://example.org/data",
                                   terms="https://example.org/terms"), rates)
        practical_statement.publish(root, profile)
        write_profile(root, profile)
        original, = exported(web, "monthly")
        assert Decimal(original["net_usd"]) == Decimal("17080.07942650")
        # SVT's original 740 row contains a 2.142455 SOL fee. Only that epoch changes.
        payer = dict(epoch="740", stream="vote_cost", payer="third party", evidence="Synthetic dated payer record")
        web.post(HISTORICAL_REVIEW, "p-payer", payer)
        external, = exported(web, "monthly")
        assert Decimal(external["net_usd"]) - Decimal(original["net_usd"]) == Decimal("21.42455")
        assert Decimal(external["gross_sol"]) == Decimal(original["gross_sol"])
        web.post(HISTORICAL_REVIEW, "p-payer", dict(payer, payer="unknown"))
        unknown, = exported(web, "monthly")
        assert "Vote fees not known for every epoch" in unknown["gaps"]
        web.post(HISTORICAL_REVIEW, "p-payer", dict(payer, payer="operator"))
        restored, = exported(web, "monthly")
        assert restored["net_usd"] == original["net_usd"]


def test_the_revenue_view_is_a_setting_on_your_stake(tmp_path):
    root = tmp_path / "synthetic"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        for path in ("/overview", MONTHLY_RESULTS, "/monthly?month=2025-02"):
            page = web.get(path)
            # Overview and Monthly carry no switch and no subtext unless the setting is on.
            assert b"Revenue view" not in page and b"financial-view" not in page and b'class="view-line"' not in page, path
            assert b"Earned over the selected UTC months" not in page and b"historical epochs" not in page, path
        scenarios = web.get(SCENARIOS).decode()
        # The setting opens the tab, ahead of the scenario tables.
        assert scenarios.index('id="revenue-view"') < scenarios.index("Revenue scenarios")
        box = '<label class="check"><input type="checkbox" name="estimate" value="yes"'
        assert box + '>' in scenarios and "View estimate coverage" in scenarios
        # Uncovered months get no adjusted figure; the recorded one stays in its own column.
        assert "Months without coverage show no adjusted figure; their recorded figures stay in the recorded column." in scenarios
        assert "keep their recorded figures" not in scenarios
        show_without_stake(web)
        assert box + ' checked>' in web.get(SCENARIOS).decode()
        show_without_stake(web, False)
        assert box + '>' in web.get(SCENARIOS).decode()
        body = web.post(SCENARIOS, "p-financial-view", {"estimate": "maybe"}, expected=400).decode()
        assert "Choose a financial view." in body and box in body
