import json
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from validator_ledger import practical_finance as finance
from validator_ledger.dashboard_profile import InputError

D = Decimal


def entered(**changes):
    row = finance.default_month("2025-02")
    row.update(mainnet_usd="500", testnet_usd="100", management_usd="250", rpc_software_usd="40",
               other_usd="10", management_estimate_pct="20", monthly_hours="12", weekly_hours="2",
               annual_hours="2000", weeks_per_year="48", one_off_hours="2", project_hours="8",
               project_scope="validator", project_allocation_pct="25")
    row.update(changes)
    return row


def test_invoice_management_workload_and_four_break_even_controls():
    # 900 of invoices on 3,900 net gives 3,000. 12 recurring + 2 migration + 2 allocated = 16 h.
    # At 150,000 / 2,000 paid hours, labor costs 1,200. Capacity: 40 h/month, 10 h/working week.
    out = finance.calculate_month(entered(), "3900", gross_usd="4500")
    assert out["gaps"] == []
    assert out["management_status"] == "actual"
    assert out["actual_expenses_usd"] == out["known_expenses_usd"] == 900
    assert (out["operating_surplus_usd"], out["labor_hours"], out["labor_value_usd"],
            out["economic_profit_usd"]) == (3000, 16, 1200, 1800)
    assert (out["hourly_rate_usd"], out["break_even_hours_month"], out["break_even_hours_week"],
            out["break_even_annual_usd"]) == (75, 40, 10, 375000)
    # Only the selected workload and salary are valued; there is no fixed-salary comparison.
    assert "sensitivity" not in out


def test_rate_and_workload_selected_independently():
    daily = entered(workload_basis="weekly", compensation_basis="day", hours_per_day="6", day_rate_usd="600")
    out = finance.calculate_month(daily, "3900")
    assert (out["hourly_rate_usd"], out["labor_hours"], out["economic_profit_usd"]) == (100, 12, 1800)
    annual = dict(daily, compensation_basis="annual", annual_salary_usd="96000", annual_hours="",
                  full_time_hours_week="40")
    # 96,000 / (48 × 40) = 50/hour applied to the same 12 hours.
    out = finance.calculate_month(annual, "3900")
    assert (out["hourly_rate_usd"], out["labor_value_usd"]) == (50, 600)
    out = finance.calculate_month(dict(annual, compensation_basis="hourly", hourly_usd="60"), "3900")
    assert (out["hourly_rate_usd"], out["labor_value_usd"]) == (60, 720)


def test_unknown_expense_confirmed_zero_and_missing_historical_price():
    row = entered(mainnet_usd="", management_usd="0")
    out = finance.calculate_month(row, "3900", gross_usd="4500")
    assert out["management_status"] == "actual"
    assert out["known_expenses_usd"] == 150
    assert out["operating_subtotal_usd"] == 3750
    assert out["missing_expenses"] == ["mainnet_usd"]
    assert out["operating_surplus_usd"] is out["economic_profit_usd"] is out["break_even_hours_month"] is None
    out = finance.calculate_month(dict(row, mainnet_usd="0"), None)
    assert not out["missing_expenses"]
    assert out["operating_surplus_usd"] is out["operating_subtotal_usd"] is None
    assert out["labor_value_usd"] == 1200


def test_fallback_management_and_missing_basis():
    row = entered(management_usd="")
    out = finance.calculate_month(row, "3900", gross_usd="4500")
    assert out["management_cost_usd"] == 900
    assert out["management_status"] == "estimated"
    assert (out["actual_expenses_usd"], out["known_expenses_usd"], out["economic_profit_usd"]) == (650, 1550, 1150)
    out = finance.calculate_month(row, "3900")
    assert out["management_cost_usd"] is out["economic_profit_usd"] is None
    out = finance.calculate_month(dict(row, management_estimate_pct="0"), "3900")
    assert out["management_cost_usd"] == 0 and out["management_status"] == "estimated"


@pytest.mark.parametrize("scope", ["commercial", "legal", "unattended"])
def test_excluded_project_time(scope):
    out = finance.calculate_month(entered(project_scope=scope, project_allocation_pct="100"), "3900")
    assert out["labor_hours"] == 14
    assert out["economic_profit_usd"] == 1950


@pytest.mark.parametrize("scope", ["unclassified", "validator"])
def test_undeclared_project_allocation_withholds_only_labor(scope):
    out = finance.calculate_month(entered(project_scope=scope, project_allocation_pct=""), "3900")
    assert out["labor_hours"] is out["economic_profit_usd"] is out["break_even_annual_usd"] is None
    assert out["operating_surplus_usd"] == 3000 and out["break_even_hours_month"] == 40
    assert out["gaps"]


def test_break_even_zero_inputs_preexisting_loss_and_missing_workload():
    row = entered(monthly_hours="0", one_off_hours="", project_hours="", compensation_basis="hourly", hourly_usd="0")
    out = finance.calculate_month(row, "1000")
    assert out["labor_value_usd"] == 0 and out["economic_profit_usd"] == 100
    assert out["break_even_hours_month"] is out["break_even_annual_usd"] is None
    out = finance.calculate_month(dict(row, monthly_hours="10", hourly_usd="80"), "800")
    assert out["economic_profit_usd"] == -900
    assert out["break_even_hours_month"] is out["break_even_annual_usd"] is None
    out = finance.calculate_month(dict(row, monthly_hours="", hourly_usd="50"), "1000")
    assert out["labor_hours"] is out["economic_profit_usd"] is None
    assert out["break_even_hours_month"] == 2
    out = finance.calculate_month(dict(row, monthly_hours="10", hourly_usd="80"), "900")
    assert out["break_even_hours_month"] == out["break_even_annual_usd"] == 0


def test_atomic_month_edits_merge_and_keep_private_references(tmp_path):
    root = tmp_path / "synthetic"
    finance.save_month(root, entered(evidence="invoice-Feb.pdf", notes="=sum(A:B)",
                                     responsibilities="Monitor announcements, upgrade clients\nRespond to incidents",
                                     labor_evidence="'worklog.txt"))
    finance.save_month(root, {"month": "2025-02", "mainnet_usd": "501.25"})
    finance.save_month(root, {"month": "2025-02", "other_usd": "0"})
    saved = finance.read_months(root)
    assert set(saved) == {"2025-02"}
    assert (saved["2025-02"]["mainnet_usd"], saved["2025-02"]["evidence"]) == ("501.25", "invoice-Feb.pdf")
    assert saved["2025-02"]["notes"] == "=sum(A:B)" and saved["2025-02"]["labor_evidence"] == "'worklog.txt"
    assert finance.calculate_month(saved["2025-02"], "3900")["known_expenses_usd"] == Decimal("891.25")
    if os.name != "nt":   # mode bits mean nothing on Windows
        assert root.stat().st_mode & 0o077 == (root / finance.FILENAME).stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError):
        finance.save_month(root, {"month": "2025-02", "other_usd": "-5"})
    assert finance.read_months(root) == saved


def test_partial_concurrent_edits_preserve_unrelated_values(tmp_path):
    root = tmp_path / "synthetic"
    finance.save_month(root, entered())
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda kv: finance.save_month(root, {"month": "2025-02", **kv}),
                      ({"other_usd": "5"}, {"project_hours": "10"})))
    row = finance.read_months(root)["2025-02"]
    assert (row["other_usd"], row["project_hours"], row["mainnet_usd"]) == ("5", "10", "500")


def test_dated_foreign_invoice_replaces_total_and_preserves_originals(tmp_path):
    root = tmp_path / "synthetic"
    finance.save_month(root, entered(evidence="Separate mainnet and software invoices"))
    fields = dict(month="2025-02", expense_field="management_usd", currency="CHF", amount="80.25",
                  invoice_date="2025-02-20", usd_per_unit="1.10", evidence="Fictional invoice and its CHF fixing")
    row = finance.save_converted_expense(root, fields)
    first = row["conversion_receipts"]["management_usd"]
    # CHF 80.25 × 1.10 = USD 88.275, booked as 88.28. This is the entire category.
    assert row["management_usd"] == "88.28"
    assert row["evidence"] == "Separate mainnet and software invoices"
    assert finance.calculate_month(row, "3900", gross_usd="4500")["management_cost_usd"] == Decimal("88.28")
    archive = root / finance.FX_DIRECTORY
    raw = json.loads((archive / first["sha256"]).read_bytes())
    assert raw["amount"] == "80.25" and raw["usd_per_unit"] == "1.10" and raw["evidence"] == fields["evidence"]
    revised = finance.save_converted_expense(root, dict(fields, amount="90.00", evidence="Revised fictional invoice"))
    second = revised["conversion_receipts"]["management_usd"]
    assert revised["management_usd"] == "99.00" and len(list(archive.iterdir())) == 2
    assert second["sha256"] != first["sha256"]
    assert finance.save_month(root, {"month": "2025-02", "other_usd": "8"})["conversion_receipts"] == revised["conversion_receipts"]
    overridden = finance.save_month(root, {"month": "2025-02", "management_usd": "95"})
    assert finance.conversion_receipts(overridden) == {} and (archive / second["sha256"]).is_file()
    for bad in (dict(currency="SOL"), dict(usd_per_unit="0"), dict(currency="JPY"), dict(evidence="")):
        with pytest.raises(ValueError):
            finance.save_converted_expense(root, dict(fields, **bad))


@pytest.mark.parametrize("changes", [dict(project_allocation_pct="101"), dict(annual_hours="0"),
                                     dict(hourly_usd="NaN"), dict(testnet_usd="-3"), dict(month="2025-13")])
def test_invalid_inputs_rejected(changes):
    with pytest.raises(ValueError):
        finance.calculate_month(entered(**changes), "2500")


RECURRING = dict(mainnet_usd="1000", testnet_usd="200", rpc_software_usd="0", other_usd="50",
                 management_estimate_pct="20", workload_basis="weekly", weekly_hours="10")


def month(**changes):
    return dict(finance.default_month("2025-02"), **changes)


def private(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir(mode=0o700)
    return root


def test_recurring_values_round_trip_and_a_blank_save_clears_them(tmp_path):
    root = private(tmp_path)
    assert finance.read_recurring(root) == {}
    saved = finance.save_recurring(root, RECURRING)
    assert set(saved) == set(finance.RECURRING_FIELDS)
    assert saved["mainnet_usd"] == "1000" and saved["compensation_basis"] == "central" and saved["management_usd"] == ""
    assert finance.read_recurring(root) == saved
    assert json.loads((root / finance.RECURRING_FILE).read_text()) == {"version": 1, "values": saved}
    assert finance.save_recurring(root, {}) == {} and finance.read_recurring(root) == {}


def test_recurring_values_reject_two_management_forms_bad_amounts_and_bad_files(tmp_path):
    root = private(tmp_path)
    with pytest.raises(finance.InputError, match="percentage or a fixed amount, not both"):
        finance.save_recurring(root, dict(management_usd="500", management_estimate_pct="20"))
    with pytest.raises(finance.InputError, match="nonnegative decimal"):
        finance.save_recurring(root, dict(mainnet_usd="-1"))
    assert finance.read_recurring(root) == {}
    for body in ("{", "[]", '{"version": 2, "values": {}}', '{"version": 1, "values": {"notes": "x"}}'):
        (root / finance.RECURRING_FILE).write_text(body)
        with pytest.raises(finance.InputError, match="monthly-recurring.json"):
            finance.read_recurring(root)


def test_a_month_is_unchanged_without_recurring_values():
    row = entered()
    assert finance.effective_month(row, {}) == (row, [])


def test_blank_costs_use_recurring_values_and_an_entered_zero_wins():
    row, used = finance.effective_month(month(mainnet_usd="1200", testnet_usd="0"), finance.recurring_values(RECURRING))
    assert [row[k] for k in ("mainnet_usd", "testnet_usd", "rpc_software_usd", "other_usd")] == ["1200", "0", "0", "50"]
    assert (row["management_usd"], row["management_estimate_pct"]) == ("", "20")
    assert (row["workload_basis"], row["weekly_hours"]) == ("weekly", "10")
    assert used == ["management", "rpc_software_usd", "other_usd", "operator_time"]


@pytest.mark.parametrize("own, recurring, expected", [
    (dict(management_usd="1500"), dict(management_estimate_pct="20"), ("1500", "", False)),
    (dict(management_usd="0"), dict(management_estimate_pct="20"), ("0", "", False)),
    (dict(management_estimate_pct="15"), dict(management_usd="900"), ("", "15", False)),
    (dict(), dict(management_usd="900"), ("900", "", True)),
    (dict(), dict(management_estimate_pct="20"), ("", "20", True)),
])
def test_management_fee_precedence(own, recurring, expected):
    row, used = finance.effective_month(month(**own), finance.recurring_values(recurring))
    assert (row["management_usd"], row["management_estimate_pct"], "management" in used) == expected


def test_a_months_own_percentage_never_falls_through_to_a_recurring_amount():
    row, used = finance.effective_month(month(management_estimate_pct="15"), finance.recurring_values(dict(management_usd="900")))
    out = finance.calculate_month(row, None, gross_usd=None)
    assert out["management_cost_usd"] is None and out["management_status"] == "unavailable" and used == []


def test_operator_time_follows_recurring_values_as_one_block():
    recurring = finance.recurring_values(dict(workload_basis="weekly", weekly_hours="10",
                                              compensation_basis="hourly", hourly_usd="80"))
    row, used = finance.effective_month(month(one_off_hours="3"), recurring)
    assert used == ["operator_time"]
    assert [row[k] for k in ("workload_basis", "weekly_hours", "compensation_basis", "hourly_usd", "one_off_hours")] == [
        "weekly", "10", "hourly", "80", "3"]
    own = month(monthly_hours="60", compensation_basis="hourly", hourly_usd="50")
    assert finance.own_time(own) and finance.effective_month(own, recurring) == (own, [])
    touched = month(compensation_basis="upper")     # options changed, hours blank: still the month's own block
    assert finance.effective_month(touched, recurring) == (touched, [])
    assert not finance.own_time(month(mainnet_usd="5"))


def test_saving_a_month_keeps_following_recurring_time_unless_it_differs():
    recurring = finance.recurring_values(dict(workload_basis="weekly", weekly_hours="10"))
    shown = {k: recurring[k] for k in finance.RECURRING_LABOR}
    blank = {k: finance.DEFAULTS.get(k, "") for k in finance.RECURRING_LABOR}
    assert finance.settle_time(dict(shown, mainnet_usd="5"), recurring) == dict(blank, mainnet_usd="5")
    assert finance.settle_time(dict(shown, weekly_hours="10.0"), recurring) == blank
    changed = dict(shown, weekly_hours="12")
    assert finance.settle_time(changed, recurring) == changed
    assert finance.settle_time(dict(changed, use_recurring_time="yes"), recurring) == blank
    assert finance.settle_time(changed, {}) == changed
    assert finance.settle_time(dict(mainnet_usd="5"), recurring) == dict(mainnet_usd="5")


def test_a_recurring_month_gives_the_hand_worked_figures():
    # 1,000 + 200 + 0 + 50 + 20% of 10,000 = 3,250. 10 h a week × 52 / 12 × 150,000 / 2,080 = 3,125.
    row, _ = finance.effective_month(month(), finance.recurring_values(RECURRING))
    out = finance.calculate_month(row, "9000", gross_usd="10000")
    assert (out["known_expenses_usd"], out["operating_surplus_usd"], out["labor_value_usd"],
            out["economic_profit_usd"]) == (3250, 5750, 3125, 2625)
    assert out["management_status"] == "estimated" and out["actual_expenses_usd"] == 1250


def test_validation_errors_name_their_field():
    from validator_ledger.dashboard_profile import InputError

    def field_of(call, fields):
        with pytest.raises(InputError) as caught:
            call(fields)
        return caught.value.field

    assert field_of(finance._row, dict(month="2025-02", mainnet_usd="12x")) == "mainnet_usd"
    assert field_of(finance._row, dict(month="2025-02", weekly_hours="200")) == "weekly_hours"
    assert field_of(finance._row, dict(month="2025-02", workload_basis="sometimes")) == "workload_basis"
    assert field_of(finance.recurring_values, dict(management_usd="500", management_estimate_pct="20")) == "management_usd"
    receipt = dict(month="2025-02", expense_field="mainnet_usd", currency="EUR", invoice_date="2025-02-03",
                   usd_per_unit="1.1", evidence="Synthetic invoice")
    assert field_of(finance._currency_receipt, dict(receipt, amount="-5")) == "amount"
    assert field_of(finance._currency_receipt, dict(receipt, amount="5", evidence="")) == "evidence"
    assert field_of(finance._currency_receipt, dict(receipt, amount="5", invoice_date="2999-01-01")) == "invoice_date"


def test_a_deposit_is_a_signed_cost_that_blank_leaves_out():
    base = dict(month="2025-03", mainnet_usd="100", testnet_usd="0", management_usd="0", rpc_software_usd="0", other_usd="0")
    put = finance.calculate_month(dict(base, deposits_usd="4000"), "10000")
    back = finance.calculate_month(dict(base, deposits_usd="-4000"), "10000")
    none = finance.calculate_month(base, "10000")
    assert put["known_expenses_usd"] == D("4100") and put["operating_surplus_usd"] == D("5900")
    assert back["known_expenses_usd"] == D("-3900") and back["operating_surplus_usd"] == D("13900")
    assert none["missing_expenses"] == [] and none["deposits_usd"] == 0 and none["deposit_source"] == ""


def test_own_entry_replaces_the_bond_figure_and_zero_counts():
    base = dict(month="2025-03", mainnet_usd="0", testnet_usd="0", management_usd="0", rpc_software_usd="0", other_usd="0")
    bond = finance.calculate_month(base, "100", bond_usd=D("40"))
    assert bond["known_expenses_usd"] == D("40") and bond["deposit_source"] == "bond"
    zero = finance.calculate_month(dict(base, deposits_usd="0"), "100", bond_usd=D("40"))
    assert zero["known_expenses_usd"] == 0 and zero["deposit_source"] == "entered"
    unknown = finance.calculate_month(base, "100", bond_usd=None)
    assert unknown["operating_surplus_usd"] is None and "Missing Refundable deposits (USD)." in unknown["gaps"]


def test_deposits_leave_break_even_unchanged():
    base = dict(month="2025-03", mainnet_usd="0", testnet_usd="0", management_usd="0", rpc_software_usd="0",
                other_usd="0", workload_basis="weekly", weekly_hours="10")
    plain = finance.calculate_month(base, "5000")
    refund = finance.calculate_month(dict(base, deposits_usd="-2000"), "5000")
    assert refund["break_even_hours_month"] == plain["break_even_hours_month"]
    assert refund["operating_surplus_usd"] == D("7000")
    assert refund["economic_profit_usd"] == plain["economic_profit_usd"] + D("2000")


def test_a_deposit_rejects_text_and_is_never_recurring():
    with pytest.raises(InputError):
        finance._row(dict(month="2025-03", deposits_usd="-1e3"))
    assert "deposits_usd" not in finance.RECURRING_FIELDS
    assert "deposits_usd" not in finance.EXPENSE_FIELDS


def test_recurring_values_do_not_carry_a_deposit():
    own = finance.default_month("2025-03")
    recurring = finance.recurring_values(dict(mainnet_usd="50"))
    out, used = finance.effective_month(own, recurring)
    assert used == ["mainnet_usd"]
    assert out["deposits_usd"] == ""


def test_deposits_stay_out_of_the_invoice_total():
    base = dict(month="2025-03", mainnet_usd="100", testnet_usd="0", management_usd="0", rpc_software_usd="0", other_usd="0")
    back = finance.calculate_month(dict(base, deposits_usd="-4000"), "10000")
    assert back["actual_expenses_usd"] == D("100") and back["known_expenses_usd"] == D("-3900")
