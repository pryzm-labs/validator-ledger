"""Recurring costs and time on three synthetic months, checked against figures worked out by hand."""
import json
import re
from decimal import Decimal
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import urlencode

from tests.server import Forms, local_server
from tests.test_dashboard import exported, finish_job
from validator_ledger import practical_finance as finance, practical_revenue
from validator_ledger.dashboard_profile import read_profile, write_profile
from validator_ledger.dashboard_profile import VOTES
from validator_ledger.valuation import Rates

SOL = 10**9
MONTHS = ("2025-02", "2025-03", "2025-04")
# One epoch per month: 100 SOL gross and 10 SOL of vote fees, priced at 100, 80 and 120 USD.
# Gross 10,000 / 8,000 / 12,000 and net 9,000 / 7,200 / 10,800 USD.
STARTS = {800: "2025-02-01", 801: "2025-03-01", 802: "2025-04-01", 803: "2025-05-01"}
PRICES = {800: 100, 801: 80, 802: 120}
RECURRING = dict(mainnet_usd="1000", testnet_usd="200", rpc_software_usd="0", other_usd="50",
                 management_estimate_pct="20", workload_basis="weekly", weekly_hours="10")
# month: (expenses, operating PnL, operator time, PnL after time, management status, own invoice, recurring inputs)
EXPECTED = {
    "2025-02": (3250, 5750, 3125, 2625, "estimated", "",
                "Mainnet; Testnet; Management fee; RPC and software; Other expenses; Operator time"),
    "2025-03": (2950, 4250, 3125, 1125, "actual", "1500", "Testnet; RPC and software; Other expenses; Operator time"),
    "2025-04": (3450, 7350, 3000, 4350, "estimated", "", "Mainnet; Management fee; RPC and software; Other expenses"),
}
MONEY = ("known_expenses_usd", "operating_surplus_usd", "labor_value_usd", "economic_profit_usd")


def sources(*args):
    numbers = dict(inflation=60, jito=20, leader=20, vote_cost=10, subsidy=0, shared=0, active_stake=100000)
    epochs = {e: dict(ref="Synthetic ledger", observations={
        k: dict(source="Synthetic financial fixture", field=k, status="provider-reported", lamports=n * SOL,
                evidence=["Synthetic ledger"]) for k, n in numbers.items()}) for e in PRICES}
    boundaries = {e: (day + "T00:00:00Z", "Synthetic boundary") for e, day in STARTS.items()}
    prices = {e: dict(price=str(p), time=STARTS[e] + "T12:00:00Z", evidence="Synthetic USD fixing")
              for e, p in PRICES.items()}
    return epochs, boundaries, [], prices, {}, {}, [], Rates({}, {}, {}), {}


def build(web, root, last_month=MONTHS[-1]):
    with patch.object(practical_revenue, "capture_history", return_value=[]), \
            patch.object(practical_revenue, "source_data", sources):
        web.post("/setup", "practical-create", dict(name="Synthetic ledger", directory=str(root),
                 vote=VOTES["public-kurash"], start_month=MONTHS[0], end_month=last_month))
        finish_job(web, root)


def enter_months(web):
    web.post("/monthly?month=2025-03", "p-month", dict(management_usd="1500", mainnet_usd="1200"))
    web.post("/monthly?month=2025-04", "p-month", dict(testnet_usd="0", workload_basis="monthly", monthly_hours="60",
             compensation_basis="hourly", hourly_usd="50"))


def by_month(web, kind="monthly"):
    return {row["month"]: row for row in exported(web, kind)}


def amounts(row):
    return tuple(Decimal(row[key]) for key in MONEY)


def test_recurring_values_through_the_statement_and_exports(tmp_path):
    root = tmp_path / "ledger"
    with local_server(tmp_path / "home") as web:
        build(web, root)
        before = by_month(web)
        assert [(Decimal(before[m]["gross_usd"]), Decimal(before[m]["net_usd"])) for m in MONTHS] == [
            (10000, 9000), (8000, 7200), (12000, 10800)]
        assert all("recurring_inputs" not in row for row in before.values())
        receipt = json.loads((root / "practical-statements" / before["2025-02"]["input_receipt"]).read_text())
        assert "recurring" not in receipt
        finance.save_recurring(root, RECURRING)
        enter_months(web)
        rows = by_month(web)
        for name, (*money, status, invoice, recurring) in EXPECTED.items():
            row = rows[name]
            assert amounts(row) == tuple(money), name
            assert (row["management_status"], row["management_usd"], row["recurring_inputs"]) == (status, invoice, recurring)
        year = by_month(web, "annual")["2025"]
        assert amounts(year) == (9650, 17350, 9250, 8100)
        assert year["recurring_inputs"] == "Used in 3 of 3 months"
        receipt = json.loads((root / "practical-statements" / rows["2025-02"]["input_receipt"]).read_text())
        assert receipt["recurring"]["mainnet_usd"] == "1000"
        printed = web.get("/download?kind=print")
        assert b"Recurring inputs" in printed and b"Testnet; RPC and software; Other expenses; Operator time" in printed

        finance.save_recurring(root, dict(RECURRING, mainnet_usd="1100"))
        rows = by_month(web)
        assert [Decimal(rows[name]["known_expenses_usd"]) for name in MONTHS] == [3350, 2950, 3550]

        finance.save_recurring(root, dict(RECURRING, management_estimate_pct="", management_usd="900"))
        february = by_month(web)["2025-02"]
        # 1,000 + 200 + 0 + 50 + 900 = 2,150, all of it entered amounts; the invoice column stays blank.
        assert (february["management_status"], february["management_usd"]) == ("recurring", "")
        assert [Decimal(february[key]) for key in ("management_cost_usd", "known_expenses_usd", "actual_expenses_usd")] == [
            900, 2150, 2150]


def cells(page, month):
    row = re.search(r'<tr[^>]* id="month-' + month + r'".*?</tr>', page, re.S).group(0)
    return [re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]


class Controls(HTMLParser):
    """Every named control of each POST form, as a browser would submit it."""
    def __init__(self, page):
        super().__init__()
        self.forms, self.form, self.select, self.area = {}, None, None, None
        self.feed(page if isinstance(page, str) else page.decode())

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("method") == "post":
            self.form = {}
        elif self.form is None:
            return
        elif tag == "input" and a.get("name") and (a.get("type") != "checkbox" or "checked" in a):
            self.form[a["name"]] = a.get("value") or ""
        elif tag == "select":
            self.select = a["name"]
        elif tag == "option" and self.select and (self.select not in self.form or "selected" in a):
            self.form[self.select] = a.get("value") or ""
        elif tag == "textarea":
            self.area = a["name"]
            self.form[self.area] = ""

    def handle_data(self, data):
        if self.area and self.form is not None:
            self.form[self.area] += data

    def handle_endtag(self, tag):
        if tag == "form" and self.form is not None:
            self.forms[self.form["action"]] = self.form
            self.form = None
        elif tag == "select":
            self.select = None
        elif tag == "textarea":
            self.area = None


def filled(page, action):
    return Controls(page).forms[action]


def submit(web, month, **changes):
    """Save the month's editor as a browser would: every field on the page, with the changes typed over them."""
    url = "/monthly?month=" + month
    return web.post(url, "p-month", dict(filled(web.get(url), "p-month"), **changes))


def test_one_page_lists_every_month_with_its_status_and_result(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/monthly").decode()
        assert 'aria-label="Monthly ledger views"' not in page and "Month to edit" not in page and "Copy inputs" not in page
        assert page.count('<tr id="month-') == 3 and '"p-month"' not in page
        assert cells(page, "2025-02")[:3] == ["February 2025", "Missing not started", "—"]
        assert 'href="/monthly?month=2025-02#month-2025-02"' in page
        assert "<summary>Expense breakdown" in page and "<h2>Earned revenue · SOL</h2>" in page
        web.post("/monthly?month=2025-02", "p-month", dict(mainnet_usd="1000", testnet_usd="200", rpc_software_usd="0",
                 other_usd="50", management_estimate_pct="20", workload_basis="weekly", weekly_hours="10"))
        page = web.get("/monthly").decode()
        # Net 9,000 less 3,250 leaves 5,750; less 3,125 of operator time leaves 2,625.
        assert cells(page, "2025-02") == ["February 2025", "Complete", "Entered", "9,000.00", "3,250.00", "+5,750.00",
                                         "3,125.00", "+2,625.00"]
        web.post("/monthly?month=2025-03", "p-month", dict(mainnet_usd="1200"))
        march = cells(web.get("/monthly").decode(), "2025-03")
        # Some inputs are in: the month is partly entered, with what is missing in its note.
        assert march[1].startswith("Partial 5 missing") and march[2] == "Entered"
        web.post("/monthly?month=2025-03", "p-month", dict(testnet_usd="0", rpc_software_usd="0", other_usd="0"))
        assert cells(web.get("/monthly").decode(), "2025-03")[1] .startswith("Partial 2 missing")
        period = cells(web.get("/monthly").decode(), "period")
        assert period[0] == "Period" and period[3] == "27,000.00" and period[5] == "Incomplete"


def test_a_month_opens_in_the_table_and_saving_returns_to_it(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/monthly?month=2025-03").decode()
        form = filled(page, "p-month")
        assert form["month"] == "2025-03" and form["workload_basis"] == "monthly" and page.count('"p-month"') == 1
        assert page.index('id="month-2025-03"') < page.index('"p-month"') < page.index('id="month-2025-04"')
        location = web.server.app.apply(dict(form, mainnet_usd="30"), {})
        # The month stays open after a save, with or without the in-place script.
        assert location == "/monthly?month=2025-03&saved=2025-03#month-2025-03"
        saved = web.get("/monthly?month=2025-03&saved=2025-03").decode()
        assert "March 2025 saved." in saved and filled(saved, "p-month")["mainnet_usd"] == "30"
        assert {m: r["mainnet_usd"] for m, r in finance.read_months(tmp_path / "ledger").items()} == {"2025-03": "30"}
        assert web.request("GET", "/monthly?month=2026-01")[0] == 409


def test_old_addresses_show_the_page(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        results = web.get("/monthly?view=results").decode()
        assert results.count('<tr id="month-') == 3 and '<section class="panel" id="earned-revenue">' in results
        assert '<section class="panel" id="earned-revenue">' in web.get("/monthly?view=revenue").decode()
        assert '"p-month"' not in web.get("/monthly?copy=previous").decode()
        assert 'href="/monthly?month=2025-02#month-2025-02"' in web.get("/overview").decode()


def test_recurring_values_are_entered_once_and_summarised(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        page = web.get("/monthly").decode()
        assert "Enter what is the same most months." in page and "Fill from" not in page
        form = filled(page, "p-recurring")
        assert set(finance.RECURRING_FIELDS) <= set(form)
        assert web.server.app.apply(dict(form, **RECURRING), {}) == "/monthly?saved=recurring#recurring"
        page = web.get("/monthly?saved=recurring").decode()
        assert "Recurring values saved." in page and "Used by 3 of 3 months." in page
        assert '"p-recurring"' not in page and 'href="/monthly?edit=recurring#recurring"' in page
        for text in ("$1,000.00", "$200.00", "$0.00", "$50.00", "20% of gross revenue",
                     "10 h per working week at $150,000/year"):
            assert text in page
        assert cells(page, "2025-02")[1:3] == ["Complete", "Recurring"]
        assert filled(web.get("/monthly?edit=recurring"), "p-recurring")["mainnet_usd"] == "1000"
        enter_months(web)
        page = web.get("/monthly").decode()
        assert cells(page, "2025-03")[2].startswith("Recurring + entered")
        assert [cells(page, m)[7] for m in MONTHS] == ["+2,625.00", "+1,125.00", "+4,350.00"]
        assert cells(page, "period")[3:] == ["27,000.00", "9,650.00", "+17,350.00", "9,250.00", "+8,100.00"]
        breakdown = page.split('<details id="expenses">')[1].split("</details>")[0]
        assert breakdown.count("Recurring") >= 4 and "Invoice amount" in breakdown

        web.post("/monthly?edit=recurring", "p-recurring", dict.fromkeys(finance.RECURRING_FIELDS, ""))
        assert finance.read_recurring(root) == {} and "Enter what is the same most months." in web.get("/monthly").decode()


def test_a_month_added_to_the_period_follows_the_recurring_values(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root, last_month="2025-03")
        web.post("/monthly", "p-recurring", RECURRING)
        assert "Used by 2 of 2 months." in web.get("/monthly").decode()
        with patch.object(practical_revenue, "capture_history", return_value=[]), \
                patch.object(practical_revenue, "source_data", sources):
            web.post("/settings", "p-period", dict(name="Synthetic ledger", start_month="2025-02", end_month="2025-04"))
            finish_job(web, root)
        page = web.get("/monthly").decode()
        # April: gross 12,000, net 10,800. 1,000 + 200 + 0 + 50 + 2,400 = 3,650; 10,800 - 3,650 - 3,125 = 4,025.
        assert "Used by 3 of 3 months." in page
        assert cells(page, "2025-04")[1:] == ["Complete", "Recurring", "10,800.00", "3,650.00", "+7,150.00", "3,125.00",
                                             "+4,025.00"]


def test_fill_from_a_month_never_carries_an_invoice(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        web.post("/monthly?month=2025-03", "p-month", dict(mainnet_usd="700", management_usd="1500",
                 management_estimate_pct="18", monthly_hours="28", notes="March invoice note"))
        page = web.get("/monthly").decode()
        assert 'href="/monthly?edit=recurring&amp;from=2025-03#recurring">Fill from March 2025' in page
        draft = web.get("/monthly?edit=recurring&from=2025-03")
        form = filled(draft, "p-recurring")
        assert (form["mainnet_usd"], form["management_usd"], form["management_estimate_pct"], form["monthly_hours"]) == (
            "700", "", "18", "28")
        assert b"March invoice note" not in draft.split(b'id="recurring"')[1].split(b'id="months"')[0]
        assert finance.read_recurring(root) == {}


def test_the_month_editor_shows_and_follows_recurring_values(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        plain = web.get("/monthly?month=2025-02").decode()
        assert "Blank means unknown." in plain and "Different time this month" not in plain
        finance.save_recurring(root, RECURRING)
        page = web.get("/monthly?month=2025-02").decode()
        assert "Blank uses the recurring value. Enter 0 for none." in page
        assert re.search(r'name="mainnet_usd"[^>]*value=""[^>]*placeholder="Recurring 1,000.00"', page)
        assert re.search(r'name="management_estimate_pct"[^>]*placeholder="Recurring 20"', page)
        assert "Recurring: 10 h per working week at $150,000/year" in page
        assert "<summary>Different time this month" in page and "Use the recurring time again" not in page
        form = filled(page, "p-month")
        assert (form["workload_basis"], form["weekly_hours"], form["mainnet_usd"]) == ("weekly", "10", "")

        submit(web, "2025-02", notes="Untouched save")
        saved = finance.read_months(root)["2025-02"]
        assert not finance.own_time(saved) and saved["mainnet_usd"] == "" and saved["notes"] == "Untouched save"
        assert cells(web.get("/monthly").decode(), "2025-02")[2] == "Recurring"

        # Only the hours change: 12 h a week × 52 / 12 × 150,000 / 2,080 = 3,750, at the recurring rate.
        submit(web, "2025-02", weekly_hours="12")
        assert cells(web.get("/monthly").decode(), "2025-02")[6] == "3,750.00"
        again = web.get("/monthly?month=2025-02").decode()
        assert "Use the recurring time again" in again and "<details class=\"input-disclosure\" open><summary>Different time" in again
        submit(web, "2025-02", use_recurring_time="yes")
        assert not finance.own_time(finance.read_months(root)["2025-02"])
        assert cells(web.get("/monthly").decode(), "2025-02")[6] == "3,125.00"


def test_clearing_a_schedule_field_keeps_following_the_recurring_time(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        finance.save_recurring(root, RECURRING)
        # A blank schedule field means the usual schedule: 40 h a week, 8 h a day, 52 weeks.
        submit(web, "2025-02", full_time_hours_week="", hours_per_day="", weeks_per_year="", notes="Cleared")
        saved = finance.read_months(root)["2025-02"]
        assert not finance.own_time(saved) and saved["notes"] == "Cleared"
        assert cells(web.get("/monthly").decode(), "2025-02")[2] == "Recurring"


def test_a_rejected_save_keeps_use_the_recurring_time_again_ticked(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        finance.save_recurring(root, RECURRING)
        submit(web, "2025-02", weekly_hours="12")
        url = "/monthly?month=2025-02"
        page = web.post(url, "p-month", dict(filled(web.get(url), "p-month"), use_recurring_time="yes", mainnet_usd="1x"),
                        expected=400).decode()
        box = re.search(r'<input[^>]* name="use_recurring_time"[^>]*>', page).group(0)
        assert "checked" in box
        assert "checked" not in re.search(r'<input[^>]* name="use_recurring_time"[^>]*>', web.get(url).decode()).group(0)


def test_an_unreadable_recurring_file_says_how_to_recover(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        (root / finance.RECURRING_FILE).write_text("{")
        status, body = web.request("GET", "/monthly")
        page = body.decode()
        assert status == 409 and "monthly-recurring.json" in page
        assert "Rename or remove it" in page and "Local workspace" in page      # what to do, and where the file is
        assert web.request("GET", "/settings")[0] == 200


def test_monthly_inputs_are_entered_only_on_the_page(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        page = web.get("/monthly").decode()
        for gone in ('id="import"', "Monthly CSV", "kind=inputs", '"p-inputs"'):
            assert gone not in page, gone
        status, body = web.request("GET", "/download?kind=inputs")[:2]
        assert status != 200 and b"Calendar month" not in body and b"mainnet_usd" not in body
        # The old import action is refused even with a valid token taken from a form on the page.
        fields = dict(Forms(web.get("/monthly?month=2025-02")).actions["p-month"], action="p-inputs",
                      month="2025-02", mainnet_usd="7")
        status, _ = web.request("POST", "/action", urlencode(fields),
                                {"Content-Type": "application/x-www-form-urlencoded",
                                 "Origin": "http://127.0.0.1:" + str(web.server.server_port)})
        assert status == 400
        assert finance.read_months(root) == {}


def test_a_month_with_only_notes_or_one_off_hours_reads_in_progress(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        web.post("/monthly?month=2025-02", "p-month", dict(notes="Started the invoices"))
        web.post("/monthly?month=2025-03", "p-month", dict(one_off_hours="4"))
        page = web.get("/monthly").decode()
        assert cells(page, "2025-02")[1] == cells(page, "2025-03")[1] == "Partial in progress"
        assert cells(page, "2025-04")[1] == "Missing not started"
        # The status words other code compares are unchanged: Overview still lists these months as having no costs.
        assert "February, March and April 2025 have no costs or time entered." in web.get("/overview").decode()


def test_a_converted_invoice_is_the_months_own_amount(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        finance.save_recurring(root, RECURRING)
        web.post("/monthly?month=2025-02", "p-fx", dict(expense_field="mainnet_usd", currency="CHF",
                 amount="800", invoice_date="2025-02-20", usd_per_unit="1.1", evidence="Synthetic CHF invoice"))
        row = by_month(web)["2025-02"]
        # 800 CHF at 1.10 is 880, in place of the recurring 1,000: 880 + 200 + 0 + 50 + 2,000 = 3,130.
        assert Decimal(row["mainnet_usd"]) == 880 and Decimal(row["known_expenses_usd"]) == 3130
        assert "Mainnet" not in row["recurring_inputs"].split("; ")
        assert finance.read_months(root)["2025-02"]["conversion_receipts"]["mainnet_usd"]["usd_total"] == "880.00"


def test_a_rejected_save_returns_to_its_form_with_what_was_typed(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        page = web.post("/monthly?month=2025-03", "p-month", dict(mainnet_usd="12x", notes="Kept <note>"),
                        expected=400).decode()
        editor = page.split('class="month-editor"')[1]
        assert 'role="alert"' in editor and "Use a nonnegative decimal for " + finance.FIELD_LABELS["mainnet_usd"] in editor
        assert 'name="mainnet_usd" type="text" value="12x"' in editor and "Kept &lt;note&gt;" in editor
        control = re.search(r'<input[^>]* name="mainnet_usd"[^>]*>', editor).group(0)
        assert 'aria-invalid="true"' in control and 'value="12x"' in control
        assert editor.index(control) < editor.index('class="field-error" role="alert" id="error-mainnet_usd"')
        assert "Back button" not in page and page.count('role="alert"') == 1
        assert finance.read_months(root) == {}

        page = web.post("/monthly", "p-recurring", dict(management_usd="500", management_estimate_pct="20",
                        mainnet_usd="1000"), expected=400).decode()
        panel = page.split('id="recurring"')[1].split('id="months"')[0]
        assert "percentage or a fixed amount, not both" in panel and 'name="mainnet_usd" type="text" value="1000"' in panel
        assert 'id="error-management_usd"' in panel
        assert finance.read_recurring(root) == {}

        stale = Forms(web.get("/monthly")).actions["p-recurring"]
        web.post("/monthly?month=2025-02", "p-month", dict(mainnet_usd="5"))     # another record: no effect on this form
        web.post("/monthly", "p-recurring", dict(other_usd="9"))                  # the same record, saved elsewhere
        status, body = web.request("POST", "/action", urlencode(dict(stale, testnet_usd="77")),
                                   {"Content-Type": "application/x-www-form-urlencoded",
                                    "Origin": "http://127.0.0.1:" + str(web.server.server_port)})
        assert status == 400 and b"changed elsewhere" in body and b'name="testnet_usd" type="text" value="77"' in body
        assert finance.read_recurring(root)["other_usd"] == "9" and finance.read_recurring(root)["testnet_usd"] != "77"



def test_the_page_stays_editable_while_a_job_runs(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        finance.save_recurring(root, RECURRING)
        profile = read_profile(root)
        profile["job"] = dict(profile["job"], state="Running", kind="wallets")
        write_profile(root, profile)
        page = web.get("/monthly").decode()
        assert page.count('<tr id="month-') == 3 and "$1,000.00" in page and "data-retrieval=" in page
        assert 'href="/monthly?month=2025-02' in page and "edit=recurring" in page
        assert "Editing is available" not in page and "<fieldset disabled" not in page
        assert '"p-month"' in web.get("/monthly?month=2025-02").decode()
        assert '"p-recurring"' in web.get("/monthly?edit=recurring").decode()
        submit(web, "2025-02", mainnet_usd="1300")
        assert finance.read_months(root)["2025-02"]["mainnet_usd"] == "1300"


def test_an_open_editor_loads_the_unsaved_edits_script_and_a_closed_page_does_not(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        script = b'src="/month-picker.js"'
        # No recurring values yet: the recurring form is open, so the script is loaded.
        assert script in web.get("/monthly")
        finance.save_recurring(root, RECURRING)
        # A month can arrive in place by swap, so the guard is always on the Monthly ledger, ahead of the swap script.
        page = web.get("/monthly")
        assert script in page and page.index(script) < page.index(b'src="/page-swap.js"')
        assert script in web.get("/monthly?month=2025-02") and script in web.get("/monthly?edit=recurring")
        source = web.get("/month-picker.js").decode()
        assert "Discard unsaved changes?" in source and "data-month-picker" not in source
        # Links that open a month or the recurring form in place ask first; other links get the browser's own prompt.
        assert 'link.matches("[data-swap]")' in source and '"beforeunload"' in source


def test_exports_gain_the_recurring_column_only_when_recurring_values_exist(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        for kind in ("monthly", "annual", "scenarios"):
            assert "recurring_inputs" not in exported(web, kind)[0], kind
        assert b"Recurring inputs" not in web.get("/download?kind=print")
        finance.save_recurring(root, RECURRING)
        for kind in ("monthly", "annual"):
            assert "recurring_inputs" in exported(web, kind)[0], kind
        assert b"Recurring inputs" in web.get("/download?kind=print")


def test_an_out_of_date_editor_does_not_pin_the_recurring_time_it_showed(tmp_path):
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        finance.save_recurring(root, RECURRING)
        shown = filled(web.get("/monthly?month=2025-02"), "p-month")
        assert shown["weekly_hours"] == "10"
        # The recurring time changes elsewhere: 15 h a week is 15 × 52 / 12 × 150,000 / 2,080 = 4,687.50.
        finance.save_recurring(root, dict(RECURRING, weekly_hours="15"))
        # The month's own record did not change, so the form opened earlier still saves.
        web.server.app.apply(dict(shown), {})
        assert not finance.own_time(finance.read_months(root)["2025-02"])
        assert cells(web.get("/monthly").decode(), "2025-02")[6] == "4,687.50"
        # A month with its own time keeps it through an untouched save.
        submit(web, "2025-03", weekly_hours="12")
        submit(web, "2025-03", notes="Untouched")
        assert finance.read_months(root)["2025-03"]["weekly_hours"] == "12"


COST_ORDER = ["mainnet_usd", "testnet_usd", "rpc_software_usd", "other_usd", "management_usd"]


def test_money_fields_take_typed_decimals_in_one_order(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/monthly?month=2025-02").decode()
        # Text fields with a decimal keyboard: the scroll wheel never changes a value, and typed letters are refused.
        assert 'type="number"' not in page
        mainnet = re.search(r'<input name="mainnet_usd"[^>]*>', page).group(0)
        assert 'type="text"' in mainnet and 'inputmode="decimal"' in mainnet and 'pattern="' in mainnet
        assert re.search(r'<input name="mainnet_usd"[^>]*><span aria-hidden="true">USD</span>', page)
        month = page[page.index('value="p-month"'):page.index("</form>", page.index('value="p-month"'))]
        recurring = page[page.index('value="p-recurring"'):page.index("</form>", page.index('value="p-recurring"'))]
        for form in (month, recurring):
            names = [name for name in re.findall(r'<input name="(\w+)"', form) if name in COST_ORDER]
            assert names == COST_ORDER
        # The rules for blank values and earlier months are read before saving, not after.
        assert recurring.index("Blank means unknown") < recurring.index("Save recurring values")
        assert recurring.index("including earlier months") < recurring.index("Save recurring values")
        # The server still refuses what the field pattern would.
        status, body = web.request("POST", "/action", urlencode(dict(Forms(web.get("/monthly?month=2025-02")).actions["p-month"],
                                                                     mainnet_usd="abc")).encode(),
                                   {"Content-Type": "application/x-www-form-urlencoded"})[:2]
        assert status == 400 and b"Use a nonnegative decimal for Mainnet" in body


def test_the_dropped_reporting_and_development_section_leaves_no_trace(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        before = by_month(web)
        # Fields from the removed section are ignored, not stored or reported.
        web.post("/monthly?month=2025-03", "p-month", dict(reporting_hours="2", ai_additional_usd="120"))
        after = by_month(web)
        page = web.get("/monthly?month=2025-03").decode()
        printed = web.get("/download?kind=print").decode()
        annual = web.get("/download?kind=annual").decode().splitlines()[0]
    assert {m: [r[k] for k in (*MONEY, "net_usd")] for m, r in after.items()} == \
        {m: [r[k] for k in (*MONEY, "net_usd")] for m, r in before.items()}
    for header in (",".join(after["2025-03"]), annual):
        assert "development" not in header and "reporting_" not in header and "ai_" not in header, header
    for text in (page, printed):
        assert "Financial reporting and development" not in text and "Reporting and development" not in text
    assert 'name="reporting_hours"' not in page


def test_project_types_and_labels_use_neutral_names(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/monthly?month=2025-03").decode()
    assert '<option value="legal">Financial reporting</option>' in page
    assert '<option value="commercial">Other product work</option>' in page
    for word in ("dispute", "Legal", "Commercial"):
        assert word not in page, word


def test_the_printable_statement_names_missing_streams_and_price_rights_in_words(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        printed = web.get("/download?kind=print").decode()
    # The synthetic sources report no admission tickets or claim fees.
    assert "<li>claim_cost</li>" not in printed and "<li>vat</li>" not in printed
    assert "<li>Claim fees not known for every epoch</li>" in printed
    assert '{"' not in printed


def test_every_monthly_ledger_heading_is_written_out(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/monthly").decode()
    headings = re.findall(r'<th scope="col">([^<]*)</th>', page)
    assert "Hourly rate · USD" in headings
    assert not [h for h in headings if h.endswith((" usd", " sol"))], headings


FEBRUARY = dict(mainnet_usd="1000", testnet_usd="200", rpc_software_usd="0", other_usd="50",
                management_estimate_pct="20", workload_basis="weekly", weekly_hours="10")


def test_a_deposit_saved_through_the_month_form_lowers_operating_pnl(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        opened = web.get("/monthly?month=2025-02").decode()
        assert 'name="deposits_usd"' in opened and opened.count("Refundable deposits") == 1
        assert "(USD) (USD)" not in opened and "Refundable deposits (USD)" not in opened
        hint = "Money put up as a deposit or bond. Enter money returned with a minus sign."
        assert opened.count(hint) == 1
        # The hint sits right after the deposit input, before the next field, and the input points to it.
        block = opened[opened.index('name="deposits_usd"'):]
        assert block.index(hint) < block.index("<label>")
        assert 'aria-describedby="deposit-hint"' in opened and 'id="deposit-hint"' in opened
        start = opened.index('name="other_usd"', opened.index('"p-month"'))
        assert start < opened.index('name="deposits_usd"') < opened.index('name="management_usd"', start)
        web.post("/monthly?month=2025-02", "p-month", FEBRUARY)
        before = cells(web.get("/monthly").decode(), "2025-02")
        web.post("/monthly?month=2025-02", "p-month", dict(FEBRUARY, deposits_usd="2500"))
        page = web.get("/monthly").decode()
        after = cells(page, "2025-02")
    # Expenses 3,250 become 5,750 and operating PnL 5,750 becomes 3,250.
    assert (before[4], before[5]) == ("3,250.00", "+5,750.00")
    assert (after[4], after[5]) == ("5,750.00", "+3,250.00")
    assert "<th scope=\"col\">Refundable deposits</th>" in page and "Refundable: money put up or returned" in page
    assert "2,500.00" in page


def test_the_breakdown_has_no_deposit_column_when_none_were_entered(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        web.post("/monthly?month=2025-02", "p-month", FEBRUARY)
        page = web.get("/monthly").decode()
        web.post("/monthly?month=2025-02", "p-month", dict(FEBRUARY, deposits_usd="0"))
        zero = web.get("/monthly").decode()
        recurring = web.get("/monthly?edit=recurring").decode()
    assert "Refundable deposits" not in page
    assert '<th scope="col">Refundable deposits</th>' not in zero
    assert "deposits_usd" not in recurring and "Refundable deposits" not in recurring


def test_the_monthly_and_annual_downloads_list_deposits(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        web.post("/monthly?month=2025-02", "p-month", dict(FEBRUARY, deposits_usd="-2500"))
        header = web.get("/download?kind=monthly").decode().splitlines()[0].split(",")
        annual_header = web.get("/download?kind=annual").decode().splitlines()[0].split(",")
        monthly, annual = by_month(web), by_month(web, "annual")
    assert header[header.index("other_usd") + 1] == "deposits_usd"
    assert annual_header[annual_header.index("other_usd") + 1] == "deposits_usd"
    assert Decimal(monthly["2025-02"]["deposits_usd"]) == -2500
    assert Decimal(monthly["2025-03"]["deposits_usd"]) == 0
    # The year carries what its months carry; one blank-month deposit of 0 does not hide the entered one.
    assert Decimal(annual["2025"]["deposits_usd"]) == -2500


def section_starts(page, *anchors):
    return [page.index(f'id="{anchor}"') for anchor in anchors]


def test_the_ledger_puts_results_first_and_inputs_after(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        fresh = web.get("/monthly").decode()
        for month in MONTHS:
            web.post(f"/monthly?month={month}", "p-month", dict(mainnet_usd="10"))
        entered = web.get("/monthly").decode()
        web.post("/monthly", "p-recurring", dict(mainnet_usd="100"))
        recurring = web.get("/monthly").decode()
        editing = web.get("/monthly?edit=recurring").decode()
    # Nothing entered yet: the recurring form is what the months need, so it stays above them, open.
    months, = section_starts(fresh, "months")
    assert '<section class="panel" id="recurring">' in fresh and fresh.index('id="recurring"') < months
    # Every month has its own entry and nothing recurring is set: the form folds away after the results.
    order = section_starts(entered, "months", "earned-revenue", "expenses", "labor-scenarios", "recurring")
    assert order == sorted(order)
    assert re.search(r'<details[^>]* id="recurring"(?! open)', entered) and "Save recurring values" in entered
    assert '<section class="panel" id="earned-revenue">' in entered   # shown, not folded
    # Once set, the summary sits after the results too.
    order = section_starts(recurring, "months", "earned-revenue", "labor-scenarios", "recurring")
    assert order == sorted(order) and '<section class="panel" id="recurring">' in recurring
    # Editing keeps it in place: the form opens where the summary was.
    assert editing.index('id="labor-scenarios"') < editing.index('id="recurring"') and "Save recurring values" in editing


def test_earned_revenue_shows_sol_by_source_with_a_period_total(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/monthly").decode()
    start = page.index('id="earned-revenue"')
    section = page[start:page.index("</section>", start)]
    assert "<h2>Earned revenue · SOL</h2>" in section
    heads = [re.sub(r"<[^>]+>", "", h) for h in re.findall(r'<th scope="col">(.*?)</th>', section)]
    assert heads == ["Month", "Inflation", "MEV", "Leader", "Gross", "Vote fees", "Admission tickets", "Net", "Net USD"]
    rows = {re.sub(r"<[^>]+>", "", m): [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td>(.*?)</td>", r)]
            for m, r in re.findall(r'<tr[^>]*><th scope="row">(.*?)</th>(.*?)</tr>', section, re.S)}
    assert list(rows) == ["February 2025", "March 2025", "April 2025", "Period"]
    # The period's net is the months' nets added up, column by column.
    for column in (0, 6, 7):
        months = sum(Decimal(rows[name][column].replace(",", "")) for name in list(rows)[:-1])
        assert Decimal(rows["Period"][column].replace(",", "")) == months
