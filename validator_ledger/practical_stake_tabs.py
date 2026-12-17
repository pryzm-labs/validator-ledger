"""Your stake: one page with five tabs. Each tab has its own address and builds only what it shows."""
from .dashboard_html import button, view_navigation

TABS = {
    "summary": ("/stake", "Summary"),
    "epochs": ("/stake?view=epochs", "By epoch"),
    "wallets": ("/stake?view=wallets", "Wallets"),
    "scenarios": ("/stake?view=scenarios", "Scenarios"),
    "capital": ("/stake?view=capital", "Kamino"),
}


def current_tab(query):
    """The tab a request opens: a valid view first, then the addresses used before the tabs existed."""
    view = query.get("view")
    if view in TABS:
        return view
    if query.get("wallets") == "edit" or query.get("wallet"):
        return "wallets"
    if query.get("epoch") or query.get("holdings") == "1":
        return "epochs"
    return "summary"


def navigation(query):
    return view_navigation("Your stake views", TABS, current_tab(query), swap=".page")


def wallets(root, profile, query):
    """The wallet list and form, then how far each month's directed stake is covered. Builds no statement."""
    from . import practical_statement as model
    from .practical_dashboard import panel, wallet_editor
    from .practical_directed_estimates import wallet_estimates
    from .practical_directed_history import saved_wallet_history
    from .practical_pool_pages import lst_panel
    from .practical_pool_sources import latest_directed_wallet_amounts
    from .practical_provider_forms import directed_panel
    from .practical_stake import wallets as registered

    registry = registered(root, profile["vote"])
    body = panel("Wallets and ownership dates", wallet_editor(registry, query), anchor="wallets") + lst_panel(root, profile)
    if not registry:
        # Nothing to cover yet, so the revenue evidence is not read.
        return body
    history = model.revenue(root, profile)
    reports = model.stake_history(root, profile, history, include_holdings=False)
    scans = saved_wallet_history(root, profile, registry)
    estimated = wallet_estimates(root, profile["vote"], scans, history["epochs"], registry=registry)
    latest = latest_directed_wallet_amounts(root, profile["vote"], {w["address"] for w in registry})
    return body + directed_panel(profile, history, reports, registry, scans, estimated, latest)


def vault_records(results, registry, show_holdings):
    """Vault-only source records for every epoch: delegation, allocation and top-100 ranking, and wallet holdings."""
    from decimal import Decimal
    from .dashboard_html import esc, status_label, table_note
    from .practical_dashboard import fmt, table

    epochs = sorted(results.values(), key=lambda row: row["epoch"], reverse=True)
    personal_rows, allocation_rows = [], []
    for r in epochs:
        share = r["personal_active_pct"]
        share_cell = '&lt;0.01' if share is not None and 0 < Decimal(share) < Decimal("0.01") else fmt(share, "pct_active")
        estimate = r["providers"]["Vault"].get("gap_estimate")
        coverage = "Available" if r["target_slot"] is not None else (
            status_label("estimated", f'from epoch {estimate["epoch"]}') if estimate else "Unavailable")
        personal_rows.append([esc(r["epoch"]), fmt(r["personal_directed_lamports"], "net"),
                              fmt(r["personal_active_lamports"], "net"), share_cell, coverage])
        rank_last = r["ranking"].get("rank_without_last")
        rank_without = (f'{r["rank_without"]}–{rank_last}' if rank_last is not None and r["rank_without"] != rank_last
                        else r["rank_without"])
        rank = fmt(r["rank"], "rank")
        if r.get("ranking_gap_estimate"):
            rank += table_note("Vault ranking and dependent target. " + r["ranking"]["rule"] + ".")
        active_bonus = fmt(r["bonus_active_lamports"], "net")
        if r["bonus_active_lamports"] is not None and (r["bonus_basis"].startswith("reporting-period")
                                                       or "matching_active" in (estimate or {}).get("fields", ())):
            active_bonus += table_note(r["bonus_basis"].capitalize())
        allocation_rows.append([
            esc(r["epoch"]), fmt(r["vault_active_lamports"], "net"), fmt(r["total_directed_lamports"], "net"),
            fmt(r["personal_directed_pct"], "pct_directed"), rank,
            fmt(rank_without, "rank"), fmt(r["dependent_target"], "net"), active_bonus,
        ])
    total = len(epochs)
    epoch_label = "epoch" if total == 1 else "epochs"
    snapshots = sum(r["target_slot"] is not None for r in epochs)
    directed = sum(r["personal_directed_lamports"] is not None for r in epochs)
    body = (f'<p>Vault records below. Wallet direction recorded for {directed} of {total} {epoch_label}. '
            f'Vault snapshots available for {snapshots} of {total}. Other providers are under '
            '<a href="#provider-coverage">Attribution by epoch</a>.</p>')
    if registry and directed < snapshots:
        body += '<p>Check that your wallet ownership dates cover the epochs you want to attribute.</p>'
    ranked = next((r for r in epochs if r["dependent_target"] is not None), None)
    if ranked:
        active_bonus = ranked["bonus_active_lamports"]
        body += (f'<p><strong>Vault top-100, epoch {ranked["epoch"]}</strong> · Dependent bonus target '
                 f'{fmt(ranked["dependent_target"], "net")} SOL · '
                 + (f'Active bonus estimate {fmt(active_bonus, "net")} SOL' if active_bonus is not None
                    else 'Active bonus unavailable') + '</p>')
    body += (f'<details><summary>Vault delegation by epoch ({total})</summary>' + table(
        ["Epoch", "Your direction · SOL equiv.", "Your active stake · SOL", "Validator share · %", "Vault snapshot"],
        personal_rows) + '</details>')
    body += '<details><summary>Vault allocation and top-100 ranking</summary>' + table(
        ["Epoch", "Vault active SOL", "Total directed SOL equivalent", "Your directed %", "Rank",
         "Rank without your stake", "Dependent target SOL", "Active bonus SOL"], allocation_rows) + '</details>'
    if registry and show_holdings:
        body += '<details id="holdings" open><summary>Wallet direction and inclusive vSOL holdings</summary>' + table(
            ["Epoch", "Wallet label", "Inclusive vSOL", "Directed SOL equivalent", "Direction evidence", "Ownership basis"],
            ([esc(r["epoch"]), esc(w["label"]), fmt(w["inclusive_vsol_base_units"], "net"), fmt(w["directed_lamports"], "net"),
              esc(w["direction_evidence"]), esc(w["ownership_status"])] for r in results.values() for w in r["wallets"])) + '</details>'
    elif registry:
        body += '<p><a href="/stake?view=epochs&amp;holdings=1#holdings">View wallet holdings</a></p>'
    opened = ' open' if snapshots == 0 or show_holdings else ''
    return f'<details id="vault-records"{opened}><summary>Vault records</summary>' + body + '</details>'


def epochs(root, profile, history, query):
    """One epoch's attribution with its manual inputs, then the Vault source records. Builds no statement."""
    from . import practical_statement as model
    from .practical_directed_estimates import wallet_estimates
    from .practical_directed_history import saved_wallet_history
    from .practical_provider_forms import provider_panel
    from .practical_stake import wallets as registered

    show_holdings = query.get("holdings") == "1"
    registry = registered(root, profile["vote"])
    results = model.stake_history(root, profile, history, include_holdings=show_holdings)
    if not results:
        return '<p><a href="/settings">Fetch historical revenue</a> to see each epoch.</p>'
    scans = saved_wallet_history(root, profile, registry)
    estimated = wallet_estimates(root, profile["vote"], scans, history["epochs"], registry=registry)
    return (provider_panel(root, profile, history, results, registry, query, scans, estimated)
            + vault_records(results, registry, show_holdings)
            + '<p><a href="/download?kind=capital">Download private personal contribution report</a></p>')


def direct_stake(profile, rows, results, registry, without, without_bonus):
    """Period revenue with and without the operator's direct stake (view B), then what pool matching adds (view C).

    Returns the two blocks of markup; the second is empty when there is no matching to show."""
    from . import practical_statement as model
    from .dashboard_html import esc
    from .practical_dashboard import panel, selected_provider_names, stake_revenue_summary
    from .practical_multi_stake import DEFAULT_SELECTION

    epochs_ = list(results.values())
    if not epochs_:
        return '<p><a href="/settings">Fetch historical revenue</a> to start the comparison.</p>', ""
    estimate_enabled = model.vault_estimate_enabled(profile)
    total = len(epochs_)
    epoch_label = "epoch" if total == 1 else "epochs"
    directed = sum(r["personal_directed_lamports"] is not None for r in epochs_)
    active = sum(r["personal_active_pct"] is not None for r in epochs_)
    estimated = sum(r["period_target_estimate"] and r["personal_active_pct"] is not None for r in epochs_)
    comparison = ('<p>Available historical revenue after network charges. The estimate removes earnings attributed to your '
                  'direct stake with the selected providers (' + esc(selected_provider_names(profile))
                  + ') and holds network charges fixed. Choose providers under '
                  '<a href="/stake#providers">Providers and matching</a>.</p>')
    if estimate_enabled:
        comparison += (f'<p><strong>Vault target estimate on.</strong> Estimated active stake for {estimated} of {total} '
                       f'{epoch_label}. The estimate uses the recorded Vault active total and assumes targets had time to activate.</p>')
    comparison += stake_revenue_summary(rows, without, estimate_enabled=estimate_enabled)
    if active < total and "Vault" in profile.get("stake_selection", DEFAULT_SELECTION)["providers"]:
        coverage = "available" if estimate_enabled else "known"
        comparison += f'<p><strong>Active Vault stake share {coverage} for {active} of {total} {epoch_label}.</strong> '
        if directed:
            comparison += f'Vault wallet directions are available for {directed} of {total} {epoch_label}. '
            comparison += 'Vault targets can take several epochs to activate.'
        comparison += '</p>'
    if not registry and active == 0:
        comparison += '<p><a href="/stake?view=wallets">Add a wallet and ownership dates</a> to see your historical direction.</p>'
    bonus = ""
    matched = any((r.get("scenarios") or {}).get("C", {}).get("lamports") != (r.get("scenarios") or {}).get("B", {}).get("lamports")
                  for r in epochs_)
    if (estimate_enabled or matched or any(r["dependent_target"] is not None for r in epochs_)
            or any(r["bonus_active_lamports"] is not None for r in epochs_)):
        bonus = panel("Pool matching and bonuses",
            '<p>Pools can add stake because of yours, such as the Vault top-100 bonus or Definity and JPool matching. '
            'This compares revenue without your direct stake to revenue without your stake and that matching, '
            'for the selected providers. Unknown matching is left out.</p>'
            + stake_revenue_summary(without, without_bonus, estimate_enabled=True,
                labels=("Without your direct stake, with matching", "Estimated without your stake and matching",
                        "Estimated earnings from pool matching")))
    return comparison, bonus


def _period(rows):
    """Name the months the rows cover, which can lag the profile's period while a fetch is pending."""
    from calendar import month_name
    first, last = rows[0]["month"], rows[-1]["month"]
    (y1, m1), (y2, m2) = ((int(part) for part in value.split("-")) for value in (first, last))
    if first == last:
        return f"{month_name[m1]} {y1}"
    if y1 == y2:
        return f"{month_name[m1]}–{month_name[m2]} {y1}"
    return f"{month_name[m1]} {y1}–{month_name[m2]} {y2}"


def period_sentence(profile, recorded, adjusted):
    """What the selected stake accounts for over the period, from the recorded and stake-adjusted monthly statements.

    Only months with both figures are summed. A blank or partial month makes the amount a minimum, so no
    percentage is given, the months' gaps are named and only months with both figures in full count as complete.
    A recorded total of zero or less has no meaningful share, so it gets no percentage either."""
    from decimal import Decimal
    from .dashboard_html import esc
    from .practical_dashboard import fmt, stake_gap
    from .practical_overview import _month_text

    known = [(a, b) for a, b in zip(recorded, adjusted) if a["net"] is not None and b["net"] is not None]
    if not known:
        return '<p class="period-answer">Not enough stake data yet for a period figure.</p>'
    total = sum(a["net"] for a, _ in known)
    effect = sum(a["net"] - b["net"] for a, b in known)
    lead = f'Over {esc(_period(recorded))}, the stake you selected accounts for '
    amounts = f'<strong>{fmt(effect, "net")} SOL</strong> of <strong>{fmt(total, "net")} SOL</strong> net protocol revenue'
    incomplete = [b for a, b in zip(recorded, adjusted)
                  if a["net"] is None or b["net"] is None or b.get("partial_stake_adjustment")]
    if not incomplete:
        share = (Decimal(effect) * 100 / Decimal(total)).quantize(Decimal("0.1")) if total > 0 else None
        return ('<p class="period-answer">' + lead + amounts + (f' (<strong>{share}%</strong>)' if share is not None else '')
                + '.</p>')
    gaps = ["Missing recorded net protocol revenue for " + _month_text(a["month"]) for a in recorded if a["net"] is None]
    gaps = list(dict.fromkeys(gaps + ["Missing " + gap for gap in map(stake_gap, incomplete) if gap]))
    notes = '<ul class="comparison-gaps">' + ''.join('<li>' + esc(gap) + '.</li>' for gap in gaps) + '</ul>' if gaps else ''
    complete = len(recorded) - len(incomplete)
    coverage = (f', complete in {complete} of {len(recorded)} months' if complete
                else ', with no month fully covered')
    return '<p class="period-answer">' + lead + 'at least ' + amounts + coverage + '.</p>' + notes


def summary(root, profile, history, recorded):
    """The answer for the period, the latest epoch's amounts, the monthly effect and the one place to choose providers."""
    from . import practical_statement as model
    from .dashboard_html import esc
    from .practical_dashboard import VAULT_SWITCH_HINT, panel, vault_estimate_switch
    from .practical_multi_stake import DEFAULT_SELECTION
    from .practical_pool_pages import summary_notes
    from .practical_provider_forms import epoch_cards, monthly_effect, selection_form, selection_line
    from .practical_stake import wallets as registered

    body = ""
    if not registered(root, profile["vote"]):
        body += ('<p class="notice"><a href="/stake?view=wallets">Add a wallet</a> and its ownership dates to count the stake '
                 'you direct to this validator.</p>')
    results = model.stake_history(root, profile, history, include_holdings=False)
    if results:
        adjusted = model.statement(root, profile, history, "E", results)
        latest = max(results)
        body += (f'<p class="report-meta">Epoch {latest} · <a href="/stake?view=epochs&amp;epoch={latest}">see every epoch</a></p>'
                 + epoch_cards(profile, results[latest]) + period_sentence(profile, recorded, adjusted)
                 + summary_notes(root, profile, results)
                 + panel("Monthly effect of selected stake", '<p class="report-meta">' + esc(selection_line(profile)) + '</p>'
                         + monthly_effect(recorded, adjusted), anchor="monthly-effect"))
    else:
        body += '<p><a href="/settings">Fetch historical revenue</a> to see what your stake earns.</p>'
    # The Vault target estimate only changes Vault stake; once on, it stays visible so it can be turned off.
    enabled = model.vault_estimate_enabled(profile)
    vault = "Vault" in profile.get("stake_selection", DEFAULT_SELECTION)["providers"]
    switch = ('<div class="panel-setting">' + vault_estimate_switch(enabled)
              + '<p class="hint">' + VAULT_SWITCH_HINT + '</p></div>') if vault or enabled else ""
    return body + panel("Providers and matching", selection_form(profile) + switch, anchor="providers")


def scenarios(root, profile, history, baseline):
    """Views A to D for the period, the direct-stake and pool-matching comparisons, and the pools excluded in D."""
    from . import practical_statement as model
    from .dashboard_html import esc, form, input_field as field, table_note
    from .practical_dashboard import (VAULT_ESTIMATE_NOTE, fmt, panel, revenue_view_setting, selected_provider_names,
                                      stake_gap, summary_table, table)
    from .practical_stake import wallets as registered

    attribution = model.stake_history(root, profile, history, include_holdings=False)
    rows = dict(A=baseline, **{m: model.statement(root, profile, history, m, attribution) for m in "BCD"})
    views = ("A · With personal stake", "B · Without your direct stake", "C · Without your stake and pool matching",
             "D · Without selected pools")
    totals = [dict(model.rollup(items, lambda r: "Period")[0], view=label) for items, label in zip(rows.values(), views)]
    monthly = []
    for a, b in zip(rows["A"], rows["B"]):
        gap = stake_gap(b)
        without_sol = fmt(b["net"], "net")
        notes = (["Missing " + gap] if gap else []) + b.get("stake_gap_estimates", [])
        if notes:
            without_sol += table_note(" · ".join(notes))
        monthly.append([esc(a["month"]), fmt(a["net"], "net"), without_sol, fmt(model.subtract(a["net"], b["net"]), "net"),
                        fmt(a["net_usd"], "net_usd"), fmt(b["net_usd"], "net_usd"),
                        fmt(model.subtract(a["net_usd"], b["net_usd"]), "net_usd")])
    providers = selected_provider_names(profile)
    period, bonus = direct_stake(profile, baseline, attribution, registered(root, profile["vote"]), rows["B"], rows["C"])
    direct = panel("Your direct stake", period
                   + '<h3>By month</h3><p>B removes the earnings attributed to your direct stake with the selected providers ('
                   + esc(providers) + '). Unknown providers are left out and named in the notes.</p>'
                   + table(["Month", "With · SOL", "Est. without · SOL", "Est. difference · SOL",
                            "With · USD", "Est. without · USD", "Est. difference · USD"], monthly), anchor="stake-earnings")
    fields = ("view", "gross", "network_cost", "net", "net_usd", "known_expenses_usd",
              "operating_surplus_usd", "labor_value_usd", "economic_profit_usd")
    pool_form = form("p-pools", field("Pools to exclude in D (comma-separated)", "pools",
                                      ", ".join(profile.get("selected_pools", []))) + button("Update pool scenario"))
    estimated = dict.fromkeys(note for mode in "BCD" for row in rows[mode] for note in row.get("stake_gap_estimates", ()))
    estimated_notes = ('<details><summary>Pool gap estimates</summary><ul>'
                       + ''.join('<li>' + esc(note) + '</li>' for note in estimated) + '</ul></details>') if estimated else ""
    estimate_note = (f'<p><strong>Vault target estimate on.</strong> {VAULT_ESTIMATE_NOTE}</p>'
                     if model.vault_estimate_enabled(profile) else '')
    # The setting comes first: it changes Overview and Monthly, and their "Change" links land here.
    return (revenue_view_setting(profile) + panel("Revenue scenarios", '<p>Views B–D model changes in stake-dependent earnings. Network charges, invoices, '
                  'subsidies and operator hours stay fixed. B and C cover your stake with the selected providers ('
                  + esc(providers) + '): B removes your direct stake, and C also removes the pool matching '
                  'it attracts. Unknown amounts are left out. D removes whole pools as an independent scenario.'
                  # Summary draws the monthly effect only when there is stake history to show.
                  + (' The effect of everything you selected, month by month, is on '
                     '<a href="/stake#monthly-effect">Summary</a>.' if attribution else '') + '</p>' + estimate_note
                  + summary_table(totals, fields) + estimated_notes + pool_form, anchor="revenue-scenarios")
            + direct + bonus)
