"""The Overview page: period cards, the monthly chart, the needs-attention list and the monthly tables."""
from calendar import month_abbr, month_name
from decimal import Decimal

from . import practical_statement as model
from .dashboard_html import esc, status_label

CARDS = (("net_usd", "Net protocol revenue"), ("operating_surplus_usd", ""), ("economic_profit_usd", ""))


def _known(rows, key):
    values = [row[key] for row in rows if row[key] is not None]
    return (sum(values) if values else None), len(values)


def period_cards(rows):
    """Each figure summed over the months that have it. A partial sum is labelled with its month count."""
    from .practical_dashboard import PNL_FIELDS, fmt, heading, pnl_amount
    total_months = len(rows)
    cards = []
    for key, label in CARDS:
        amount, months = _known(rows, key)
        value = "<small>No complete month yet</small>"
        if amount is not None:
            value = (pnl_amount(amount) if key in PNL_FIELDS else fmt(amount, key)) + " <small>USD</small>"
        coverage = f"{months} of {total_months} months" if 0 < months < total_months else ""
        # The count goes directly under the USD figure it describes, before any other line. A partial SOL line
        # carries its own count with the same label, so the two read alike.
        secondary = [status_label("partial", coverage)] if coverage else []
        if key == "net_usd":
            net, net_months = _known(rows, "net")
            if net is None:
                secondary.append("SOL amount unavailable")  # markup, like every entry of this list
            else:
                sol = fmt(net, "net") + " SOL"
                secondary.append(sol + (" " + status_label("partial", f"{net_months} of {total_months} months")
                                        if net_months < total_months else ""))
        emphasis = " result" if key == "economic_profit_usd" else ""
        cards.append(f'<div class="metric-card{emphasis}"><span class="metric-label">{label or heading(key)}</span>'
                     f'<strong class="metric-value">{value}</strong>'
                     + "".join(f'<span class="muted">{text}</span>' for text in secondary) + "</div>")
    return '<div class="metric-grid overview-metrics">' + "".join(cards) + "</div>"


def overview(p, rows, history, recorded):
    from .practical_dashboard import panel, summary_table
    text = ""
    if p.get("public_example"):
        text = '<p class="report-note">Public protocol observations. Expenses and working hours in this example are synthetic.</p>'
    years = [dict(r, year=r["month"]) for r in model.rollup(rows, lambda r: r["month"][:4])]
    return (text + period_cards(rows) + monthly_chart(rows, recorded) + monthly_profit(rows, recorded)
            + panel("Calendar years in the selected period", summary_table(years, ("year", "start", "end", "gross",
                    "network_cost", "net", "net_usd", "economic_profit_usd")), anchor="calendar-years"))


def monthly_profit(rows, recorded):
    from .practical_dashboard import (fmt, heading, management_cell, monthly_url, net_cell, panel, result_cells, table)
    estimated = rows is not recorded
    headers = ["Month", heading("economic_profit_usd"), heading("operating_surplus_usd")]
    headers += ["Recorded net", "Estimated net"] if estimated else ["Net protocol"]
    headers += ["Management fee", "After management"]
    original_by_month = {row["month"]: row for row in recorded}
    records = []
    for row in rows:
        month = row["month"]
        net, fee = row["net_usd"], row["management_cost_usd"]
        operating_cell, economic_cell = result_cells(row)
        month_cell = (f'<a href="{esc(monthly_url(month))}" title="Edit inputs" '
                      f'aria-label="Edit inputs for {esc(month)}">{esc(month)}</a>')
        record = [month_cell, economic_cell, operating_cell]
        if estimated:
            record.append(fmt(original_by_month[month]["net_usd"], "net_usd"))
        records.append(record + [net_cell(row), management_cell(row), fmt(model.subtract(net, fee), "after_management_usd")])
    title = "Estimated monthly PnL · USD" if estimated else "Monthly PnL · Recorded USD"
    return panel(title,
                 '<p>The result after operator time deducts operating expenses and the estimated value of your work '
                 'from net protocol revenue.</p>'
                 + '<div class="period-table profit-table">' + table(headers, records, row_headers=True) + '</div>',
                 anchor="monthly-results")


PLOT_HEIGHT = 180
MIN_MARK = Decimal("1.5")  # The shortest bar or outline drawn, so a tiny figure stays visible. The axis is unchanged.


def chart_scale(low, high):
    """Axis bounds and gridline step: the smallest of 1, 2, 5 times a power of ten that needs at most five intervals."""
    low, high = min(Decimal(low), Decimal(0)), max(Decimal(high), Decimal(0))
    if low == high:
        return Decimal(0), Decimal(1), Decimal(1)
    power = Decimal(10) ** ((high - low).adjusted() - 2)
    while True:
        for factor in (1, 2, 5):
            step = factor * power
            bottom, top = (low / step).to_integral_value("ROUND_FLOOR"), (high / step).to_integral_value("ROUND_CEILING")
            if top - bottom <= 5:
                return bottom * step, top * step, step
        power *= 10


def tick_label(value):
    """An axis figure in short form: 500, 5k, 1.5M, with a real minus sign."""
    size = abs(value)
    for unit, suffix in ((Decimal(1000000), "M"), (Decimal(1000), "k"), (Decimal(1), "")):
        if size >= unit or not suffix:
            text = f"{size / unit:f}"
            text = text.rstrip("0").rstrip(".") if "." in text else text
            return ("\u2212" if value < 0 else "") + (text or "0") + suffix


def _month_text(month):
    return f"{month_name[int(month[5:])]} {month[:4]}"


def chart_points(rows, recorded=None, *, plot_height=PLOT_HEIGHT):
    """Where each month's marks sit on a plot of the given height. Numbers only, so the drawing can be checked."""
    from .practical_dashboard import fmt
    originals = {row["month"]: row["net_usd"] for row in recorded or ()}
    values = [row[key] for row in rows for key in ("net_usd", "economic_profit_usd") if row[key] is not None]
    values += [value for value in originals.values() if value is not None]
    axis_low, axis_high, step = chart_scale(min(values, default=0), max(values, default=0))
    height = Decimal(plot_height)

    def y(value):
        return (axis_high - Decimal(value)) * height / (axis_high - axis_low)

    zero = y(0)

    def bar(value, *, keep=False):
        top = y(value)
        start, size = min(top, zero), abs(top - zero)
        if size < MIN_MARK and (value or keep):
            # Grow away from zero: down for a loss, up otherwise unless zero is the plot's top edge.
            start, size = (zero if value < 0 or zero < MIN_MARK else zero - MIN_MARK), MIN_MARK
        return (start, size)

    years = {row["month"][:4] for row in rows}
    months = []
    for index, row in enumerate(rows):
        month, net, result = row["month"], row["net_usd"], row["economic_profit_usd"]
        label = month_abbr[int(month[5:])]
        if len(years) > 1 and (index == 0 or month.endswith("-01")):
            label += " " + month[2:4]
        title = _month_text(month) + ": "
        if net is None:
            title += "no stake-adjusted estimate" if recorded is not None else "No USD price for this month\u2019s revenue"
        else:
            title += f"net protocol revenue {fmt(net, 'net_usd')} USD, PnL after operator time "
            if result is not None:
                rounded = round(result, 2) or Decimal(0)
                title += ("\u2212" if rounded < 0 else "+" if rounded else "") + f"{abs(rounded):,.2f} USD"
            else:
                title += "unavailable" if recorded is not None else "unknown, costs or time not entered"
        original = originals.get(month)
        months.append(dict(
            month=month, label=label, title=title,
            revenue=None if net is None else bar(net, keep=result is None),
            result=None if net is None or result is None else (*bar(result), "loss" if result < 0 else "gain"),
            outline=net is not None and result is None,
            recorded_y=None if original is None else y(original)))
    return dict(axis_low=axis_low, axis_high=axis_high, step=step, zero_y=zero, months=months)


def _n(value):
    """A coordinate with at most two decimals."""
    text = f"{Decimal(value):.2f}"
    return text.rstrip("0").rstrip(".")


def monthly_chart(rows, recorded):
    """Net protocol revenue with PnL after operator time in front, one group per month, as inline SVG."""
    from .practical_dashboard import monthly_url, panel
    if len(rows) < 2:
        return ""
    estimated = recorded is not None and rows is not recorded
    chart = chart_points(rows, recorded if estimated else None)
    gutter, top, slot = 46, 10, max(28, min(104, 660 // len(rows)))
    width, height = gutter + slot * len(rows) + 8, top + PLOT_HEIGHT + 30
    wide, narrow = min(Decimal(slot) * 6 / 10, Decimal(44)), min(Decimal(slot) * 3 / 10, Decimal(22))
    marks = []
    # A label that carries the year is wider than a narrow slot, so its neighbours give up theirs.
    labels = [month["label"] for month in chart["months"]]
    if slot < 40:
        dated = [" " in label for label in labels]
        labels = [label if dated[i] or not any(dated[max(i - 1, 0):i + 2]) else "" for i, label in enumerate(labels)]
    # The blank-month mark sits above zero, or below it when zero is the plot's top edge.
    blank_y = top + chart["zero_y"] + (-5 if chart["zero_y"] >= 14 else 14)
    blank_text = ("no estimate" if estimated else "no price") if slot >= 50 else "\u2013"
    value = chart["axis_low"]
    while value <= chart["axis_high"]:
        line_y = top + (chart["axis_high"] - value) * PLOT_HEIGHT / (chart["axis_high"] - chart["axis_low"])
        marks.append(f'<line class="{"chart-zero" if value == 0 else "chart-grid"}" x1="{gutter}" y1="{_n(line_y)}" '
                     f'x2="{width - 8}" y2="{_n(line_y)}"/><text aria-hidden="true" class="chart-tick" x="{gutter - 6}" y="{_n(line_y + 4)}" '
                     f'text-anchor="end">{tick_label(value)}</text>')
        value += chart["step"]
    for index, month in enumerate(chart["months"]):
        centre = gutter + slot * index + Decimal(slot) / 2
        group = f'<a href="{esc(monthly_url(month["month"]))}"><title>{esc(month["title"])}</title>'
        group += (f'<rect class="chart-hit" x="{_n(centre - Decimal(slot) / 2)}" y="{top}" width="{slot}" '
                  f'height="{PLOT_HEIGHT}"/>')
        if month["revenue"]:
            bar_y, bar_height = month["revenue"]
            group += (f'<rect class="{"chart-outline" if month["outline"] else "chart-revenue"}" x="{_n(centre - wide / 2)}" '
                      f'y="{_n(top + bar_y)}" width="{_n(wide)}" height="{_n(bar_height)}" rx="2"/>')
        else:
            group += (f'<text aria-hidden="true" class="chart-label" x="{_n(centre)}" y="{_n(blank_y)}" '
                      f'text-anchor="middle">{blank_text}</text>')
        if month["result"]:
            bar_y, bar_height, kind = month["result"]
            group += (f'<rect class="chart-{kind}" x="{_n(centre - narrow / 2)}" y="{_n(top + bar_y)}" '
                      f'width="{_n(narrow)}" height="{_n(bar_height)}" rx="1"/>')
        if month["recorded_y"] is not None:
            tick_y = _n(top + month["recorded_y"])
            group += (f'<line class="chart-recorded" x1="{_n(centre - wide / 2 - 3)}" y1="{tick_y}" '
                      f'x2="{_n(centre + wide / 2 + 3)}" y2="{tick_y}"/>')
        if labels[index]:
            group += (f'<text aria-hidden="true" class="chart-label" x="{_n(centre)}" y="{top + PLOT_HEIGHT + 18}" '
                      f'text-anchor="middle">{esc(labels[index])}</text>')
        group += "</a>"
        marks.append(group)
    first, last = rows[0]["month"], rows[-1]["month"]
    span = (f"{month_name[int(first[5:])]} to {_month_text(last)}" if first[:4] == last[:4]
            else f"{_month_text(first)} to {_month_text(last)}")
    label = (f"Net protocol revenue and PnL after operator time for {len(rows)} months, {span}. "
             "Figures are in the table below.")
    legend = [("chart-revenue", "Net protocol revenue"), ("chart-gain", "PnL after operator time")]
    if any(month["outline"] for month in chart["months"]):
        legend.append(("chart-outline", "PnL after operator time unavailable" if estimated else "Costs or time not entered"))
    if estimated:
        legend.append(("chart-recorded", "Recorded revenue"))
    key = '<ul class="chart-legend">' + "".join(
        f'<li><svg class="chart-key" width="12" height="12" aria-hidden="true"><rect class="{name}" x="1" y="1" '
        f'width="10" height="10" rx="2"/></svg>{esc(text)}</li>' for name, text in legend) + "</ul>"
    svg = (f'<div class="chart-scroll"><svg class="monthly-chart" role="group" aria-label="{esc(label)}" '
           f'width="{width}" height="{height}" viewBox="0 0 {width} {height}">' + "".join(marks) + "</svg></div>")
    return panel("Estimated monthly result · USD" if estimated else "Monthly result · USD",
                 key + svg + '<p class="hint">Each month opens in the Monthly ledger. The table below has the figures.</p>',
                 anchor="monthly-chart")


def spoken_list(items):
    """Words joined as a sentence would: "A", "A and B", "A, B and C"."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def month_names(months):
    """Up to three months by name, sharing the year where they can: "March, April and June 2026"."""
    shown, extra = list(months[:3]), len(months) - 3
    same_year = len({month[:4] for month in shown}) == 1
    names = [month_name[int(month[5:])] if same_year else _month_text(month) for month in shown]
    text = ", ".join(names) if extra > 0 else spoken_list(names)
    if same_year:
        text += " " + shown[0][:4]
    return text + (f" and {extra} more" if extra > 0 else "")


def month_items(profile, recorded):
    """What the recorded months still need: revenue, costs and time, or a USD price."""
    from .allocation import months as period_months
    from .practical_dashboard import monthly_url
    from .practical_monthly import missing_inputs, month_status
    items = []
    covered = {row["month"] for row in recorded}
    unfetched = [month for month in period_months(profile["start_month"], profile["end_month"]) if month not in covered]
    if unfetched:
        items.append(("Action", f"Revenue has not been fetched for {month_names(unfetched)}.", "Fetch new data",
                      "/settings#retrieval"))
    # Fetched, yet with no revenue figure at all: the period cards count one month fewer.
    blank = [row["month"] for row in recorded if row["net"] is None]
    if blank:
        has, it = ("has", "it") if len(blank) == 1 else ("have", "them")
        items.append(("Action", f"{month_names(blank)} {has} no revenue records, so the period totals leave {it} out.",
                      "Fetch new data", "/settings#retrieval"))
    empty = [row["month"] for row in recorded if month_status(row)[0] == "Not started"]
    if empty:
        items.append(("Action", f"{month_names(empty)} {'has' if len(empty) == 1 else 'have'} no costs or time entered.",
                      "Enter costs", "/monthly#recurring"))
    def missing(row):
        # A percentage management fee with no USD price is the price item's problem, not an input to enter.
        return [item for item in missing_inputs(row) if row["net_usd"] is not None or item != "Management fee"]

    partial = [(row["month"], missing(row)) for row in recorded
               if row["month"] not in empty and missing(row)
               and (row["operating_surplus_usd"] is None or row["economic_profit_usd"] is None)]
    if partial:
        names = [month for month, _ in partial]
        if len(partial) == 1:
            # Lower case reads as a sentence; an initialism such as RPC keeps its capitals.
            words = [item if item[:2].isupper() else item[0].lower() + item[1:] for item in partial[0][1]]
            sentence = f"{month_names(names)} is missing {spoken_list(words)}."
        else:
            sentence = f"{len(partial)} months are missing inputs: {month_names(names)}."
        items.append(("Action", sentence, "Open " + _month_text(names[0]), monthly_url(names[0])))
    unpriced = [row["month"] for row in recorded if row["net"] is not None and row["net_usd"] is None]
    if unpriced:
        items.append(("Action", f"{month_names(unpriced)} {'has' if len(unpriced) == 1 else 'have'} revenue without a "
                      "USD price.", "See price coverage", "/reports?view=prices"))
    return items


def attention_items(root, profile, recorded, *, failure=None):
    """Everything on Overview's list, most pressing first, as (kind, sentence, link text, address)."""
    items = [("Action", *failure)] if failure else []
    items += month_items(profile, recorded)
    if not profile.get("public_example"):
        from .practical_bond_pages import bond_items
        items += bond_items(root, profile)
        from .practical_directed_history import saved_wallet_history
        from .practical_provider_forms import pending_history_checks
        from .practical_stake import wallets
        registry = wallets(root, profile["vote"])
        pending = registry and pending_history_checks(profile, registry, saved_wallet_history(root, profile, registry))
        if pending:
            items.append(("Note", "1 wallet\u2019s history check has not finished." if pending == 1
                          else f"{pending} wallets\u2019 history checks have not finished.", "Fetch new data",
                          "/settings#retrieval"))
    if profile.get("setup"):
        from .practical_setup_steps import address, first_open
        items.append(("Note", "Finish setting up", "Continue", address(first_open(profile))))
    elif profile.get("setup_pending"):
        items.append(("Note", WALLETS_NOTE, "Add wallets", SETUP_ADDRESS))
    return items


def attention(items, *, dismiss=""):
    """The needs-attention panel, or nothing. The count in its title counts actions, not notes."""
    if not items:
        return ""
    actions = sum(kind == "Action" for kind, *_ in items)
    rows = "".join(
        f'<li><span class="attention-kind attention-{kind.lower()}">{kind}</span><span class="attention-text">'
        f'{esc(sentence)}</span><a href="{esc(address)}">{esc(link)}</a>'
        + (dismiss if kind == "Note" and link in SETUP_LINKS else "") + "</li>"
        for kind, sentence, link, address in items)
    count = f' <span class="count">{actions}</span>' if actions else ""
    return (f'<section class="panel attention" id="needs-attention"><h2>Needs attention{count}</h2>'
            f'<ul class="attention-list">{rows}</ul></section>')


WALLETS_NOTE = "Add your wallets to see what your own stake earns (optional)."
SETUP_ADDRESS = "/stake?view=wallets"
SETUP_LINKS = {"Continue", "Add wallets"}        # the two setup notes, which can be dismissed
