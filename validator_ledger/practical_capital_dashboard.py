"""Private Personal Capital Performance view on the existing local dashboard."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPException
from itertools import groupby
from urllib.parse import urlencode

from . import practical_capital as capital
from . import practical_statement as model
from .allocation import month_start, next_month, utc
from .dashboard_html import (_exact_sol, button, grid, esc, form, form_rejected, input_field as field, page_destination, section_links, sol_amount, sol_text,
                             select_field as select)
from .dashboard_profile import InputError
from .practical_dashboard import panel, pnl_amount, table
from .practical_jobs import job
from .practical_provider_forms import checkbox
from .practical_stake import wallets
from .amounts import require

ROUTE = "/stake?view=capital"
ASSETS = {"Vault": "vSOL", "JPool": "JSOL", "SolBlaze": "bSOL", "Definity": "definSOL"}
REPORT_LINKS = ('<a href="/download?kind=monthly&amp;performance=1">Monthly CSV with capital analysis</a> · '
                '<a href="/download?kind=annual&amp;performance=1">Annual CSV with capital analysis</a> · '
                '<a href="/download?kind=print&amp;performance=1">Print with capital analysis</a>')
JPOOL_RANGE_WINDOW = 16
# A stake source that can't be reached leaves a gap, never a failed fetch. The captures turn malformed answers
# into gaps themselves, so a KeyError or ValueError reaching here is a bug and fails the job.
SOURCE_ERRORS = (OSError, HTTPException)


def signed_sol(n, *, exact=False):
    """A signed SOL amount, coloured by sign. Rounded for the screen; exact=True keeps every digit, for print."""
    if n is None:
        return pnl_amount(n)
    text = esc(_exact_sol(n, True)) if exact else sol_amount(n, signed=True)
    return f'<span class="pnl-{"gain" if n > 0 else "loss"}">{text}</span>' if n else text


def chart(rows):
    series = (("economic_profit_sol", "Validator return before Kamino", "chart-series-a"),
              ("allocated_pnl_sol", "Kamino change", "chart-series-b"))
    values = [abs(r[key]) for r in rows for key, _, _ in series if r[key] is not None]
    if not values:
        return '<p>No priced observations in the reporting period.</p>'
    peak = max(values) or Decimal(1)
    spacing = 610 / len(rows)
    width = min(22, spacing * .34)
    marks = []
    for i, row in enumerate(rows):
        x = 70 + (i + .5) * spacing
        for j, (key, label, color) in enumerate(series):
            n = row[key]
            if n is None:
                continue
            h = float(abs(n) / peak) * 78
            left = x + (j - 1) * width
            shape = (f'<rect x="{left:.3f}" y="{94-h if n > 0 else 94:.3f}" width="{width:.3f}" height="{h:.3f}"/>'
                     if n else f'<circle cx="{left + width/2:.3f}" cy="94" r="2"/>')
            marks.append(f'<g class="{color}"><title>{esc(row["month"])} · {esc(label)} · {esc(sol_text(n, signed=True))} SOL</title>{shape}</g>')
        if i % max(1, (len(rows) + 6) // 7) == 0:
            marks.append(f'<text class="chart-tick" x="{x:.2f}" y="194" text-anchor="middle">{esc(row["month"])}</text>')
    return ('<p><span class="capital-earnings">■</span> Validator return before Kamino · '
            '<span class="capital-investment">■</span> Kamino change · SOL</p>'
            '<svg class="chart" viewBox="0 0 700 200" width="100%" role="img" aria-label="Monthly validator return and Kamino change in SOL">'
            f'<text class="chart-tick" x="0" y="20">{peak:,.0f}</text><text class="chart-tick" x="0" y="98">0</text><text class="chart-tick" x="0" y="174">−{peak:,.0f}</text>'
            '<path d="M66 16h620 M66 172h620" class="chart-grid"/><path d="M66 94h620" class="chart-zero"/>'
            + "".join(marks) + '</svg>')


def monthly_table(rows, *, exact=False):
    if not rows:
        return '<p>No reporting months are available for this period.</p>'
    keys = ("allocated_pnl_sol", "economic_profit_sol", "combined_return_sol")
    records = rows
    if len(rows) > 1:
        total = {key: model.complete_sum(r[key] for r in rows) for key in keys}
        records = [*rows, dict(total, month="Selected period")]
    body = ('<div class="period-table kamino-months">'
            + table(["Month", "Kamino change", "Validator before Kamino", "After Kamino"],
                    ([esc(r["month"]), *(signed_sol(r[key], exact=exact) for key in keys)] for r in records), row_headers=True)
            + '</div>')
    body += ('<p>All amounts in SOL. Validator return includes expenses and operator labor, '
             'converted at the last available historical fixing in each month. '
             'After Kamino adds the signed change for the month.</p>')
    if any(row[key] is None for row in rows for key in keys):
        body += '<p>Blank amounts indicate missing history or validator inputs. The period total requires every month.</p>'
    return body


def current_panel(result, owners):
    by_wallet = {}
    for p in result["positions"]:
        by_wallet.setdefault(p["wallet"], []).append(result["current"][p["obligation"]])
    total = model.complete_sum(p["latest_pnl_sol"] for positions in by_wallet.values() for p in positions)
    title = signed_sol(total) + " SOL" if total is not None else "Unavailable"
    rows = []
    for address, positions in by_wallet.items():
        dates = sorted({p["latest_pnl_at"][:10] for p in positions if p["latest_pnl_at"]})
        observed = " – ".join(dates[:1] + dates[-1:] if len(dates) > 1 else dates)
        pnl = model.complete_sum(p["latest_pnl_sol"] for p in positions)
        rows.append([esc(owners.get(address, {}).get("label", address)), signed_sol(pnl), str(len(positions)), esc(observed or "—")])
    basis = "LST stake rate" if result["use_stake_rate"] else "Market prices"
    refresh = '<a href="/settings#retrieval">Refresh wallets</a>'
    return panel("Latest cumulative Kamino PnL",
                 f'<div class="capital-total"><strong class="capital-current">{title}</strong>{refresh}</div>'
                 '<p class="report-meta">Latest saved totals for included positions · ' + esc(basis) + '</p>'
                 + table(["Wallet", "Cumulative PnL (SOL)", "Included positions", "Captured (UTC)"], rows))


def position_history(root, profile, obligation):
    from .practical_kamino_positions import positions
    from .practical_kamino_sources import read_position
    vote = profile["vote"]
    position = next((p for p in positions(root, vote) if p["obligation"] == obligation), None)
    require(position is not None, "Choose an included position")
    capture = read_position(root, vote, position, profile.get("kamino_stake_rate", False))
    history = capture.get("history", [])
    content = ""
    content += '<p>Kamino’s cumulative observations for this position, independent of the statement period.</p>'
    # Saved issue text says "retrieval"; the app says "fetch".
    status = " · ".join(filter(None, (capture.get("status"), capture.get("coverage"), *capture.get("issues", []))))
    status = status.replace("retrieval", "fetch")
    if status:
        content += f'<p>{esc(status)}</p>'
    if history and capture.get("multiply_verified"):
        first, last = history[0]["timestamp"][:10], history[-1]["timestamp"][:10]
        content += f'<p>PnL observations from {esc(first)} through {esc(last)} (UTC).'
        if capture["metrics"] and capture["metrics"][0]["timestamp"][:10] < first:
            content += f' Collateral metrics begin on {esc(capture["metrics"][0]["timestamp"][:10])}.'
        content += '</p>'
        content += table(["Observation (UTC)", "Event", "Cumulative PnL (SOL)"],
                         ([esc(r["timestamp"]), esc(r["event"]), signed_sol(Decimal(r["pnl_sol"]))]
                          for r in reversed(history)))
    else:
        content += '<p>No verified position observations are available for this pricing basis.</p>'
    return panel(ASSETS[position["provider"]] + " position history", content)


def view(root, profile, history, baseline, query):
    from .practical_kamino_positions import discovery_index
    result = capital.performance(root, profile, history, baseline=baseline, include_attribution=False)
    registry = wallets(root, profile["vote"])
    selected = result["positions"]
    enabled = result["includes_investment_pnl"]
    switch = form("p-capital-settings", checkbox("enabled", "Show the SOL adjustment on the Monthly ledger and enable report exports", enabled)
                  + select("Kamino valuation", "valuation", [("oracle", "Market prices (API default)"),
                           ("stake", "LST stake rate")], "stake" if result["use_stake_rate"] else "oracle")
                  + button("Apply analysis settings"))
    settings = ('<details><summary>Valuation and reports</summary><div id="capital-settings">' + switch
                + ('<p>' + REPORT_LINKS + '</p>' if enabled else '') + '</div></details>')
    if not registry:
        return panel("Kamino wallets", '<p>Register a wallet to find its Multiply positions.</p>'
                     + page_destination("/stake?view=wallets", "Register a wallet"))
    wallet_options = [(w["address"], w["label"]) for w in registry]
    owners = {w["address"]: w for w in registry}
    found, latest = discovery_index(root, profile["vote"])
    found = [p for p in found if p["wallet"] in owners]
    included = {p["obligation"] for p in selected}
    last_job = profile.get("job", {})
    discovering = last_job.get("kind") == "wallets" and last_job.get("state") == "Running"
    discovered = ""
    if found:
        listings = []
        for p in found:
            if p["obligation"] in included:
                action = "Included"
            elif discovering:
                action = "Checking wallets"
            elif not owners[p["wallet"]].get("start_date"):
                action = '<a href="/stake?view=wallets">Set wallet ownership date</a>'
            else:
                action = form("p-capital-include", f'<input type="hidden" name="obligation" value="{esc(p["obligation"])}">'
                              + button("Include & load history"))
            listings.append([esc(owners[p["wallet"]]["label"]), esc(ASSETS[p["provider"]]), esc(p["obligation"]),
                             esc(p.get("status", "")), action])
        discovered += table(["Wallet", "LST", "Position", "Kamino coverage", "Include"], listings)
    elif not discovering:
        discovered = ('<p>No saved positions are available to include.</p>' if latest else
                      '<p>Wallets are checked when added. Use <a href="/settings#retrieval">Refresh wallets</a> '
                      'to check wallets already in this workspace.</p>')
    seed = next((p for p in [*selected, *found] if p["obligation"] == query.get("candidate")), {})
    allocation = next((a for a in seed.get("allocations", []) if a["start_date"] == query.get("from")), {})
    # A rejected edit is shown again as the same edit, so its typed values return and a second save still edits.
    rejected = form_rejected.get() or {}
    editing = (rejected["fields"].get("edit_start", "") if rejected.get("action") == "p-capital-position"
               else allocation.get("start_date"))
    edit_start = f'<input type="hidden" name="edit_start" value="{esc(editing)}">'
    alloc = form("p-capital-position", edit_start + grid(select("Registered wallet", "wallet", wallet_options, seed.get("wallet")),
        select("Collateral", "provider", list(ASSETS.items()), seed.get("provider")),
        field("Kamino lending market", "market", seed.get("market"), required=True),
        field("Multiply obligation", "obligation", seed.get("obligation"), required=True),
        field("Share from (UTC)", "start_date", allocation.get("start_date"), "date"),
        field("Share until (exclusive UTC)", "end_date", allocation.get("end_date"), "date"),
        field("Share supporting this validator (%)", "allocation_pct", allocation.get("allocation_pct", "100"), "number"),
        field("Note (optional)", "evidence", allocation.get("evidence")))
        + button("Save position settings"))
    discovery_body = ('<p>Choose which positions to include. The default share is 100% during recorded ownership.</p>'
                      + discovered) if found else discovered
    if selected and all(p["obligation"] in included for p in found):
        discovery_panel = ('<details><summary>Discovered positions</summary><div id="kamino-positions">'
                           + discovery_body + '</div></details>')
    else:
        discovery_panel = panel("Kamino positions", discovery_body, anchor="kamino-positions")
    manage = (discovery_panel + '<details id="allocate"' + (' open' if seed else '') + '><summary>Advanced position settings</summary>'
              + '<p>Add an unlisted position or adjust its share for specific dates. Blank dates use wallet ownership dates.</p>'
              + alloc + '</details>')
    position_links = (("kamino-positions", "Discovered positions"), ("capital-settings", "Valuation and reports"))
    if not selected:
        return section_links(*position_links) + manage + settings
    selected_rows = []
    for p in selected:
        current = result["current"][p["obligation"]]
        links = []
        for a in p["allocations"]:
            edit = ROUTE + "&amp;" + esc(urlencode({"candidate": p["obligation"], "from": a["start_date"]})) + "#allocate"
            label = f'{a["start_date"]} – {a.get("end_date") or "ongoing"} · {a["allocation_pct"]}%'
            links.append(f'<a href="{edit}">{esc(label)}</a>')
        href = ROUTE + "&" + urlencode(dict(history=p["obligation"]))
        selected_rows.append([esc(ASSETS[p["provider"]]), esc(p["obligation"]) + '<br>' + page_destination(href, "Open position history"),
            '<br>'.join(links), signed_sol(current["latest_pnl_sol"]),
            esc(" · ".join(filter(None, (current.get("coverage"), *(current.get("issues") or [])))))])
    current = table(["LST", "Included position", "Effective share", "Cumulative PnL (SOL)", "Coverage"], selected_rows)
    detail_rows = []
    for d in result["periods"]:
        basis = d.get("coverage", "") + " · " + " · ".join(d.get("issues", []))
        manual = d.get("manual", {})
        if d["manual_applied"]:
            basis += " · Manual interval PnL: " + manual["evidence"]
        marks = esc(d["opening_mark"] or "—") + '<br>' + esc(d["closing_mark"] or "—")
        detail_rows.append([esc(d["obligation"]), esc(d["start"] + " – " + d["end"]), signed_sol(d["cumulative_sol"]),
                            signed_sol(d["pnl_sol"]), marks, esc(basis)])
    detail = table(["Position", "Interval (exclusive end)", "Closing cumulative PnL (SOL)",
                    "Interval PnL (SOL)", "Boundary observations (UTC)", "Coverage"], detail_rows)
    position_options = [(p["obligation"], ASSETS[p["provider"]] + " · " + p["obligation"]) for p in selected]
    overrides = form("p-capital-override", grid(select("Selected obligation", "obligation", position_options),
        field("Interval start", "start_date", kind="date", required=True),
        field("Interval end (exclusive)", "end_date", kind="date", required=True),
        field("Whole-position interval PnL (SOL)", "pnl_sol", kind="number"),
        field("Whole-position interval PnL (historical USD)", "pnl_usd", kind="number"),
        field("PnL evidence and valuation basis", "evidence", required=True)) + button("Save interval override"))
    overrides += '<p>Use an interval shown above. The allocation percentage is applied after the override. Blank amounts restore the provider calculation.</p>'
    cost = form("p-capital-cost", grid(select("Expense month", "month", [(r["month"], r["month"]) for r in baseline]),
        field("Avoidable share of booked invoices (USD)", "avoidable_expenses_usd", kind="number"),
        field("Invoice reference or confirmed zero-cost basis", "evidence", required=True)) + button("Save expense allocation"))
    cost += '<p>Enter costs already charged in the monthly validator ledger that would disappear without personal capital. Keep financing costs embedded in position PnL out of this amount.</p>'
    monthly = panel("Monthly PnL in SOL", monthly_table(result["months"])
                    + '<details><summary>Monthly chart</summary>' + chart(result["months"]) + '</details>', anchor="kamino-monthly")
    return (section_links(("kamino-monthly", "Monthly PnL"), ("included-positions", "Included positions"), *position_links)
            + current_panel(result, owners) + monthly
            + '<details><summary>Included positions and allocations</summary><div id="included-positions">'
            + current + '</div></details>'
            + manage + settings + '<details><summary>Historical PnL evidence</summary>' + detail
            + '</details><details><summary>Manual interval PnL</summary>' + overrides
            + '</details><details><summary>Incremental operating expenses</summary>' + cost + '</details>')


def capture_wallet_sources(root, vote, registry, progress, *, refresh, pool_since=None):
    from .practical_kamino_positions import discover_positions, discovery_index
    from .practical_multi_stake import MANUAL_PROVIDERS
    from .practical_native_stake import capture_native
    from .practical_pool_sources import capture_current, checked_wallet_providers
    from .practical_stake_extra import EXTRA_PROVIDERS

    addresses = [w["address"] for w in registry]
    saved = set() if refresh else checked_wallet_providers(root, vote, pool_since=pool_since)
    checked = {} if refresh else discovery_index(root, vote)[1]
    gaps = lookups = discoveries = 0
    for i, address in enumerate(addresses, 1):
        for provider in MANUAL_PROVIDERS:
            if (address, provider) in saved or provider in EXTRA_PROVIDERS:   # no current wallet check
                continue
            progress(f"Checking {provider} for wallet {i} of {len(addresses)}", 0, None)
            observation = (capture_native(root, vote, address) if provider == "Native"
                           else capture_current(root, vote, provider, address))
            lookups += 1
            gaps += observation["coverage"] != "current only"
        if address not in checked:
            progress(f"Checking Kamino positions for wallet {i} of {len(addresses)}", 0, None)
            discovery = discover_positions(root, vote, address)
            discoveries += 1
            gaps += bool(discovery.get("issues"))
    if not lookups and not discoveries:
        return "Reused saved wallet data."
    message = f"Saved {lookups} current provider checks and checked {discoveries} wallets for Kamino."
    return message + (f" {gaps} checks had coverage gaps." if gaps else "")


def capture_kamino_history(root, profile, selected, progress, *, refresh):
    from .practical_kamino_sources import capture_position, read_position
    vote = profile["vote"]
    notes = []
    rate = profile.get("kamino_stake_rate", False)
    first, last = profile["start_month"], profile["end_month"]
    end = next_month(month_start(last))
    for i, position in enumerate(selected, 1):
        previous = read_position(root, vote, position, rate)
        retrieved = previous.get("sources", {}).get("history", {}).get("utc")
        bounded = previous.get("start_month") is not None
        covered = (retrieved and utc(retrieved) >= end and previous["sources"]["history"]["http"] == 200
                   and (not bounded or previous["start_month"] <= first and last <= previous["end_month"]))
        if refresh or not covered:
            progress(f"Fetching Kamino history for position {i} of {len(selected)}", 0, None)
            result = capture_position(root, vote, position, None, None, rate)
            notes.append(" · ".join([result["coverage"], *result["issues"]]) + ".")
    return " ".join(notes)


def capture_directed_history(root, profile, registry, progress, *, get_epochs, reingest=False):
    from .practical_directed_estimates import capture_nav, capture_wallet
    from .practical_directed_history import capture_history, wallet_scope

    scans = []
    providers = set()
    for i, wallet in enumerate(registry, 1):
        scope = wallet_scope(profile, wallet)
        if scope:
            progress(f"Checking directed stake history for wallet {i} of {len(registry)}", 0, None)
            scan = capture_history(root, profile["vote"], wallet["address"], *scope,
                                   reingest=reingest, discover_definity=True)
            scans.append(scan)
            providers.update(capture_wallet(root, profile["vote"], scan, get_epochs=get_epochs,
                                            ownership_end=wallet.get("end_date"), reingest=reingest))
    if providers:
        progress("Checking historical liquid staking rates", 0, None)
        capture_nav(root, profile["vote"], providers, reingest=reingest)
    if not scans:
        return ""
    events = sum(len(scan["events"]) for scan in scans)
    incomplete = any(scan["scan_state"] != "reached start" or scan["issues"] for scan in scans)
    message = f"Saved on-chain direction events for registered wallets ({events} found)."
    return message + (" Some transaction history is still incomplete." if incomplete else "")


def _capture_jpool_allocations(root, vote, requested, progress):
    from . import practical_jpool as jpool
    from .practical_pool_sources import capture_jpool_epoch, capture_jpool_range

    checked = gaps = 0
    total = len(requested)
    issue = ""
    for _, window in groupby(sorted(requested), key=lambda epoch: epoch // JPOOL_RANGE_WINDOW):
        batch = list(window)
        if total > 1:
            progress(f"Checking JPool allocation coverage for epochs {batch[0]}–{batch[-1]}", checked, total, gaps)
            published, issue = capture_jpool_range(root, vote, batch)
            if issue:
                break
            advertised = [epoch for epoch in batch if epoch in published]
            omitted = len(batch) - len(advertised)
            checked += omitted
            gaps += omitted
            batch = advertised
        for epoch in batch:
            progress(f"Checking historical JPool allocation for epoch {epoch}", checked, total, gaps)
            result = capture_jpool_epoch(root, vote, epoch)
            if not result.get("deferred"):
                checked += 1
                gaps += result["coverage"] != "validator only"
            if result.get("deferred") or result.get("detail") in (jpool.CHALLENGE, jpool.RATE_LIMIT):
                issue = result["detail"]
                break
        if issue:
            break

    notes = []
    if issue in (jpool.CHALLENGE, jpool.RATE_LIMIT, jpool.MISSING):
        progress("Paused historical JPool allocation checks", checked, total, gaps)
        wait = "up to four hours" if issue == jpool.CHALLENGE else "up to five minutes"
        notes.append(f"{issue}. Historical JPool requests paused for {wait}.")
    elif issue:
        notes.append(f"{issue}. Stopped the remaining JPool allocation checks for this fetch.")
    elif checked:
        progress("Saved JPool allocation checks", checked, total, gaps)
    if checked:
        notes.append(f"JPool allocations available for {checked - gaps} of {checked} checked epochs.")
    return " ".join(notes)


def _gaps(source, count, noun, state="missing"):
    return f"{source}: {count} {noun}{'' if count == 1 else 's'} {state}." if count else f"{source}: no gaps."


def _gap_count(read, fallback):
    """The gap count a capture returns, or ``fallback`` when its source fails: a failure never stops the fetch."""
    try:
        return read()
    except SOURCE_ERRORS:
        return fallback


def _pool_steps(root, profile, history, epochs, progress):
    """Saved pools' stake history and rates, then the registered wallets' token history, as fetch notes."""
    from . import practical_lst as lst
    vote, notes = profile["vote"], []
    pools = lst.pools(root, vote)
    several = len(pools) > 1   # the captures count each pool's epochs and token accounts separately
    if not pools:
        notes.append("No liquid staking pool saved.")
    elif epochs:
        held = _gap_count(lambda: lst.capture_pool_history(root, vote, epochs),
                          dict(gaps=len(epochs) * len(pools), unchecked=0))
        rates = _gap_count(lambda: lst.capture_rate_points(root, vote, epochs)["gaps"], len(pools))
        notes += [_gaps("Liquid staking pool history", held["gaps"], "pool epoch" if several else "epoch"),
                  _gaps("Liquid staking token rates", rates, "pool", "without a rate")]
        if held["unchecked"]:
            one = held["unchecked"] == 1
            notes.append(f"Liquid staking pools: {held['unchecked']} pool{'' if one else 's'} not checked for other "
                         f"validators, so {'its' if one else 'their'} stake still counts.")
    progress("Reading your liquid staking token history")
    registry = wallets(root, vote)
    if pools and not registry:
        notes.append("No wallet registered for liquid staking token history.")
    elif pools:
        tokens = _gap_count(lambda: lst.capture_wallet_tokens(root, profile, history)["gaps"], len(registry) * len(pools))
        notes.append(_gaps("Liquid staking token history", tokens, "wallet token account" if several else "wallet",
                           "incomplete"))
    return notes


def capture_stake_pools(root, profile, history, epochs, progress):
    """Marinade auction results, liquid staking pool history and wallet token history for completed epochs.

    The saved liquid staking token list is refreshed even without a saved pool, so one can be offered."""
    from . import practical_lst as lst
    from . import practical_marinade as marinade

    vote, notes = profile["vote"], []
    progress("Reading Marinade auction results")
    if epochs:
        wanted = len(set(epochs) | {e - 1 for e in epochs})
        failed = _gap_count(lambda: len(marinade.capture_auctions(root, vote, epochs)["failed"]), wanted)
        notes.append(_gaps("Marinade auction results", failed, "epoch"))
    else:
        notes.append("Marinade auction results: no completed epoch to check.")
    progress("Reading liquid staking pool history")
    try:
        lst.refresh_list(root, vote)
    except SOURCE_ERRORS:
        notes.append("Liquid staking token list not refreshed; the saved list is kept.")
    try:
        notes += _pool_steps(root, profile, history, epochs, progress)
    except lst.DamagedSave as exc:   # named, and the rest of the fetch goes on
        notes.append(f"{exc}, so liquid staking pools were skipped.")
    return " ".join(notes)


def capture_phase_bonds(root, profile, history, progress):
    """Phase bonds backing the validator's identities. Only a failed read adds a note. A public example has none."""
    from . import practical_phase_bonds as phase_bonds
    if profile.get("public_example"):
        return ""
    progress("Checking for Phase bonds")
    result = phase_bonds.capture_bonds(root, profile, history)
    problem = result.get("problem")
    return ("Phase bond not checked." + (f" {problem}." if problem else "")) if result["unchecked"] else ""


def capture_personal_sources(root, profile, history, progress, *, reingest):
    """Archive supported sources when a reporting period is fetched."""
    from .practical_jobs import capture_delegation
    from .practical_kamino_positions import positions
    from .practical_pool_sources import has_jpool_capture

    vote = profile["vote"]
    epochs = history["epochs"]
    now = datetime.now(timezone.utc)
    completed = [e for e in epochs if utc(e["end"]) <= now]
    notes = []
    if completed:
        notes.append(capture_delegation(root, vote, completed, progress, reingest=reingest))
        requested = [e["epoch"] for e in completed if reingest or not has_jpool_capture(root, vote, e["epoch"])]
        notes.append(_capture_jpool_allocations(root, vote, requested, progress))
    registry = wallets(root, vote)
    if registry:
        notes.append(capture_directed_history(root, profile, registry, progress, get_epochs=lambda: epochs, reingest=reingest))
        pool_since = datetime.now(timezone.utc) - timedelta(days=1)
        notes.append(capture_wallet_sources(root, vote, registry, progress, refresh=False, pool_since=pool_since))
    notes.append(capture_kamino_history(root, profile, positions(root, vote), progress, refresh=reingest))
    notes.append(capture_stake_pools(root, profile, history, [e["epoch"] for e in completed], progress))
    notes.append(capture_phase_bonds(root, profile, history, progress))
    return " ".join(filter(None, notes))


def submit(app, profile, fields):
    from .practical_kamino_positions import candidates, positions, save_position
    from .practical_kamino_sources import read_position
    root, vote, action = app.root, profile["vote"], fields["action"]
    selected = []
    if action == "p-capital-settings":
        if fields.get("valuation") not in ("oracle", "stake"):
            raise InputError("Choose a Kamino valuation", field="valuation")
        rate = fields["valuation"] == "stake"
        changed = rate != profile.get("kamino_stake_rate", False)
        profile.update(capital_performance=fields.get("enabled") == "yes", kamino_stake_rate=rate)
        if changed:
            selected = positions(root, vote)
    elif action == "p-capital-position":
        selected = [save_position(root, vote, fields)]
    elif action == "p-capital-cost":
        actual = model.statement(root, profile, model.revenue(root, profile))
        row = next((r for r in actual if r["month"] == fields["month"]), None)
        if row is None:
            raise InputError("Select a reporting month", field="month")
        capital.save_cost(root, vote, fields, row["actual_expenses_usd"], profile.get("stake_selection", capital.DEFAULT_SELECTION))
    elif action == "p-capital-override":
        p = next((p for p in positions(root, vote) if p["obligation"] == fields["obligation"]), None)
        if p is None:
            raise InputError("Choose a selected obligation", field="obligation")
        capital.save_override(root, vote, p, fields, profile.get("kamino_stake_rate", False))
    elif action == "p-capital-include":
        position = next((p for p in candidates(root, vote) if p["obligation"] == fields["obligation"]), None)
        require(position is not None, "Choose a discovered Multiply position")
        selected = [save_position(root, vote, position, include=True)]
    else:
        raise ValueError("Unknown capital action")
    include = action == "p-capital-include"
    pending = []
    for position in selected:
        saved = read_position(root, vote, position, profile.get("kamino_stake_rate", False))
        if not (saved.get("history") if include else saved):
            pending.append(position)
    if not pending:
        return None

    def work(candidate, progress):
        return capture_kamino_history(root, candidate, pending, progress, refresh=include)

    job(app, profile, "capital", "Preparing read-only Kamino request", work)
    return ROUTE + "&retrieval=" + profile["job"]["id"]
