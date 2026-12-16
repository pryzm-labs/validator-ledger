"""Overview: labelled partial totals, a monthly chart drawn to scale and a needs-attention list."""
import html
import re
from decimal import Decimal as D

import pytest

from tests.server import local_server
from tests import test_monthly_ledger as ledger
from tests.test_dashboard import show_without_stake

ENTERED = dict(mainnet_usd="1000", testnet_usd="0", rpc_software_usd="0", other_usd="0", management_usd="0",
               workload_basis="monthly", monthly_hours="10", compensation_basis="hourly", hourly_usd="50")


@pytest.fixture
def partial(tmp_path):
    """Three months of 9,000 / 7,200 / 10,800 USD net. February and March have costs and time; April has none.

    Function scope on purpose: the suite's offline guards are function-scoped."""
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        for month in ("2025-02", "2025-03"):
            web.post(f"/monthly?month={month}", "p-month", ENTERED)
        yield web, tmp_path / "ledger"


@pytest.fixture
def complete(tmp_path):
    """The ledger example with recurring values and its own entries: PnL after time 2,625 / 1,125 / 4,350."""
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        web.post("/monthly", "p-recurring", ledger.RECURRING)
        ledger.enter_months(web)
        yield web, tmp_path / "ledger"


def plain(markup):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def card(page, label):
    """The text of one period card, tags removed."""
    for block in re.findall(r'<div class="metric-card[^"]*">(.*?)</div>', page, re.S):
        if plain(block).startswith(label):
            return plain(block)
    raise AssertionError(label)


def test_cards_total_the_months_they_can_and_say_how_many(partial):
    web, _ = partial
    page = web.get("/overview").decode()
    # February 9,000 - 1,000 = 8,000, less 10 h x 50 = 7,500. March 7,200 - 1,000 = 6,200, then 5,700. April: revenue only.
    assert card(page, "Net protocol revenue") == "Net protocol revenue 27,000.00 USD 270.00 SOL"
    assert card(page, "Operating PnL") == "Operating PnL +14,200.00 USD Partial 2 of 3 months"
    assert card(page, "PnL after operator time") == "PnL after operator time +13,200.00 USD Partial 2 of 3 months"
    assert "Incomplete period" not in page


def test_complete_cards_are_unchanged(complete):
    web, _ = complete
    page = web.get("/overview").decode()
    # 2,625 + 1,125 + 4,350 = 8,100.
    assert card(page, "PnL after operator time") == "PnL after operator time +8,100.00 USD"
    assert card(page, "Net protocol revenue") == "Net protocol revenue 27,000.00 USD 270.00 SOL"
    assert "of 3 months" not in page


def test_cards_with_no_complete_month_say_so(tmp_path):
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        page = web.get("/overview").decode()
    assert card(page, "Operating PnL") == "Operating PnL No complete month yet"
    assert card(page, "PnL after operator time") == "PnL after operator time No complete month yet"
    assert card(page, "Net protocol revenue") == "Net protocol revenue 27,000.00 USD 270.00 SOL"


def test_period_cards_count_each_figure_on_its_own():
    from validator_ledger import practical_overview as po
    rows = [dict(net=90 * 10**9, net_usd=D(9000), operating_surplus_usd=D(8000), economic_profit_usd=D(7500)),
            dict(net=90 * 10**9, net_usd=D(7200), operating_surplus_usd=D(6200), economic_profit_usd=None),
            dict(net=None, net_usd=D(10800), operating_surplus_usd=None, economic_profit_usd=None)]
    cards = po.period_cards(rows)
    assert card(cards, "Net protocol revenue") == "Net protocol revenue 27,000.00 USD 180.00 SOL Partial 2 of 3 months"
    assert card(cards, "Operating PnL") == "Operating PnL +14,200.00 USD Partial 2 of 3 months"
    assert card(cards, "PnL after operator time") == "PnL after operator time +7,500.00 USD Partial 1 of 3 months"


def test_the_monthly_table_and_calendar_years_are_unchanged(partial):
    web, _ = partial
    page = web.get("/overview").decode()
    assert "Monthly PnL · Recorded USD" in page and "Calendar years in the selected period" in page
    years = page.split('id="calendar-years"')[1].split("</section>")[0]
    # The year still holds an incomplete month, so its PnL after operator time stays blank.
    assert "13,200.00" not in years and "27,000.00" in years


def po():
    from validator_ledger import practical_overview
    return practical_overview


def row(month, net_usd, pnl, net=90):
    return dict(month=month, net=None if net is None else net * 10**9, net_usd=None if net_usd is None else D(net_usd),
                operating_surplus_usd=None if pnl is None else D(pnl), economic_profit_usd=None if pnl is None else D(pnl))


def test_the_scale_takes_the_smallest_step_with_at_most_five_intervals():
    scale = po().chart_scale
    assert scale(D(0), D(10800)) == (D(0), D(15000), D(5000))
    assert scale(D(-5600), D(58000)) == (D(-20000), D(60000), D(20000))
    assert scale(D(-900), D(0)) == (D(-1000), D(0), D(200))
    assert scale(D(0), D(0)) == (D(0), D(1), D(1))
    assert scale(D(0), D("0.4")) == (D(0), D("0.4"), D("0.1"))
    assert scale(D(0), D(1234567)) == (D(0), D(1500000), D(500000))


def test_bars_are_drawn_to_scale():
    rows = [row("2025-02", 9000, 2625), row("2025-03", 7200, 1125), row("2025-04", 10800, 4350)]
    chart = po().chart_points(rows)
    # On a 0 to 15,000 axis 180 high, 9,000 is 108 and 2,625 is 31.5.
    assert (chart["axis_low"], chart["axis_high"], chart["zero_y"]) == (0, 15000, 180)
    assert [m["revenue"] for m in chart["months"]] == [(72, 108), (D("93.6"), D("86.4")), (D("50.4"), D("129.6"))]
    assert [m["result"] for m in chart["months"]] == [(D("148.5"), D("31.5"), "gain"), (D("166.5"), D("13.5"), "gain"),
                                                      (D("127.8"), D("52.2"), "gain")]
    assert [m["label"] for m in chart["months"]] == ["Feb", "Mar", "Apr"]
    assert not any(m["outline"] for m in chart["months"])


def test_a_loss_hangs_below_zero_and_widens_the_axis():
    chart = po().chart_points([row("2025-02", 2000, -5600), row("2025-03", 58000, 30000)])
    # -20,000 to 60,000: zero sits 60/80 of the way down, at 135. The loss is 5,600/80,000 of 180 = 12.6.
    assert (chart["axis_low"], chart["axis_high"], chart["zero_y"]) == (-20000, 60000, 135)
    assert chart["months"][0]["result"] == (135, D("12.6"), "loss")
    assert chart["months"][0]["revenue"] == (D("130.5"), D("4.5"))


def test_a_month_without_costs_is_an_outline_and_one_without_a_price_has_no_bar():
    chart = po().chart_points([row("2025-02", 9000, 2625), row("2025-03", 7200, None), row("2025-04", None, None)])
    march, april = chart["months"][1:]
    assert march["outline"] and march["result"] is None and march["revenue"] == (D("50.4"), D("129.6"))
    assert "costs or time not entered" in march["title"]
    # Hover text is plain: no markup from the table's coloured amounts.
    assert chart["months"][0]["title"] == "February 2025: net protocol revenue 9,000.00 USD, PnL after operator time +2,625.00 USD"
    assert po().chart_points([row("2025-02", 2000, -5600), row("2025-03", 100, 0)])["months"][0]["title"].endswith("\u22125,600.00 USD")
    assert april["revenue"] is None and april["result"] is None and not april["outline"]
    assert "No USD price" in april["title"]


def test_every_month_a_loss_and_negative_revenue_still_fit():
    chart = po().chart_points([row("2025-02", -300, -900), row("2025-03", 100, -400)])
    assert (chart["axis_low"], chart["axis_high"]) == (-1000, 500)
    for month in chart["months"]:
        for mark in (month["revenue"], month["result"]):
            assert 0 <= mark[0] and mark[0] + mark[1] <= 180
    # Negative revenue hangs below zero: 0 is 500/1,500 of 180 = 60 down, and 300 is 36 high.
    assert chart["months"][0]["revenue"] == (60, 36)


def test_one_huge_month_keeps_the_small_ones_on_the_plot():
    chart = po().chart_points([row("2025-02", 1000000, 900000), row("2025-03", 12, 3)])
    assert chart["axis_high"] == 1000000
    small = chart["months"][1]["revenue"]
    assert small[1] > 0 and small[0] + small[1] == 180


def test_all_revenue_without_a_price_draws_an_empty_plot():
    chart = po().chart_points([row("2025-02", None, None), row("2025-03", None, None)])
    assert (chart["axis_low"], chart["axis_high"]) == (0, 1)
    assert all(m["revenue"] is None for m in chart["months"])


def test_the_stake_adjusted_chart_marks_recorded_revenue_inside_the_axis():
    recorded = [row("2025-02", 9000, 2625), row("2025-03", 7200, 1125)]
    adjusted = [row("2025-02", 7000, 625), row("2025-03", 7200, 1125)]
    chart = po().chart_points(adjusted, recorded)
    # Recorded 9,000 pushes the axis to 10,000; it sits 1,000/10,000 of 180 = 18 from the top.
    assert chart["axis_high"] == 10000
    assert [m["recorded_y"] for m in chart["months"]] == [18, D("50.4")]
    assert po().chart_points(recorded)["months"][0]["recorded_y"] is None


def test_month_labels_carry_the_year_across_a_year_boundary():
    rows = [row(m, 100, 10) for m in ("2025-11", "2025-12", "2026-01", "2026-02")]
    assert [m["label"] for m in po().chart_points(rows)["months"]] == ["Nov 25", "Dec", "Jan 26", "Feb"]


def test_tick_labels_are_abbreviated():
    tick = po().tick_label
    assert [tick(D(v)) for v in (0, 500, 5000, 15000, 1500000, -20000, "0.5")] == [
        "0", "500", "5k", "15k", "1.5M", "−20k", "0.5"]


def test_the_chart_on_the_page(partial):
    web, _ = partial
    page = web.get("/overview").decode()
    chart = page.split('id="monthly-chart"')[1].split("</section>")[0]
    assert chart.count('<svg class="monthly-chart"') == 1 and 'role="group"' in chart
    assert 'aria-label="Net protocol revenue and PnL after operator time for 3 months, February to April 2025.' in chart
    for month in ("2025-02", "2025-03", "2025-04"):
        assert f'href="/monthly?month={month}#month-{month}"' in chart
    titles = re.findall(r"<title>(.*?)</title>", chart)
    assert len(titles) == 3 and "9,000.00" in titles[0] and "+7,500.00" in titles[0]
    assert "costs or time not entered" in titles[2]
    assert "Costs or time not entered" in chart
    assert "Recorded revenue" not in chart
    svg = chart.split('<svg class="monthly-chart"')[1].split("</svg>")[0]
    # April is the only month drawn as an outline.
    assert svg.count("chart-outline") == 1 and svg.count("chart-revenue") == 2 and svg.count("chart-gain") == 2
    assert "style=" not in svg and not re.search(r"#[0-9a-fA-F]{3,6}\b", svg)
    assert 'href="#monthly-chart"' in page
    assert page.index('id="monthly-chart"') < page.index('id="monthly-results"')
    assert page.index("overview-metrics") < page.index('id="monthly-chart"')


def test_no_chart_for_a_single_month(tmp_path):
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger", last_month="2025-02")
        page = web.get("/overview").decode()
    assert 'id="monthly-chart"' not in page and 'href="#monthly-chart"' not in page


def test_thirty_months_get_a_wider_scrolling_chart():
    months = [f"{2023 + i // 12}-{i % 12 + 1:02d}" for i in range(30)]
    chart = po().monthly_chart([row(m, 1000 + i, 100) for i, m in enumerate(months)], None)
    width = int(re.search(r'<svg class="monthly-chart"[^>]* width="(\d+)"', chart).group(1))
    assert width >= 30 * 28 and f'viewBox="0 0 {width} ' in chart
    assert 'class="chart-scroll"' in chart


def test_the_estimated_chart_is_titled_and_marks_recorded_revenue():
    recorded = [row("2025-02", 9000, 2625), row("2025-03", 7200, 1125)]
    adjusted = [row("2025-02", 7000, 625), row("2025-03", 7200, 1125)]
    chart = po().monthly_chart(adjusted, recorded)
    assert "Estimated monthly result · USD" in chart and chart.count("chart-recorded") == 3
    assert "Recorded revenue" in chart
    assert "Monthly result · USD" in po().monthly_chart(recorded, recorded)


def test_the_estimated_chart_does_not_blame_costs_or_prices_for_a_blank():
    recorded = [row("2025-02", 9000, 2625), row("2025-03", 7200, 1125)]
    adjusted = [row("2025-02", None, None), row("2025-03", 7200, None)]
    chart = po().monthly_chart(adjusted, recorded)
    assert "No USD price" not in chart and "not entered" not in chart
    assert "no stake-adjusted estimate" in chart and "PnL after operator time unavailable" in chart


def ledger_row(month, *, net=90, net_usd=9000, pnl=7500, entered=("Mainnet",), recurring=(), missing=(), labor=500):
    return dict(row(month, net_usd, pnl, net), recurring_inputs=list(recurring), entered_inputs=list(entered),
                missing_expenses=list(missing), labor_value_usd=None if labor is None else D(labor))


PERIOD = dict(start_month="2025-02", end_month="2025-04")


def attention_list(page):
    """Each item of the needs-attention list as (kind, sentence, link text, address)."""
    if 'id="needs-attention"' not in page:
        return []
    block = page.split('id="needs-attention"')[1].split("</section>")[0]
    items = []
    for item in re.findall(r"<li>(.*?)</li>", block, re.S):
        kind = re.search(r'class="attention-kind[^"]*">(.*?)<', item).group(1)
        link = re.search(r'<a href="([^"]+)">(.*?)</a>', item)
        sentence = plain(re.search(r'class="attention-text">(.*?)</span>', item, re.S).group(1))
        items.append((kind, sentence, link.group(2), html.unescape(link.group(1))))
    return items


def test_month_names_read_naturally():
    names = po().month_names
    assert names(["2026-03"]) == "March 2026"
    assert names(["2026-03", "2026-04"]) == "March and April 2026"
    assert names(["2026-03", "2026-04", "2026-06"]) == "March, April and June 2026"
    assert names(["2026-03", "2026-04", "2026-06", "2026-07", "2026-08"]) == "March, April, June 2026 and 2 more"
    assert names(["2025-12", "2026-01"]) == "December 2025 and January 2026"


def test_missing_inputs_leave_out_the_usd_price_and_month_status_is_unchanged():
    from validator_ledger import practical_monthly as pm
    month = ledger_row("2025-03", net_usd=None, pnl=None, missing=("testnet_usd",), labor=None)
    assert pm.missing_inputs(month) == ["Testnet", "Operator time"]
    assert pm.month_status(month) == ("Missing: Testnet, Operator time, Revenue in USD",
                                      ["Testnet", "Operator time", "Revenue in USD"])


def test_a_month_with_no_inputs_asks_for_costs(partial):
    web, _ = partial
    web.post("/overview", "p-setup-done")
    page = web.get("/overview").decode()
    assert attention_list(page) == [("Action", "April 2025 has no costs or time entered.", "Enter costs",
                                     "/monthly#recurring")]
    assert '<h2>Needs attention <span class="count">1</span></h2>' in page
    assert page.index('id="needs-attention"') < page.index("overview-metrics")


def test_a_month_with_some_inputs_names_what_is_missing(partial):
    web, _ = partial
    web.post("/overview", "p-setup-done")
    web.post("/monthly?month=2025-03", "p-month", dict(ENTERED, monthly_hours=""))
    items = attention_list(web.get("/overview").decode())
    assert ("Action", "March 2025 is missing operator time.", "Open March 2025",
            "/monthly?month=2025-03#month-2025-03") in items
    assert [kind for kind, *_ in items] == ["Action", "Action"]


def test_several_months_with_missing_inputs_are_one_item():
    rows = [ledger_row(m, pnl=None, labor=None) for m in ("2025-02", "2025-03", "2025-04")]
    assert po().month_items(PERIOD, rows) == [
        ("Action", "3 months are missing inputs: February, March and April 2025.", "Open February 2025",
         "/monthly?month=2025-02#month-2025-02")]


def test_a_month_without_a_usd_price_is_one_item_and_not_a_missing_input():
    rows = [ledger_row("2025-02"), ledger_row("2025-03", net_usd=None, pnl=None), ledger_row("2025-04")]
    assert po().month_items(PERIOD, rows) == [
        ("Action", "March 2025 has revenue without a USD price.", "See price coverage", "/reports?view=prices")]


def test_months_not_fetched_are_listed(complete):
    from validator_ledger.dashboard_profile import read_profile, write_profile
    web, root = complete
    web.post("/overview", "p-setup-done")
    write_profile(root, dict(read_profile(root), end_month="2025-06"))
    assert attention_list(web.get("/overview").decode()) == [
        ("Action", "Revenue has not been fetched for May and June 2025.", "Fetch new data", "/settings#retrieval")]


def test_unfinished_wallet_checks_are_a_note_and_not_counted(tmp_path, monkeypatch):
    from tests.test_multi_stake import combined_example
    from validator_ledger import practical_directed_history
    from validator_ledger.dashboard_profile import read_profile, write_profile
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "synthetic"
        combined_example(web, root)
        web.post("/overview", "p-setup-done")
        # The example saves a finished check for both wallets: nothing to note.
        assert attention_list(web.get("/overview").decode()) == []
        # With no saved check, both registered wallets are still to be checked.
        monkeypatch.setattr(practical_directed_history, "saved_wallet_history", lambda *args, **kwargs: [])
        page = web.get("/overview").decode()
        assert attention_list(page) == [("Note", "2 wallets’ history checks have not finished.", "Fetch new data",
                                         "/settings#retrieval")]
        assert "<h2>Needs attention</h2>" in page
        # A public example's fetches skip wallet history, so the note could never clear.
        write_profile(root, dict(read_profile(root), public_example=True))
        assert attention_list(web.get("/overview").decode()) == []


def month_cells(page, month):
    """The cells after the month heading in Monthly results."""
    results = page.split('id="monthly-results"')[1]
    row = re.search(r'aria-label="Edit inputs for %s">.*?</tr>' % month, results, re.S).group(0)
    return re.findall(r"<td>(.*?)</td>", row, re.S)


def test_figures_the_stake_adjusted_view_blanks_raise_no_actions(tmp_path, monkeypatch):
    from tests.public_accounts import WALLET
    from tests.test_dashboard import HISTORICAL_REVIEW, post_and_finish
    from validator_ledger import practical_directed_history
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        for month in ledger.MONTHS:
            web.post("/monthly?month=" + month, "p-month", ENTERED)
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Synthetic wallet",
                        start_date="2025-01-01", ownership_declaration="Synthetic inclusion for arithmetic only"))
        # Stake is recorded for February's epoch only, so March and April have no stake-adjusted figure.
        web.post(HISTORICAL_REVIEW, "p-stake", dict(period="800", pools="Vault=25000", validator_active="100000",
                 direct_active="20000", personal_active="20000", bonus_active="4000", notes="Synthetic February stake"))
        web.post("/stake?view=scenarios", "p-pools", {"pools": "Vault"})
        web.post("/overview", "p-setup-done")
        monkeypatch.setattr(practical_directed_history, "saved_wallet_history", lambda *args, **kwargs: [])
        page = web.get("/overview").decode()
        note = [("Note", "1 wallet’s history check has not finished.", "Fetch new data", "/settings#retrieval")]
        assert attention_list(page) == note and "Unavailable" not in month_cells(page, "2025-03")[2]
        show_without_stake(web)
        adjusted = web.get("/overview").decode()
        # Epoch 801 earns 90 SOL at 80 USD: the recorded 7,200 stays, and the estimated net is blank.
        recorded_net, estimated_net = month_cells(adjusted, "2025-03")[2:4]
        assert recorded_net == "7,200.00" and 'aria-label="Unavailable">—</span>' in estimated_net
        assert attention_list(adjusted) == note


def test_the_list_is_absent_when_there_is_nothing_to_do(complete):
    web, _ = complete
    web.post("/overview", "p-setup-done")
    assert "Needs attention" not in web.get("/overview").decode()


def test_overview_builds_no_stake_history_in_the_recorded_view(partial, monkeypatch):
    from validator_ledger import practical_statement as model
    web, _ = partial

    def fail(*args, **kwargs):
        raise AssertionError("Overview built a stake history")
    monkeypatch.setattr(model, "stake_history", fail)
    assert b"Needs attention" in web.get("/overview")


def set_job(root, **job):
    from validator_ledger.dashboard_profile import read_profile, write_profile
    profile = read_profile(root)
    write_profile(root, dict(profile, job=dict(profile["job"], **job)))


def test_a_failed_fetch_is_the_first_item_on_overview_and_an_alert_elsewhere(partial):
    web, root = partial
    set_job(root, state="Failed", kind="wallets", message="Synthetic failure.")
    page = web.get("/overview").decode()
    assert 'role="alert"' not in page
    assert attention_list(page)[0] == ("Action", "Synthetic failure.", "Retry from Fetch data", "/settings#retrieval")
    assert '<span class="count">2</span>' in page
    ledger_page = web.get("/monthly").decode()
    assert 'role="alert"' in ledger_page and "Synthetic failure." in ledger_page and "Needs attention" not in ledger_page


def test_a_period_that_ends_too_late_keeps_its_own_message_and_link(partial):
    from validator_ledger.dashboard_profile import read_profile, write_profile
    web, root = partial
    write_profile(root, dict(read_profile(root), end_month="2099-12"))
    set_job(root, state="Failed", kind="revenue", message="Synthetic failure.")
    kind, sentence, link, address = attention_list(web.get("/overview").decode())[0]
    assert (kind, link, address) == ("Action", "Edit reporting period", "/settings#period")
    assert sentence.endswith("is the latest completed month. Reports use completed UTC months.")


def test_the_alert_stays_where_there_is_no_list(partial, monkeypatch):
    from validator_ledger import practical_statement as model
    from validator_ledger.dashboard_profile import read_profile, write_profile
    web, root = partial
    set_job(root, state="Failed", kind="wallets", message="Synthetic failure.")
    original = model.revenue
    monkeypatch.setattr(model, "revenue", lambda *args, **kwargs: dict(original(*args, **kwargs), epochs=[]))
    empty = web.get("/overview").decode()
    assert "No historical records for this period" in empty and 'role="alert"' in empty and "Synthetic failure." in empty
    monkeypatch.undo()
    profile = read_profile(root)
    profile.pop("revenue_digest")
    write_profile(root, profile)
    first = web.get("/overview").decode()
    assert 'role="alert"' in first and "Synthetic failure." in first and "Needs attention" not in first


def test_no_list_while_a_fetch_runs(partial):
    web, root = partial
    set_job(root, state="Running", kind="wallets")
    page = web.get("/overview").decode()
    assert "Needs attention" not in page and "data-retrieval=" in page and 'id="monthly-chart"' in page


def test_setup_shows_the_wallet_note_with_dismiss(partial):
    from tests.server import Forms
    from validator_ledger.dashboard_profile import read_profile
    web, root = partial
    page = web.get("/overview").decode()
    assert "Finish setting up" not in page
    items = attention_list(page)
    assert items[-1] == ("Note", "Add your wallets to see what your own stake earns (optional).", "Add wallets",
                         "/stake?view=wallets")
    assert items[0][1] == "April 2025 has no costs or time entered."
    assert "p-setup-done" in Forms(page.encode()).actions and ">Dismiss</button>" in page
    web.post("/overview", "p-setup-done")
    after = web.get("/overview").decode()
    assert "Add your wallets" not in after and "p-setup-done" not in Forms(after.encode()).actions
    assert "setup_pending" not in read_profile(root)


def test_the_month_count_sits_with_the_figure_it_describes():
    # USD known for two months, SOL for all three: the count belongs to the USD figure, above the SOL line.
    # Each partial line carries the same label, so the USD and SOL counts read alike.
    rows = [row("2025-02", 9000, 7500), row("2025-03", None, None), row("2025-04", 10800, 4350)]
    cards = po().period_cards(rows)
    assert card(cards, "Net protocol revenue") == "Net protocol revenue 19,800.00 USD Partial 2 of 3 months 270.00 SOL"
    rows[2] = row("2025-04", None, None, net=None)
    assert card(po().period_cards(rows), "Net protocol revenue") == (
        "Net protocol revenue 9,000.00 USD Partial 1 of 3 months 180.00 SOL Partial 2 of 3 months")
    net_card = po().period_cards(rows).split('<div class="metric-card')[1]
    assert net_card.count('<span class="status status-partial">Partial</span>') == 2


def test_a_percentage_fee_blocked_only_by_the_price_is_not_a_missing_input():
    # Without a USD price a percentage management fee cannot be worked out; the price is the one thing to fix.
    rows = [ledger_row("2025-02"), ledger_row("2025-03", net_usd=None, pnl=None, missing=("management_usd",)),
            ledger_row("2025-04")]
    assert po().month_items(PERIOD, rows) == [
        ("Action", "March 2025 has revenue without a USD price.", "See price coverage", "/reports?view=prices")]
    # Other gaps in the same month are still named.
    rows[1] = ledger_row("2025-03", net_usd=None, pnl=None, missing=("management_usd", "testnet_usd"))
    assert po().month_items(PERIOD, rows)[0][1] == "March 2025 is missing testnet."


def chart_labels(chart):
    """Each month's axis label in order, or None where the label is left out."""
    groups = re.findall(r'<a href="/monthly.*?</a>', chart, re.S)
    return [(lambda m: m and html.unescape(m.group(1)))(re.search(r'y="208"[^>]*>([^<]*)</text>', g)) for g in groups]


def test_no_price_label_stays_inside_the_plot_when_every_value_is_a_loss():
    chart = po().monthly_chart([row("2025-02", -300, -900), row("2025-03", None, None)], None)
    # Axis -1,000 to 0: zero is the plot's top edge at y 10. The label's baseline needs a line of 12 px below it.
    label_y = D(re.search(r'y="([\d.]+)"[^>]*>no price</text>', chart).group(1))
    assert 10 + 12 <= label_y <= 10 + 180
    # With zero lower down, the label keeps its place just above the zero line: 9,000 on 0 to 10,000 puts zero at 190.
    chart = po().monthly_chart([row("2025-02", 9000, 2625), row("2025-03", None, None)], None)
    assert re.search(r'y="185"[^>]*>no price</text>', chart)


def test_tiny_bars_and_empty_outlines_stay_visible():
    # -20,000 to 60,000 on 180: a 10 USD loss is 0.0225 high, and zero revenue with no costs is an empty outline.
    chart = po().chart_points([row("2025-02", 58000, -10), row("2025-03", 0, None)])
    assert (chart["axis_low"], chart["axis_high"], chart["zero_y"]) == (-20000, 60000, 135)
    feb, mar = chart["months"]
    assert feb["result"] == (135, D("1.5"), "loss")
    assert feb["revenue"] == (D("4.5"), D("130.5"))
    assert mar["outline"] and mar["revenue"] == (D("133.5"), D("1.5"))
    # Zero at the top edge: the outline hangs below it rather than leaving the plot.
    chart = po().chart_points([row("2025-02", -300, -900), row("2025-03", 0, None)])
    assert chart["zero_y"] == 0 and chart["months"][1]["revenue"] == (0, D("1.5"))


def test_missing_inputs_are_named_as_a_sentence():
    rows = [ledger_row("2025-03", pnl=None, labor=None, missing=("testnet_usd", "other_usd"))]
    assert po().month_items(dict(start_month="2025-03", end_month="2025-03"), rows) == [
        ("Action", "March 2025 is missing testnet, other expenses and operator time.", "Open March 2025",
         "/monthly?month=2025-03#month-2025-03")]


def test_narrow_slots_leave_room_around_year_labels():
    months = [f"{2023 + i // 12}-{i % 12 + 1:02d}" for i in range(30)]
    labels = chart_labels(po().monthly_chart([row(m, 1000 + i, 100) for i, m in enumerate(months)], None))
    # 30 months get the narrowest 28 px slot: the months beside each year label give up theirs.
    assert [labels[i] for i in (0, 12, 24)] == ["Jan 23", "Jan 24", "Jan 25"]
    assert [labels[i] for i in (1, 11, 13, 23, 25)] == [None] * 5
    assert labels[2] == "Mar" and labels[10] == "Nov"
    # Wide slots keep every label.
    wide = [row(m, 100, 10) for m in ("2025-11", "2025-12", "2026-01", "2026-02")]
    assert chart_labels(po().monthly_chart(wide, None)) == ["Nov 25", "Dec", "Jan 26", "Feb"]


def test_a_long_chart_fits_the_printed_page():
    from tests.test_visual_system import css
    printed = " ".join(re.findall(r"@media print\s*\{((?:[^{}]*\{[^{}]*\})*[^{}]*)\}", css()))
    rule = re.search(r"\.monthly-chart\s*\{([^}]*)\}", printed)
    assert rule and re.search(r"max-width:\s*100%", rule.group(1)) and re.search(r"height:\s*auto", rule.group(1))


def test_a_fetched_month_without_revenue_is_listed():
    rows = [ledger_row("2025-02"), ledger_row("2025-03", net=None, net_usd=None, pnl=None), ledger_row("2025-04")]
    assert po().month_items(PERIOD, rows) == [
        ("Action", "March 2025 has no revenue records, so the period totals leave it out.", "Fetch new data",
         "/settings#retrieval")]
