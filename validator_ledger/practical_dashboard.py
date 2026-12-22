"""Practical forms on the existing authenticated local dashboard."""
from calendar import month_name
from datetime import datetime
from decimal import Decimal
from time import time
from urllib.parse import urlencode

from . import dashboard_problems as problems
from . import practical_finance as finance
from . import practical_statement as model
from .allocation import last_completed_utc_month, months
from .dashboard_html import (button, grid, PROGRESS_SCRIPT, esc, form, sol_amount, status_label, input_field as field,
                             page_destination, scroll_table, section_links, table_note)
from .dashboard_profile import InputError
from . import practical_overview as overview_page
from . import practical_stake_tabs as stake_tabs
from .practical_stake_tabs import current_tab
from .dashboard_appearance import chosen_theme

LABELS = dict(month="Month", mode="View", inflation="Inflation commission", jito="MEV commission",
              leader="Leader revenue", subsidy="Subsidies", shared="Shared rewards", vote_cost="Vote fees",
              vat="Admission tickets", gross="Gross earnings", network_cost="Network charges", net="Net protocol revenue",
              gross_usd="Gross USD", network_cost_usd="Network charges USD", net_usd="Historical net USD",
              operating_surplus_usd="Operating PnL", labor_value_usd="Operator labor",
              economic_profit_usd="PnL after operator time", known_expenses_usd="Known expenses",
              management_cost_usd="Management fee", status="Quality", start="First month", end="Last month",
              recurring_inputs="Recurring inputs")
LABELS.update(year="Year", break_even_hours_month="Break-even hours / month", break_even_hours_week="Break-even hours / working week",
              break_even_annual_usd="Break-even annual full-time pay · USD", labor_hours="Operator hours",
              hourly_rate_usd="Hourly rate · USD",
              comparison="Comparison source", primary="Selected source", difference_usd="Difference · USD",
              absolute_sol="Absolute difference · SOL", pct_of_comparison="Difference · %", pct_of_net="% of net",
              pct_of_gross="% of gross", complete_comparison="Full month compared", available_net_usd="Priced net subtotal · USD")
HOUR_FIELDS = {"labor_hours", "break_even_hours_month", "break_even_hours_week"}
RATES = {"threshold_pct": "Relative difference (%)", "threshold_usd": "Historical difference (USD)"}
HISTORICAL_REVIEW = "reports?detail=historical"
SOURCE_COMPARISONS = "/reports?view=sources"
MARKET_PRICES = "/reports?view=prices"
REPORT_VIEWS = {
    "statements": ("/reports", "Statements"), "sources": (SOURCE_COMPARISONS, "Source comparisons"),
    "prices": (MARKET_PRICES, "Market prices"), "historical": ("/" + HISTORICAL_REVIEW, "Historical review"),
}
SOL = Decimal(10**9)
PNL_FIELDS = {"operating_surplus_usd", "economic_profit_usd"}
EXPENSE_LABELS = dict(zip(finance.EXPENSE_FIELDS, ("Mainnet", "Testnet", "Management fee", "RPC and software", "Other expenses")))
# A month's missing costs: the invoice costs above, and a refundable deposit whose value is unknown.
MISSING_LABELS = dict(EXPENSE_LABELS, **{finance.DEPOSIT_FIELD: "Refundable deposits"})


def invoices_missing(row):
    """Whether every invoice cost is missing; an unknown deposit doesn't count towards it."""
    return all(key in row["missing_expenses"] for key in EXPENSE_LABELS)


def heading(key):
    return LABELS.get(key) or finance.FIELD_LABELS.get(key) or key.replace("_", " ").capitalize()


def panel(title, body, *, anchor=""):
    target = f' id="{esc(anchor)}"' if anchor else ""
    return f'<section class="panel"{target}><h2>{esc(title)}</h2>{body}</section>'


def table(heads, records, *, empty="No records for this selection.", row_headers=False):
    # Callers escape individual cells, permitting local links and edit controls.
    head = ''.join('<th scope="col">' + esc(k) + '</th>' for k in heads)
    if row_headers:
        body = ''.join('<tr><th scope="row">' + first + '</th>'
                       + ''.join('<td>' + c + '</td>' for c in rest) + '</tr>' for first, *rest in records)
    else:
        body = ''.join('<tr>' + ''.join('<td>' + c + '</td>' for c in r) + '</tr>' for r in records)
    if not body:
        return f'<p class="hint">{esc(empty)}</p>'
    return scroll_table('<table><thead><tr>' + head + '</tr></thead><tbody>' + body + '</tbody></table>', heads)


def fmt(value, key, *, exact=False):
    """A cell's text. SOL amounts are rounded for the screen; exact=True keeps every digit, for the printable statement."""
    if value is None or value == "":
        return '<span class="muted" aria-label="Unavailable">—</span>'
    if key in model.NATIVE:
        if exact:
            return esc(f'{Decimal(value) / SOL:,.9f}'.rstrip("0").rstrip("."))
        return sol_amount(Decimal(value) / SOL)
    if key.endswith("_usd") or key in HOUR_FIELDS or key.startswith("pct_"):
        return esc(f'{Decimal(value):,.2f}')
    return esc(value)


def pnl_amount(value, *, places=2, trim=False):
    if value is None:
        return fmt(None, "economic_profit_usd")
    rounded = round(value, places) or Decimal(0)
    text = f"{rounded:+,.{places}f}" if rounded else f"{rounded:,.{places}f}"
    if trim:
        text = text.rstrip("0").rstrip(".")
    if not rounded:
        return text
    tone = "gain" if rounded > 0 else "loss"
    return f'<span class="pnl-{tone}">{text}</span>'


def completed_month_message(latest):
    year, month = latest.split("-")
    return f"{month_name[int(month)]} {year} is the latest completed month. Reports use completed UTC months."


def check_completed_month(end_month):
    latest = last_completed_utc_month()
    if end_month > latest:
        raise InputError(completed_month_message(latest))


def dates(p, latest):
    note = "completed-month-note"
    feedback = 'class="notice" role="alert"' if p["end_month"] > latest else 'class="hint"'
    return (f'<p {feedback} id="{note}">{esc(completed_month_message(latest))}</p>'
            + grid(field("First month", "start_month", p["start_month"], "month", True, maximum=latest, described_by=note),
                   field("Last month", "end_month", p["end_month"], "month", True, maximum=latest, described_by=note)))


def summary_table(rows, fields, *, exact=False):
    heads = [heading(k) + (" · SOL" if k in model.NATIVE else "") for k in fields]
    records = [[pnl_amount(row.get(k)) if k in PNL_FIELDS else fmt(row.get(k), k, exact=exact) for k in fields] for row in rows]
    return table(heads, records)


def quality(rows):
    items = list(dict.fromkeys(str(msg) for r in rows for msg in [*r["warnings"], *r["gaps"]]))
    if not items:
        return ""
    return ('<details><summary>Assumptions and open items (' + str(len(items)) + ')</summary><ul>'
            + ''.join('<li>' + esc(item) + '</li>' for item in items) + '</ul></details>')


def stake_gap(row):
    providers = row.get("stake_gap_sources", ())
    vault_gap = row.get("vault_gap_epochs", ())
    if len(vault_gap) == 1 and list(providers) in ([], ["Vault"]):
        return f"a usable Vault snapshot for epoch {vault_gap[0]}"
    if providers:
        return "historical stake or matching evidence for " + ", ".join(providers)
    epochs = row.get("stake_gap_epochs", ())
    if not epochs:
        return ""
    vault_gap = row.get("vault_gap_epochs", ())
    bonus_gap = row.get("bonus_gap_epochs", ())
    if len(epochs) == 1:
        if vault_gap:
            return f"a usable Vault snapshot for epoch {epochs[0]}"
        tranche = "pool matching" if bonus_gap else "your stake"
        return f"an estimate of {tranche} earnings for epoch {epochs[0]}"
    displayed = ", ".join(str(epoch) for epoch in epochs[:4])
    if len(epochs) > 4:
        displayed += f" and {len(epochs) - 4} more"
    tranche = "your stake or pool matching" if bonus_gap else "your stake"
    return f"{tranche} earnings estimates for epochs {displayed}"




def financial_mode(profile):
    return "E" if profile.get("financial_view") in {"B", "C", "E"} else "A"


CHANGE_VIEW = '<a href="/stake?view=scenarios#revenue-view">Change</a>'


def view_line(mode, *, unavailable=False):
    """One line on Overview and Monthly when results without your stake are chosen; nothing otherwise."""
    if unavailable:
        return ('<p class="view-line">Results without your stake and matching are unavailable for this period, '
                f'so recorded results are shown. {CHANGE_VIEW}</p>')
    if mode == "E":
        return f'<p class="view-line">Showing results without your stake and matching. {CHANGE_VIEW}</p>'
    return ""


def revenue_view_setting(profile):
    """The without-stake results setting, on Your stake → Scenarios."""
    on = " checked" if financial_mode(profile) == "E" else ""
    return panel("Results without your stake", form(
        "p-financial-view",
        f'<label class="check"><input type="checkbox" name="estimate" value="yes"{on}>'
        'Show Overview and Monthly ledger results without my stake and matching</label>'
        '<p class="hint">This removes earnings from your stake and the pool matching it attracts, where historical '
        'evidence covers them. Operating costs stay fixed. Months without coverage show no adjusted figure; their recorded figures stay in the recorded column. '
        '<a href="/stake?view=epochs#provider-coverage">View estimate coverage</a></p>' + button("Save")),
        anchor="revenue-view")


def financial_display(rows, recorded):
    if rows is recorded:
        return rows, ""
    covered = sum(row["net"] is not None or row["net_usd"] is not None for row in rows)
    if covered == 0:
        # No month is covered: recorded results are shown, and the page's view line says so.
        return recorded, ""
    # Limits of a usable estimate are context, not warnings: one calm box, not a stack of yellow ones.
    lines = []
    if covered < len(rows):
        lines.append(f'A stake-adjusted revenue figure is available for {covered} of {len(rows)} months. '
                     'The recorded net column shows the original revenue for each month.')
    partial_sources = dict.fromkeys(source for row in rows if row.get("partial_stake_adjustment")
                                    for source in row["stake_gap_sources"])
    if partial_sources:
        lines.append(status_label("partial") + ' Revenue and PnL reflect the stake deductions supported by historical '
                     f'evidence. Missing coverage includes {esc(", ".join(partial_sources))}.')
    if any(r.get("stake_gap_estimates") for r in rows):
        lines.append('Some stake values use earlier epochs. The monthly results identify the estimates.')
    return rows, ('<div class="view-status">' + ''.join(f'<p>{line}</p>' for line in lines) + '</div>' if lines else "")


def result_cells(row):
    """Operating PnL and PnL after operator time for one month, each with a note when it cannot be worked out."""
    net, operating, economic = row["net_usd"], row["operating_surplus_usd"], row["economic_profit_usd"]
    operating_cell = pnl_amount(operating)
    if operating is None:
        missing = []
        if net is None:
            missing.append(stake_gap(row) or "complete revenue in USD")
        all_expenses_missing = invoices_missing(row)
        missing.extend((["expense inputs"] if all_expenses_missing else
                        [EXPENSE_LABELS[k] for k in row["missing_expenses"] if k in EXPENSE_LABELS])
                       + [MISSING_LABELS[k] for k in row["missing_expenses"] if k not in EXPENSE_LABELS])
        subtotal = row["operating_subtotal_usd"]
        partial = f"After known costs only · {subtotal:,.2f} USD. " if subtotal is not None and not all_expenses_missing else ""
        operating_cell += table_note(partial + "Missing " + ", ".join(missing))
    economic_cell = pnl_amount(economic)
    if economic is None:
        economic_cell += table_note("Needs operating result" if operating is None else "Needs operator time inputs")
    return operating_cell, economic_cell


def net_cell(row):
    net = row["net_usd"]
    cell = fmt(net, "net_usd")
    notes = list(row.get("stake_gap_estimates", ()))
    if (net is None or row.get("partial_stake_adjustment")) and (gap := stake_gap(row)):
        notes.append("Missing " + gap)
    return cell + table_note(" · ".join(notes)) if notes else cell


def management_cell(row):
    amount = row["management_cost_usd"]
    if amount is None:
        return fmt(amount, "management_cost_usd")
    label = {"estimated": "Estimated from gross revenue", "recurring": "Recurring amount"}.get(
        row["management_status"], "Invoice amount")
    return fmt(amount, "management_cost_usd") + table_note(label)


def month_label(month):
    return f"{month_name[int(month[5:7])]} {month[:4]}"


def monthly_url(month=None):
    """The Monthly ledger, or one month open for editing in its table."""
    return f"/monthly?month={month}#month-{month}" if month else "/monthly"


def problems_panel(summary):
    """Counts from the private problem log; the entries themselves are read only by the operator."""
    if not summary:
        return '<p>No problems recorded.</p>'
    found = summary["found"]
    if found is None:
        return '<p>The problem log could not be read.</p>'
    if not found["errors"] and not found["slow"]:
        return '<p>No problems recorded.</p>'
    day = lambda when: f"{when.day} {when:%B %Y}"
    errors = f'{found["errors"]} error{"" if found["errors"] == 1 else "s"}'
    slow = f'{found["slow"]} slow page{"" if found["slow"] == 1 else "s"}'
    return (f'<p>{errors} and {slow} recorded since {day(found["first"])}. '
            f'The latest was on {day(found["last"])} at {found["last"]:%H:%M} UTC.</p>'
            f'<p>The log is a local file at <code>{esc(summary["path"])}</code>. It records the page, the kind of error '
            'and where in the code it happened. Amounts, typed values, keys and addresses are left out, '
            'so entries can be shared.</p>')


def appearance_form(chosen):
    """The dashboard-wide light or dark choice. It is not a workspace record, so a fetch never disables it."""
    labels = (("system", "System", "Follows this computer's light or dark setting"), ("light", "Light", ""), ("dark", "Dark", ""))
    choices = "".join(
        f'<label class="check"><input type="radio" name="theme" value="{value}"{" checked" if value == chosen else ""}>'
        f'{label}{f" <small>{esc(hint)}</small>" if hint else ""}</label>' for value, label, hint in labels)
    # A refused value matches no choice, so the saved one stays checked rather than the typed one.
    return form("appearance", '<fieldset><legend>Theme</legend><div class="stake-choices">' + choices + '</div></fieldset>'
                + button("Save appearance"), refill_values=False)


def validator_info_panel(root, p):
    from . import validator_info
    from .dashboard_validators import MONTHS, short_vote
    saved = validator_info.read(root, vote=p["vote"])
    if saved:
        site = saved["website"] or ""
        site = (f'<a href="{esc(site)}" rel="noopener noreferrer">{esc(site)}</a>' if site.startswith("https://")
                else esc(site) or "Not published")
        read = datetime.fromisoformat(saved["read_utc"])
        icon = "Shown" if saved["icon"] else esc(saved["icon_problem"] or "Not published")
        body = table(["Detail", "Published"], [
            ["Name", esc(saved["name"] or "Not published")], ["Website", site],
            ["Description", esc(saved["details"] or "Not published")],
            ["Identity account", esc(short_vote(saved["identity"])) if saved["identity"] else "Unknown"], ["Icon", icon],
            ["Read", f"{read.day} {MONTHS[read.month - 1]} {read.year}, {read:%H:%M} UTC"]], row_headers=True)
        body += f'<p class="hint">{esc(saved["problem"])}</p>' if saved["problem"] else ""
    else:
        body = "<p>Not read yet. It is read when you fetch data.</p>"
    return panel("Validator name and icon", body + (
        '<p class="hint">Read from the validator\'s public on-chain info. The name is used only when you haven\'t '
        'named the validator yourself. The icon is downloaded from the site the validator lists, which sees your '
        'IP address.</p>') + form("p-validator-info", '<button type="submit" class="secondary-action">'
                                  'Refresh validator info</button>'), anchor="validator-info")


def settings(root, p):
    from .keys import PAGE_HOW_TO, status
    from .practical_stake import wallets
    wallet_refresh = (form("p-wallet-refresh", '<button type="submit" class="secondary-action">Refresh wallets</button>')
                      if wallets(root, p["vote"]) else "")
    info = table(["Vote account", "Reporting currency"], [[esc(p["vote"]), "SOL and USD"]])
    states = {"found": "Found", "missing": "Not set", "invalid": "Not valid"}
    key_table = table(["Key", "Status", "Used for"],
                      [[f'{esc(r["label"])}<br><code>{esc(r["variable"])}</code>', states[r["state"]], esc(r["used_for"])]
                       for r in status()])
    return (section_links(("period", "Reporting period"), ("validator-info", "Name and icon"), ("retrieval", "Fetch data"), ("keys", "API keys"), ("appearance", "Appearance"), ("problems", "Problems"),
                          ("workspace", "Local workspace"))
            + panel("Validator and reporting period", info + form("p-period", field("Validator name", "name", p["name"], required=True)
                + dates(p, last_completed_utc_month()) + button("Save period")), anchor="period")
            + validator_info_panel(root, p)
            + panel("Fetch data", '<p>Fetch missing revenue, pool records and Birdeye market prices for the saved reporting period. '
                    'Fetch the period again to check data fetched earlier for corrections. Nothing you entered changes.</p>'
                    '<div class="actions settings-actions">' + form("p-retrieve", button("Fetch new data"))
                    + form("p-reingest", '<button type="submit" class="secondary-action">Fetch the period again</button>')
                    + wallet_refresh
                    + '</div><div class="page-destinations">'
                    + page_destination(MARKET_PRICES, "Review market price coverage")
                    + '</div>', anchor="retrieval")
            + panel("API keys", key_table + f'<p class="hint">{esc(PAGE_HOW_TO)} Values are never shown.</p>', anchor="keys")
            + panel("Appearance", appearance_form(chosen_theme.get()), anchor="appearance")
            + panel("Problems", problems_panel(problems.problems_summary.get()), anchor="problems")
            + panel("Local workspace", '<p><code>' + esc(root) + '</code></p>'
                    + page_destination("/validators", "All validators"), anchor="workspace"))


def stake_revenue_summary(rows, without_personal, *, estimate_enabled=False,
                          labels=("With personal stake", "Estimated without personal stake", "Estimated difference")):
    baseline = model.rollup(rows, lambda r: "Period")[0]
    without = model.rollup(without_personal, lambda r: "Period")[0]
    scope = ""
    if estimate_enabled and without["net"] is None:
        comparable = [(a, b) for a, b in zip(rows, without_personal) if a["net"] is not None and b["net"] is not None]
        if comparable:
            baseline, without = (model.rollup(group, lambda r: "Comparable months")[0] for group in zip(*comparable))
            scope = (f'<p><strong>Partial comparison.</strong> The table covers {len(comparable)} of {len(rows)} months '
                     'with revenue figures in both scenarios.</p>')
        omitted = [b for a, b in zip(rows, without_personal) if a["net"] is None or b["net"] is None]
        if omitted:
            scope += '<ul class="comparison-gaps">' + ''.join(
                f'<li><strong>{esc(month_label(row["month"]))}</strong> '
                + (f'is missing {esc(stake_gap(row))}.' if stake_gap(row) else 'has incomplete revenue figures.')
                + '</li>' for row in omitted) + '</ul>'
    keys = ("net", "net_usd")
    difference = {k: model.subtract(baseline[k], without[k]) for k in keys}
    records = []
    for label, totals in zip(labels, (baseline, without, difference)):
        if totals is difference and all(totals[k] is None for k in keys):
            continue
        records.append([label, *(fmt(totals[k], k) if totals[k] is not None else "Unavailable" for k in keys)])
    return scope + table(["Scenario", "SOL", "USD"], records)


def selected_provider_names(profile):
    from .practical_multi_stake import DEFAULT_SELECTION
    return ", ".join(profile.get("stake_selection", DEFAULT_SELECTION)["providers"]) or "no providers"


VAULT_ESTIMATE_NOTE = ("The Vault target estimate assumes the recorded wallet targets had time to activate. "
                       "It uses each epoch’s Vault active total and recorded wallet directions.")


VAULT_SWITCH_HINT = ("Applies to Vault stake only: estimates active stake from your wallet targets "
                     "when no record exists.")


def vault_estimate_switch(enabled):
    checked, next_value, status = ("true", "no", "On") if enabled else ("false", "yes", "Off")
    return form("p-vault-estimate", f'<input type="hidden" name="enabled" value="{next_value}">'
                f'<button type="submit" class="estimate-switch" role="switch" aria-checked="{checked}">'
                'Estimate active stake from Vault targets for this period'
                f'<span aria-hidden="true">{status}</span></button>')


def wallet_editor(registry, query):
    current = next((w for w in registry if w["address"] == query.get("wallet")), {})
    wallet_fields = [("Public wallet address", "address"), ("Label", "label"), ("Ownership declaration", "ownership_declaration"),
                     ("Owned from", "start_date"), ("Owned until (not including)", "end_date"), ("Your reference", "evidence")]
    registry_table = table(["Wallet", "Label", "From", "Until"], (
        ['<a href="/stake?view=wallets&amp;wallet=' + esc(w["address"]) + '#wallets">' + esc(w["address"]) + '</a>', esc(w["label"]), esc(w["start_date"]), esc(w["end_date"])]
        for w in registry)) if registry else '<p>No wallets registered.</p>'
    hints = {"ownership_declaration": "declaration-hint", "start_date": "owned-from-hint"}
    registry_form = form("p-wallet", grid(*(field(title, key, current.get(key), "date" if key.endswith("_date") else "text",
                         key in {"address", "label", "ownership_declaration"}, described_by=hints.get(key)) for title, key in wallet_fields))
        + '<p class="hint" id="declaration-hint">How you know this wallet is yours, for example “my staking wallet”.</p>'
          '<p class="hint" id="owned-from-hint">Stake isn’t counted without an Owned from date.</p>' + button("Save wallet"))
    return (registry_table + '<p>Saving a new wallet checks staking providers and Kamino using its public address.</p>'
            + registry_form)


def loading(section, root, profile, *, query=None, compact=False):
    task = profile["job"]
    title = {"stake": "Fetching historical delegation", "capital": "Fetching Kamino positions", "wallets": "Checking wallets",
             "verification": "Verifying epoch commissions",
             "capital-discovery": "Checking wallets for Kamino positions"}.get(task["kind"], "Fetching historical revenue")
    total, completed = task["total"], task["completed"]
    values = f' max="{total}" value="{completed}"' if total else ''
    count = f'{completed:,} of {total:,} epochs checked' if total else ''
    elapsed = max(0, int(time()) - task["started"])
    gaps = task["gaps"]
    gap_note = f'{gaps} {"epoch" if gaps == 1 else "epochs"} with coverage gaps' if gaps else ''
    page = "/" + section + ("?" + urlencode(query) if query else "")
    progress = (
        f'<section class="panel retrieval" aria-labelledby="retrieval-heading" data-retrieval="{esc(task["id"])}" '
        f'data-page="{esc(page)}">'
        f'<div class="retrieval-heading"><h2 id="retrieval-heading">{title}</h2><strong id="retrieval-count">{count}</strong></div>'
        f'<progress id="retrieval-meter" aria-label="Fetch progress"{values}></progress>'
        f'<p id="retrieval-step" role="status">{esc(task["message"])}</p><div class="retrieval-meta">'
        f'<span id="retrieval-elapsed">Elapsed {elapsed // 60}m {elapsed % 60}s</span>'
        f'<span id="retrieval-gaps">{gap_note}</span></div>'
        '<p id="retrieval-connection" role="status" hidden></p>'
        '<noscript><p>Reload this page to check progress.</p></noscript></section>' + PROGRESS_SCRIPT)
    if compact:
        return progress
    # Reached only before the first statement exists: later fetches leave the pages in place.
    from .practical_setup_steps import continue_link
    return progress + continue_link(profile) + '<p class="retrieval-note">Your first statement will appear when the fetch finishes.</p>'


def render(section, root, profile, query, *, entered=None, error=""):
    from .practical_reports import (epoch_evidence, historical_review, market_price_panel, report_view,
                                    source_comparisons_view, statements_view)
    job_status = profile.get("job", {})
    notice = ""
    # The same failure as data, for Overview's needs-attention list: (message, link text, address).
    failure = None
    if section == "overview" and not profile.get("revenue_digest"):
        from .practical_setup_steps import failure_panel
        ways_on = failure_panel(profile)
        if ways_on:
            return ways_on
    if job_status.get("state") in {"Failed", "Interrupted"}:
        latest = last_completed_utc_month()
        if job_status.get("kind") == "revenue" and profile["end_month"] > latest:
            failure = (completed_month_message(latest), "Edit reporting period", "/settings#period")
            if section != "settings":
                notice = (f'<p class="notice" role="alert">{esc(completed_month_message(latest))} '
                          '<a href="/settings#period">Edit reporting period</a></p>')
        else:
            href, destination = {"wallets": ("/settings#retrieval", "Fetch data"),
                                 "capital": ("/settings#retrieval", "Fetch data"),
                                 "stake": ("/settings#retrieval", "Fetch data"),
                                 "verification": ("/" + HISTORICAL_REVIEW, "Historical review"),
                                 "capital-discovery": ("/stake?view=capital", "Kamino")}.get(
                                     job_status.get("kind"), ("/settings", "Settings"))
            failure = (job_status["message"], "Retry from " + destination, href)
            notice = (f'<p class="notice" role="alert">{esc(job_status["message"])} '
                      f'<a href="{href}">Retry from {esc(destination)}</a></p>')
        if not profile.get("revenue_digest") and (section in {"overview", "reports"} or (
                section == "stake" and current_tab(query) == "scenarios")):
            return notice
    elif job_status.get("state") == "Complete" and job_status.get("id") == query.get("retrieval") and query.get("retrieval"):
        notice = '<p class="retrieval-result" role="status">' + esc(job_status["message"]) + '</p>'
    capital_view = section == "stake" and query.get("view") == "capital"
    if job_status.get("state") == "Running":
        # Every page stays usable during a fetch and follows its progress.
        notice += loading(section, root, profile, query=query, compact=True)
    if capital_view and query.get("history"):
        from .practical_capital_dashboard import position_history
        return notice + position_history(root, profile, query["history"])
    if section == "settings":
        return notice + settings(root, profile)
    if section == "monthly" and query.get("month") and query["month"] not in months(profile["start_month"], profile["end_month"]):
        raise InputError("Choose a month in the reporting period.")
    tab = current_tab(query) if section == "stake" and not capital_view else ""
    if tab == "wallets":
        return notice + stake_tabs.wallets(root, profile, query)
    history = model.revenue(root, profile)
    if tab == "epochs":
        return notice + stake_tabs.epochs(root, profile, history, query)
    if section == "reports":
        if query.get("detail") == "epochs":
            return notice + epoch_evidence(history)
        view = report_view(query)
        if view == "historical":
            return notice + historical_review(root, profile, history, query)
        if view == "sources":
            return notice + source_comparisons_view(history)
        if view == "prices":
            return notice + market_price_panel(history)
    if section == "overview" and profile.get("revenue_digest") and not history["epochs"]:
        return notice + panel("No historical records for this period",
            '<p>Review the source coverage or try another reporting period.</p>'
            '<a href="/reports">Reports &amp; evidence</a> · <a href="/settings">Settings</a>')
    recorded = model.statement(root, profile, history)
    mode = financial_mode(profile) if section in {"overview", "monthly"} else "A"
    rows = recorded
    if mode == "E":
        from .practical_multi_stake import ALL_STAKE_SELECTION
        attribution = model.stake_history(root, dict(profile, stake_selection=ALL_STAKE_SELECTION), history,
                                          include_holdings=False, covered_only=True)
        rows = model.statement(root, profile, history, mode, attribution, covered_only=True)
    rows, view_note = financial_display(rows, recorded)
    # An estimate no month supports falls back to recorded results; the switch shows that view and why.
    unavailable = mode == "E" and rows is recorded
    if unavailable:
        mode = "A"
    if section == "overview":
        body = (section_links(*([("monthly-chart", "Chart")] if len(rows) > 1 else []),
                              ("monthly-results", "Monthly results"), ("calendar-years", "Calendar years"))
                + view_line(mode, unavailable=unavailable) + view_note
                + ("" if job_status.get("state") == "Running" else overview_page.attention(
                    overview_page.attention_items(root, profile, recorded, failure=failure),
                    dismiss=form("p-setup-done", '<button type="submit" class="secondary-action">Dismiss</button>')))
                + overview_page.overview(profile, rows, history, recorded))
        if failure:
            # The list carries the failure here, so the alert above it is not repeated.
            notice = ""
    elif section == "monthly":
        from .practical_monthly import page as monthly_page
        body = monthly_page(root, profile, query, rows, recorded, history, mode=mode, view_note=view_note,
                            entered=entered, error=error, unavailable=unavailable)
    elif section == "reports":
        body = statements_view(history, rows, profile.get("capital_performance", False))
    elif section == "stake":
        if capital_view:
            from .practical_capital_dashboard import view
            body = view(root, profile, history, rows, query)
        elif current_tab(query) == "scenarios":
            body = stake_tabs.scenarios(root, profile, history, recorded)
        else:
            body = stake_tabs.summary(root, profile, history, recorded)
    else:
        raise KeyError()
    return notice + body
