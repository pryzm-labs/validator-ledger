"""The Monthly ledger page: every month on one screen, with one month open for editing inside the table."""
from decimal import Decimal

from . import practical_finance as finance
from . import practical_statement as model
from .allocation import months
from .dashboard_html import (button, grid, MONTH_PICKER_SCRIPT, PAGE_SWAP_SCRIPT, esc, form, submit_for, input_field as field, page_destination, scroll_table, status_label,
                             select_field as select, table_note)
from .dashboard_profile import InputError
from .practical_bond_pages import bond_area, bond_list, bond_state, month_notes, still_held, touched
from .practical_dashboard import (MISSING_LABELS, invoices_missing, fmt, heading, management_cell, view_line,
                                  month_label, monthly_url, net_cell, panel, pnl_amount, result_cells, summary_table, table)

# Every form lists costs in this order: the four infrastructure costs, then management.
INFRASTRUCTURE = ("mainnet_usd", "testnet_usd", "rpc_software_usd", "other_usd")
COST_ORDER = (*INFRASTRUCTURE, "management_usd")
COST_LABELS = dict(zip(COST_ORDER, ("Mainnet", "Testnet", "RPC and software", "Other expenses", "Management invoice")))
MONEY = {"annual_salary_usd", "hourly_usd", "day_rate_usd"}
INCOMPLETE = '<span class="muted">Incomplete</span>'
BOND_NOTE = "Phase bond, posted on chain"
UNCONFIRMED_NOTE = "Phase bond found, not confirmed"


def alert(message):
    return f'<p class="notice" role="alert">{esc(message)}</p>' if message else ""


def typed(entered, action, names):
    """What a rejected submission of this form carried, limited to the form's own fields."""
    if not entered or entered.get("action") != action:
        return {}
    return {key: entered[key] for key in names if isinstance(entered.get(key), str)}


def edit_field(entry, k):
    if k in finance.FIELD_OPTIONS:
        return select(heading(k), k, [(o, finance.OPTION_LABELS.get(o) or o.replace("_", " ").capitalize()) for o in finance.FIELD_OPTIONS[k]], entry.get(k, ""))
    is_text = k in ("notes", "evidence", "responsibilities", "labor_evidence")
    return field(heading(k), k, entry.get(k, ""), "text" if is_text else "decimal")


def time_fields(entry):
    """Hours and the rate that values them. The stylesheet shows only the fields the two selections use."""
    pay_options = [(k, f"${amount:,.0f}/year · {k.capitalize()}") for k, amount in finance.BENCHMARKS.items()]
    pay_options += [("annual", "Custom annual salary"), ("hourly", "Hourly rate"), ("day", "Contractor day rate")]
    return ('<div class="field-grid operator-core">'
            + select("Record hours by", "workload_basis", (("monthly", "Month"), ("weekly", "Working week")),
                     entry["workload_basis"])
            + field("Hours per month", "monthly_hours", entry["monthly_hours"], "decimal")
            + field("Hours per working week", "weekly_hours", entry["weekly_hours"], "decimal")
            + select("Value your time at", "compensation_basis", pay_options, entry["compensation_basis"])
            + field("Annual salary", "annual_salary_usd", entry["annual_salary_usd"], "decimal", unit="USD")
            + field("Hourly rate", "hourly_usd", entry["hourly_usd"], "decimal", unit="USD")
            + field("Contractor day rate", "day_rate_usd", entry["day_rate_usd"], "decimal", unit="USD")
            + field("Hours per contractor day", "hours_per_day", entry["hours_per_day"], "decimal") + '</div>')


def schedule_fields(entry):
    return grid(*(edit_field(entry, k) for k in ("full_time_hours_week", "weeks_per_year", "annual_hours")))


def one_off_fields(entry):
    return grid(*(edit_field(entry, k) for k in ("one_off_hours", "project_hours", "project_scope", "project_allocation_pct",
                                                 "responsibilities", "labor_evidence")))


def operator_inputs(entry):
    return ('<h3>Operator time</h3>' + time_fields(entry)
            + '<details class="input-disclosure"><summary>Schedule, one-off work and notes</summary>'
            + '<h4>Working schedule</h4>' + schedule_fields(entry)
            + '<h4>Additional work this month</h4>' + one_off_fields(entry) + '</details>')


def number(text):
    value = f"{Decimal(text):,f}"
    return value.rstrip("0").rstrip(".") if "." in value else value


def time_summary(values):
    """Recurring operator time in one line, such as 10 h per working week at $150,000/year."""
    weekly = values["workload_basis"] == "weekly"
    hours = values["weekly_hours" if weekly else "monthly_hours"]
    basis = values["compensation_basis"]
    amount = {"annual": values["annual_salary_usd"], "hourly": values["hourly_usd"], "day": values["day_rate_usd"]}.get(basis)
    if basis in finance.BENCHMARKS:
        rate = f"${finance.BENCHMARKS[basis]:,.0f}/year"
    elif not amount:
        rate = "a rate not set"
    else:
        rate = (f"${Decimal(amount):,.0f}/year" if basis == "annual" else
                f"${Decimal(amount):,.2f}/{'hour' if basis == 'hourly' else 'day'}")
    return (f"{number(hours)} h per {'working week' if weekly else 'month'}" if hours else "Hours not set") + " at " + rate


def recurring_summary(values):
    def money(key):
        return f"${Decimal(values[key]):,.2f}" if values[key] else "Not set"

    fee = (f"{number(values['management_estimate_pct'])}% of gross revenue" if values["management_estimate_pct"] else
           f"{money('management_usd')} each month" if values["management_usd"] else "Not set")
    pairs = [("Mainnet", money("mainnet_usd")), ("Testnet", money("testnet_usd")),
             ("RPC and software", money("rpc_software_usd")), ("Other", money("other_usd")), ("Management fee", fee),
             ("Operator time", time_summary(values) if finance.own_time(values) else "Not set")]
    return '<dl class="recurring-summary">' + ''.join(
        f'<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>' for label, value in pairs) + '</dl>'


def fill_source(inputs):
    """The latest month whose own costs or time could start the recurring values."""
    for month in sorted(inputs, reverse=True):
        row = inputs[month]
        if any(row[key] for key in (*INFRASTRUCTURE, "management_estimate_pct")) or finance.own_time(row):
            return month
    return ""


def recurring_fields(values):
    """The recurring form's inputs, without its buttons. Setup shows them too."""
    return ('<p class="hint">Costs are per month. Blank means unknown; enter 0 for none.</p>'
            '<div class="field-grid expense-inputs">'
            + ''.join(field(COST_LABELS[key], key, values[key], "decimal", unit="USD") for key in INFRASTRUCTURE) + '</div>'
            + '<div class="field-grid expense-inputs">'
            + field("Fixed management amount", "management_usd", values["management_usd"], "decimal", unit="USD")
            + field("Management fee (of gross revenue)", "management_estimate_pct", values["management_estimate_pct"],
                    "decimal", unit="%")
            + '</div><p class="hint">Enter one. A month’s own invoice replaces either.</p>'
            + '<h3>Operator time</h3>' + time_fields(values)
            + '<details class="input-disclosure"><summary>Working schedule</summary>' + schedule_fields(values) + '</details>'
            + '<p class="hint">Changes apply to every month without its own entry, including earlier months.</p>')


def recurring_form(values, *, editing, fill="", error=""):
    body = (recurring_fields(values) + '<div class="actions">' + button("Save recurring values")
            + ('<a class="secondary-action" href="/monthly#recurring" data-swap="#recurring">Cancel</a>' if editing else '')
            + '</div>')
    intro = "" if editing else ('<p>Enter what is the same most months. A month uses these unless you enter something '
                                'different for it.</p>')
    if fill:
        intro += (f'<p><a href="/monthly?edit=recurring&amp;from={esc(fill)}#recurring">'
                  f'Fill from {esc(month_label(fill))}</a></p>')
    return intro + form("p-recurring", body, refill_values=False, swap=SAVE_SWAP)


def recurring_needed(rows, query, recurring, error=""):
    """Whether the recurring form belongs above the months: unset while a month has nothing entered. Editing keeps
    it where it was, so the page does not jump; a refused save shows above the months."""
    if error:
        return True
    return not recurring and (not rows or any(month_status(row)[0] == "Not started" for row in rows))


def recurring_panel(root, rows, query, recurring, *, entered=None, error="", folded=False):
    """Recurring costs and time: a summary once set, the form while unset or being edited. Folded when no month
    uses it: every month has its own entry and nothing recurring is set."""
    blank = {key: finance.DEFAULTS.get(key, "") for key in finance.RECURRING_FIELDS}
    editing = query.get("edit") == "recurring"
    if recurring and not editing:
        used = sum(bool(row["recurring_inputs"]) for row in rows)
        saved = 'Recurring values saved. ' if query.get("saved") == "recurring" else ''
        body = (recurring_summary(recurring)
                + f'<p class="hint" role="status">{saved}Used by {used} of {len(rows)} months.</p>'
                + '<a class="secondary-action" href="/monthly?edit=recurring#recurring" data-swap="#recurring">Edit</a>')
    else:
        inputs = finance.read_months(root)
        values = dict(blank, **recurring)
        source = query.get("from", "")
        if not recurring and source in inputs:
            values.update({key: inputs[source][key] for key in (*INFRASTRUCTURE, "management_estimate_pct")})
            if finance.own_time(inputs[source]):
                values.update({key: inputs[source][key] for key in finance.RECURRING_LABOR})
        again = typed(entered, "p-recurring", finance.RECURRING_FIELDS)
        values.update(again)
        body = recurring_form(values, editing=bool(recurring), fill="" if recurring else fill_source(inputs),
                              error=error if again else "")
    if folded:
        return f'<details id="recurring"><summary>Recurring costs and time · not set</summary>{body}</details>'
    return f'<section class="panel" id="recurring"><h2>Recurring costs and time</h2>{body}</section>'


def missing_inputs(row):
    """The costs and time the operator has still to enter for a month."""
    items = [MISSING_LABELS[key] for key in row["missing_expenses"]]
    if row["labor_value_usd"] is None:
        items.append("Operator time")
    return items


def month_status(row):
    """The month's status and, when inputs are missing, what they are."""
    if row["operating_surplus_usd"] is not None and row["economic_profit_usd"] is not None:
        return "Complete", []
    if not row["recurring_inputs"] and not row["entered_inputs"]:
        return "Not started", []
    items = missing_inputs(row)
    if row["net_usd"] is None:
        items.append("Revenue in USD")
    return ("Missing: " + ", ".join(items) if len(items) <= 3 else f"Missing {len(items)} inputs"), items


def month_source(row):
    recurring, entered = row["recurring_inputs"], row["entered_inputs"]
    if recurring and entered:
        return "Recurring + entered"
    return "Recurring" if recurring else "Entered" if entered else ""


def status_cell(row):
    text, items = month_status(row)
    if text == "Complete":
        return esc(text)
    # The words above are data that code compares; the label is only how the page shows them.
    if text == "Not started":
        # Notes or one-off hours alone leave the words unchanged, but the month has been begun.
        return status_label("partial", "in progress") if row.get("own_entry") else status_label("absent", "not started")
    # Some inputs are in: a short label that never widens the table, with the full list in its note.
    return status_label("partial", f"{len(items)} missing") + table_note("\n".join(items))


def source_cell(row):
    text = month_source(row)
    if not text:
        return fmt(None, "source")
    if "+" in text:
        return esc(text) + table_note("Recurring: " + ", ".join(row["recurring_inputs"])
                                      + "\nEntered: " + ", ".join(row["entered_inputs"]))
    return esc(text)


def expenses_cell(row, unconfirmed=False):
    missing = row["missing_expenses"]
    # A month with its own deposit keeps it whatever the bond, so the bond can't change it.
    found = table_note(UNCONFIRMED_NOTE) if unconfirmed and row.get("deposit_source") != "entered" else ""
    if invoices_missing(row):
        return fmt(None, "known_expenses_usd") + found
    cell = fmt(row["known_expenses_usd"], "known_expenses_usd")
    if missing:
        cell += table_note("Known costs only. Missing " + ", ".join(MISSING_LABELS[key] for key in missing))
    return cell + found


# Opening a month also refreshes the view switch, which remembers the open month. It is the same height either way.
MONTH_SWAP = "#months,#monthly-options"
# A save answers with the whole page: every total, status and form stamp on it may have changed.
SAVE_SWAP = ".page"


def months_table(rows, recorded, *, open_month="", editor="", pending=(), in_period=None, unconfirmed=()):
    estimated = rows is not recorded
    if in_period is not None:
        # During a fetch the saved statement can still hold months the new period dropped.
        rows, recorded = ([row for row in group if row["month"] in in_period] for group in (rows, recorded))
    heads = ["Month", "Status", "Source", *(("Recorded net", "Estimated net") if estimated else ("Net protocol",)),
             "Expenses", heading("operating_surplus_usd"), "Operator time", heading("economic_profit_usd")]
    original = {row["month"]: row for row in recorded}
    body = ""
    # Fetched months and months still to fetch, in date order.
    for month, row in sorted([(row["month"], row) for row in rows] + [(month, None) for month in pending],
                             key=lambda item: item[0]):
        name = esc(month_label(month))
        name = f'<a href="{esc(monthly_url(month))}" aria-label="Edit {name}" data-swap="{MONTH_SWAP}">{name}</a>'
        current = ' class="is-open"' if month == open_month else ''
        if row is None:
            # In the reporting period but not in the saved statement yet: its inputs can be entered ahead of the fetch.
            cells = f'<td colspan="{len(heads) - 1}">' + status_label("absent", "revenue not fetched yet") + '</td>'
        else:
            operating, economic = result_cells(row)
            values = [status_cell(row), source_cell(row)]
            if estimated:
                values.append(fmt(original[month]["net_usd"], "net_usd"))
            values += [net_cell(row), expenses_cell(row, month in unconfirmed), operating, fmt(row["labor_value_usd"], "labor_value_usd"),
                       economic]
            cells = ''.join(f'<td>{cell}</td>' for cell in values)
        body += f'<tr id="month-{esc(month)}"{current}><th scope="row">{name}</th>' + cells + '</tr>'
        if month == open_month:
            body += f'<tr class="month-editor"><td colspan="{len(heads)}"><div class="editor-body">{editor}</div></td></tr>'
    if not body:
        return '<p class="hint">No months in the reporting period.</p>'
    total = model.rollup(rows, lambda r: "Period")[0] if rows else {}

    def amount(value, pnl=False):
        # A period total needs every month; one unknown month leaves it incomplete.
        return INCOMPLETE if value is None or pending else pnl_amount(value) if pnl else fmt(value, "period_usd")

    period = ["", ""]
    if estimated:
        period.append(amount(model.complete_sum(row["net_usd"] for row in recorded)))
    expenses = None if any(row["missing_expenses"] for row in rows) else total.get("known_expenses_usd")
    period += [amount(total.get("net_usd")), amount(expenses), amount(total.get("operating_surplus_usd"), True),
               amount(total.get("labor_value_usd")), amount(total.get("economic_profit_usd"), True)]
    body += ('<tr class="period-total" id="month-period"><th scope="row">Period</th>'
             + ''.join(f'<td>{cell}</td>' for cell in period) + '</tr>')
    head = ''.join(f'<th scope="col">{esc(name)}</th>' for name in heads)
    return ('<div class="period-table months-table">'
            + scroll_table(f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>', heads, "Months") + '</div>')


def deposit_field(entry, bond=""):
    """The refundable deposit input with its hint kept beside it, for screen readers too. A blank field shows the bond figure."""
    hint = "deposit-hint"
    bond = f" {esc(bond)}" if bond and not entry[finance.DEPOSIT_FIELD] else ""
    return ('<div class="field-with-hint">'
            + field("Refundable deposits", finance.DEPOSIT_FIELD, entry[finance.DEPOSIT_FIELD], "decimal", unit="USD",
                    described_by=hint)
            + f'<p class="hint" id="{hint}">Money put up as a deposit or bond. Enter money returned with a minus sign.'
            + bond + '</p></div>')


def bond_hint(row):
    """What a blank Refundable deposits field uses in this month, when that is a confirmed Phase bond."""
    if not row or row["deposit_source"] == "entered":
        return ""
    if row["deposits_usd"] is None:
        return "Blank uses the Phase bond, whose value is unknown."
    return f"Blank uses the Phase bond: {row['deposits_usd']:,.2f}" if row["deposit_source"] == "bond" else ""


def month_form(month, entry, *, recurring=None, entered=None, error="", bond=""):
    """The editor for one month: its costs, operator time and optional reporting work, then a currency conversion."""
    recurring = recurring or {}
    stored_time = finance.own_time(entry)
    again = typed(entered, "p-month", finance.FIELD_LABELS) if (entered or {}).get("month") == month else {}
    entry = dict(entry, **again)
    # A blank field follows the recurring value, shown as its hint. The fee follows only when the month has neither form of it.
    hints = {key: f"Recurring {Decimal(recurring[key]):,.2f}" for key in INFRASTRUCTURE
             if recurring.get(key) and not entry[key]}
    if not entry["management_usd"] and not entry["management_estimate_pct"]:
        if recurring.get("management_usd"):
            hints["management_usd"] = f"Recurring {Decimal(recurring['management_usd']):,.2f}"
        elif recurring.get("management_estimate_pct"):
            hints["management_estimate_pct"] = "Recurring " + number(recurring["management_estimate_pct"])
            hints["management_usd"] = f"Recurring {number(recurring['management_estimate_pct'])}% fee"
    hint = "Blank uses the recurring value. Enter 0 for none." if recurring else "Enter 0 to confirm no expense. Blank means unknown."
    if recurring and finance.own_time(recurring):
        # A month following the recurring time shows it in the fields; what was just typed is shown as typed.
        shown = entry if stored_time or again else dict(entry, **{key: recurring[key] for key in finance.RECURRING_LABOR})
        differs = stored_time or not finance.same_time(shown, recurring)
        ticked = " checked" if again and (entered or {}).get("use_recurring_time") == "yes" else ""
        restore = (f'<label class="check"><input type="checkbox" name="use_recurring_time" value="yes"{ticked}> '
                   'Use the recurring time again</label>' if stored_time else '')
        if not stored_time:
            # Echo the block first shown, so a save that leaves it alone is never stored as the month's own.
            echo = (entered or {}).get("time_shown", "") if again else finance.time_echo(shown)
            restore += f'<input type="hidden" name="time_shown" value="{esc(echo)}">'
        time = ('<h3>Operator time</h3>'
                f'<p class="recurring-line">Recurring: {esc(time_summary(recurring))}</p>'
                f'<details class="input-disclosure"{" open" if differs else ""}><summary>Different time this month</summary>'
                + time_fields(shown) + '<h4>Working schedule</h4>' + schedule_fields(shown) + restore + '</details>'
                + '<details class="input-disclosure"><summary>One-off work and notes</summary>' + one_off_fields(entry)
                + '</details>')
    else:
        time = operator_inputs(entry)
    body = (f'<input type="hidden" name="month" value="{esc(month)}">'
            f'<h3>Costs this month (USD)</h3><p class="hint">{hint}</p>'
            '<div class="field-grid expense-inputs">'
            + ''.join(field(COST_LABELS[key], key, entry[key], "decimal", placeholder=hints.get(key, ""), unit="USD")
                      + (deposit_field(entry, bond) if key == "other_usd" else "")
                      for key in COST_ORDER)
            + '</div><details class="input-disclosure"><summary>Management fee estimate and invoice notes</summary>'
            + grid(field(heading("management_estimate_pct"), "management_estimate_pct", entry["management_estimate_pct"],
                         "decimal", placeholder=hints.get("management_estimate_pct", ""), unit="%"),
                   *(edit_field(entry, k) for k in ("notes", "evidence"))) + '</details>'
            + time)
    # The footer follows the currency conversion, so Save is the last thing in the editor; it names the month form.
    ident = f"month-form-{month}"
    actions = (f'<div class="actions">{submit_for("p-month", ident, "Save month")}'
               f'<a class="secondary-action" href="/monthly#month-{esc(month)}" data-swap="{MONTH_SWAP}">Close</a></div>')
    fx = typed(entered, "p-fx", ("expense_field", "currency", "amount", "invoice_date", "usd_per_unit", "evidence"))
    if (entered or {}).get("month") != month:
        fx = {}
    conversion = form("p-fx", record=month, swap=SAVE_SWAP, inner=f'<input type="hidden" name="month" value="{esc(month)}">' + grid(
        select("Expense category", "expense_field", [(k, heading(k)) for k in finance.EXPENSE_FIELDS], fx.get("expense_field", "")),
        select("Invoice currency", "currency", [(k, k) for k in sorted(finance.FIAT_CURRENCIES)], fx.get("currency", "")),
        field("Category total in invoice currency", "amount", fx.get("amount", ""), kind="decimal", required=True),
        field("Invoice date", "invoice_date", fx.get("invoice_date", ""), kind="date", required=True),
        field("Historical USD per unit of invoice currency", "usd_per_unit", fx.get("usd_per_unit", ""), kind="decimal",
              required=True),
        field("Invoice and fixing references", "evidence", fx.get("evidence", ""), required=True))
        + button("Convert and save category total"))
    receipts = finance.conversion_receipts(entry)
    if receipts:
        conversion += table(["Expense category", "Native total", "Fixing date", "USD per unit", "USD total", "Evidence"], (
            [esc(heading(k)), esc(r["amount"] + " " + r["currency"]), esc(r["invoice_date"]),
             esc(r["usd_per_unit"]), esc(r["usd_total"]), esc(r["evidence"])] for k, r in receipts.items()))
    return (f'<h3 class="editor-title">{esc(month_label(month))}</h3>'
            + form("p-month", body, refill_values=False, record=month, swap=SAVE_SWAP, ident=ident)
            + f'<details class="input-disclosure"{" open" if fx else ""}><summary>Enter a foreign-currency invoice</summary>'
              '<p>Use the exchange rate for the invoice date. This replaces the category total for this month.</p>'
            + conversion + '</details>' + actions)


def collapsed(anchor, title, body, *, opened=False):
    return f'<details id="{anchor}"{" open" if opened else ""}><summary>{esc(title)}</summary>{body}</details>'


BREAK_EVEN_HINT = ("What each month’s operating profit would pay for your time: the hours it covers at your rate, or the yearly full-time salary your recorded hours earned. A dash means the month made a loss or its result is unknown.")


def workload_sections(recorded):
    """Break-even workload, from the recorded statement whichever revenue view is shown."""
    hours = summary_table(recorded, ("month", "labor_hours", "hourly_rate_usd", "break_even_hours_month",
                                     "break_even_hours_week", "break_even_annual_usd"))
    return collapsed("labor-scenarios", "Break-even workload and annual compensation · recorded",
                     '<p class="hint">' + BREAK_EVEN_HINT + '</p>' + hours)


def expense_breakdown(rows, *, unconfirmed=(), held="", notes=None):
    """Costs by month. unconfirmed: months a found bond would change; held: the last month, when a bond is still held;
    notes: more bond notes by month."""
    notes = notes or {}
    heads = ["Month", "Mainnet", "Testnet", "Management fee used", "RPC and software", "Other expenses", "Known expenses",
             "Operator time value"]
    # An unknown bond figure shows as missing, and a found bond shows where it would go.
    deposits = any(r.get(finance.DEPOSIT_FIELD) or r.get("deposit_source") == "bond"
                   or (finance.DEPOSIT_FIELD in r and r[finance.DEPOSIT_FIELD] is None) or r["month"] in unconfirmed
                   or r["month"] in notes for r in rows)
    if deposits:
        heads.insert(6, "Refundable deposits")
    def cell(row, key, label):
        # An amount taken from the recurring values says so.
        return fmt(row[key], key) + (table_note("Recurring") if label in row["recurring_inputs"] else "")

    def deposit_cell(row):
        amount, source = row.get(finance.DEPOSIT_FIELD), row.get("deposit_source")
        if source == "entered":
            note = "Refundable: money put up or returned" if amount else ""
        # A blank field never makes a deposit unknown, so an unknown figure can only come from a confirmed bond.
        elif source == "bond" or amount is None or row["month"] == held:
            note = BOND_NOTE + (" · still held" if row["month"] == held else "")
        else:
            note = UNCONFIRMED_NOTE if row["month"] in unconfirmed else ""
        note = "\n".join(filter(None, (note, *notes.get(row["month"], ()))))
        return fmt(amount, finance.DEPOSIT_FIELD) + (table_note(note) if note else "")

    def line(r):
        values = [esc(r["month"]), cell(r, "mainnet_usd", "Mainnet"), cell(r, "testnet_usd", "Testnet"), management_cell(r),
                  cell(r, "rpc_software_usd", "RPC and software"), cell(r, "other_usd", "Other expenses"),
                  fmt(r["known_expenses_usd"], "known_expenses_usd"), cell(r, "labor_value_usd", "Operator time")]
        if deposits:
            values.insert(6, deposit_cell(r))
        return values

    return table(heads, (line(r) for r in rows))


REVENUE_COLUMNS = (("inflation", "Inflation"), ("jito", "MEV"), ("leader", "Leader"), ("gross", "Gross"),
                   ("vote_cost", "Vote fees"), ("vat", "Admission tickets"), ("net", "Net"), ("net_usd", "Net USD"))


def earned_revenue(recorded):
    """What the validator earned each month in SOL, by source, with the net in USD and a period total."""
    if not recorded:
        return '<p class="hint">No months in the reporting period.</p>'
    heads = ["Month", *(label for _, label in REVENUE_COLUMNS)]
    body = ''.join(f'<tr><th scope="row">{esc(month_label(row["month"]))}</th>'
                   + ''.join(f'<td>{fmt(row.get(key), key)}</td>' for key, _ in REVENUE_COLUMNS) + '</tr>'
                   for row in recorded)
    # A period total needs every month; one unknown month leaves it incomplete.
    totals = [model.complete_sum(row.get(key) for row in recorded) for key, _ in REVENUE_COLUMNS]
    body += ('<tr class="period-total"><th scope="row">Period</th>'
             + ''.join(f'<td>{INCOMPLETE if total is None else fmt(total, key)}</td>'
                       for total, (key, _) in zip(totals, REVENUE_COLUMNS)) + '</tr>')
    head = ''.join(f'<th scope="col">{esc(name)}</th>' for name in heads)
    return ('<div class="period-table revenue-table">'
            + scroll_table(f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>', heads, "Earned revenue")
            + '</div>')


def kamino_return(root, profile, history, recorded):
    from .practical_capital import performance
    from .practical_capital_dashboard import monthly_table
    capital = performance(root, profile, history, baseline=recorded, include_attribution=False)
    if not capital["positions"]:
        return ""
    return (monthly_table(capital["months"]) + '<div class="page-destinations">'
            + page_destination("/stake?view=capital", "Open Kamino") + '</div>')


def page(root, profile, query, rows, recorded, history, *, mode, view_note, entered=None, error="", unavailable=False):
    available = months(profile["start_month"], profile["end_month"])
    month = query.get("month", "")
    if month and month not in available:
        raise InputError("Choose a month in the reporting period.")
    recurring = finance.read_recurring(root)
    editor = ""
    if month:
        entry = finance.read_months(root).get(month, finance.default_month(month))
        bond = bond_hint(next((row for row in recorded if row["month"] == month), None))
        editor = month_form(month, entry, recurring=recurring, entered=entered, error=error, bond=bond)
    state = bond_state(root, profile)
    found = state["found"]
    waiting = [bond for bond in found if bond["status"] == "unconfirmed"]
    unconfirmed = set().union(*(touched(bond, available) for bond in waiting))
    held = profile["end_month"] if any(bond["status"] == "confirmed" and still_held(bond, profile["end_month"])
                                       for bond in found) else ""
    body = '<div id="monthly-options">' + view_line(mode, unavailable=unavailable) + view_note + '</div>'
    saved = query.get("saved", "")
    if saved in available:
        body += f'<p class="toast" role="status">{esc(month_label(saved))} saved.</p>'
    # The same whether or not a month is open, so nothing above the Months table moves when one opens or closes.
    needed = recurring_needed(rows, query, recurring, error)
    recurring_html = recurring_panel(root, rows, query, recurring, entered=entered, error=error,
                                     folded=not needed and not recurring)
    if needed:
        body += recurring_html
    covered = {row["month"] for row in rows}
    body += bond_area(state, available)
    body += panel("Months", months_table(rows, recorded, open_month=month, editor=editor, in_period=available,
                                         pending=[name for name in available if name not in covered],
                                         unconfirmed=unconfirmed), anchor="months")
    body += panel("Earned revenue · SOL", earned_revenue(recorded), anchor="earned-revenue")
    sections = collapsed("expenses", "Expense breakdown · USD", expense_breakdown(rows, unconfirmed=unconfirmed, held=held,
                                                                              notes=month_notes(found, available)))
    sections += workload_sections(recorded)
    if mode == "A" and profile.get("capital_performance") and recorded:
        kamino = kamino_return(root, profile, history, recorded)
        if kamino:
            sections += collapsed("kamino", "Validator return with Kamino", kamino)
    if found:
        sections += bond_list(found)
    if not needed and not recurring:
        sections += recurring_html
    body += '<div class="ledger-sections">' + sections + '</div>'
    if not needed and recurring:
        body += recurring_html
    # An open form asks before a link on the page discards what was typed. A month can arrive in place, so the
    # guard is always here, and ahead of the swap script so it is asked first.
    body += MONTH_PICKER_SCRIPT + PAGE_SWAP_SCRIPT
    # A message that belongs to no form on the page, such as a save refused during a fetch, still shows once.
    return (alert(error) if error and 'role="alert"' not in body else "") + body
