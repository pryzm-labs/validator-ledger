"""Reports & evidence pages: historical review, epoch evidence, prices and statements."""
from datetime import datetime, timezone

from .dashboard_html import (button, grid, TAB_BOOKMARKS_SCRIPT, esc, form, input_field as field, page_destination,
                             select_field as select, table_note, view_navigation)
from .amounts import sol
from .practical_dashboard import (HISTORICAL_REVIEW, RATES, REPORT_VIEWS, fmt, heading, panel, quality,
                                  summary_table, table)


def historical_review(root, p, history, query):
    from .account_roles import ROLES

    mappings = table(["Role", "Account", "From", "Until", "Reference", "Action"], (
        [esc(r["role"]), esc(r["account"]), esc(r["start_date"]), esc(r["end_date"]), esc(r["source"]),
         form("p-unmap", '<input type="hidden" name="id" value="' + esc(r["id"]) + '">' + button("Remove"))]
        for r in p.get("mappings", []))) if p.get("mappings") else ""
    mappings += form("p-map", grid(select("Account role", "role", [(v, v) for v in ROLES]),
                     field("Public account", "account", required=True), field("Effective from", "start_date", kind="date", required=True),
                     field("Until (exclusive)", "end_date", kind="date"), field("Historical evidence reference", "source", required=True))
                     + button("Save declaration"))
    choices = [(str(e["epoch"]), str(e["epoch"])) for e in history["epochs"]]
    verification = cost = ""
    if choices:
        epoch_field = select("Epoch", "epoch", choices)
        cost = panel("Network charge responsibility", '<p>Record a historical payer or beneficiary when evidence changes '
                     'who bore a charge. An unresolved amount remains visible as a coverage gap.</p>'
                     + form("p-payer", grid(epoch_field, select("Charge", "stream", [("vote_cost", "Voting fees"), ("vat", "Admission ticket")]),
                         select("Paid by", "payer", [(v, v.capitalize()) for v in ("unknown", "operator", "third party")]),
                         field("Payer evidence reference", "evidence", required=True)) + button("Apply to this epoch"))
                     + table(["Epoch", "Charge", "Party", "Local reference"], (
                         [esc(e), esc(k), esc(who), esc(p.get("cost_evidence", {}).get(e, {}).get(k))]
                         for e, entries in p.get("cost_responsibility", {}).items() for k, who in entries.items())))
        verification = panel("Verify epoch commissions", '<p>Check a selected epoch’s commissions against finalized RPC '
                             'and Jito evidence, then refresh the statement.</p>'
                             + form("p-verify", epoch_field + button("Verify commissions")))
    return (verification
            + panel("Source comparison thresholds", '<p>Set when differences between sources are flagged for review.</p>'
                + form("p-thresholds", grid(*(
                field(label, key, p.get(key, default), "number", True) for (key, label), default in zip(RATES.items(), ("5", "250"))))
                + button("Save thresholds")))
            + cost + '<details><summary>Historical account declarations</summary><p>Record dated roles for accounts '
            'observed in the historical evidence.</p>' + mappings + '</details>'
            + historical_stake_inputs(root, p, query))


def historical_stake_inputs(root, p, query):
    from . import practical_stake as stake
    stored = stake.stake_rows(root, p["vote"])
    period_key = lambda r: str(r.get("epoch", r.get("month", "")))
    entry = next((r for r in stored if period_key(r) == query.get("edit")), {})
    listed = ' · '.join(f'<a href="/{HISTORICAL_REVIEW}&amp;edit={esc(period_key(r))}#assumption">{esc(period_key(r))}</a>'
                        for r in stored)
    amounts = {key: sol(entry[key + "_lamports"]) if key + "_lamports" in entry else ""
               for key in ("validator_active", "direct_active", "personal_active", "bonus_active")}
    manual = (grid(field("Epoch or calendar month (YYYY-MM)", "period", period_key(entry), required=True),
                   field("Your active Vault stake (SOL)", "personal_active", amounts["personal_active"], "number"),
                   field("Your Vault share of validator stake (%)", "personal_active_pct", entry.get("personal_active_pct"), "number"))
              + '<label class="check"><input type="checkbox" name="assume_target_mix" value="yes"'
              + (' checked' if entry.get("assume_target_mix") else '') + '>Estimate from Vault targets that had time to activate</label>'
              + grid(field("Evidence reference", "evidence", entry.get("evidence")),
                     field("Assumptions and effective timing", "notes", entry.get("notes")))
              + '<details class="input-disclosure"><summary>Validator and pool totals, Vault tranches</summary>'
              + grid(field("Total validator active stake (SOL)", "validator_active", amounts["validator_active"], "number"),
                     field("Active stake from Vault directions (SOL)", "direct_active", amounts["direct_active"], "number"),
                     field("Separate active Vault bonus (SOL)", "bonus_active", amounts["bonus_active"], "number"),
                     field("Vault bonus % of validator stake", "bonus_active_pct", entry.get("bonus_active_pct"), "number"),
                     field("Pool totals (Pool=SOL, separated by commas)", "pools",
                           ", ".join(k + "=" + sol(v) for k, v in entry.get("pools", {}).items())))
              + '</details>' + button("Save historical assumption"))
    return ('<details' + (' open' if entry else '')
            + '><summary>Historical stake overrides</summary>'
            + '<div id="assumption"><p>Override the validator’s active stake, pool totals or your Vault stake for an epoch or month. '
              'Record other providers as wallet observations on <a href="/stake?view=epochs#observation">Your stake</a>. '
              'Your active stake here is your Vault stake, in SOL or as a share of the validator. To estimate it from Vault targets, '
              'mark the timing assumption and explain it below. Enter missing pool totals as <code>Pool=SOL</code>, for example '
              '<code>Vault=25000, Definity=12000</code>.</p>'
            + listed + form("p-stake", manual) + '</div></details>')


def epoch_evidence(history):
    cols = ("epoch", "stream", "primary", "comparison", "absolute_sol", "pct_of_comparison",
            "pct_of_gross", "pct_of_net", "difference_usd", "complete_comparison", "warning")
    comparisons = [dict(c, absolute_sol=sol(c["absolute_lamports"]))
                   for c in history.get("comparisons", []) if c.get("epoch") is not None]
    epoch_rows = []
    for e in history["epochs"]:
        evidence = e.get("stream_evidence", {})
        for k, amount in e["streams"].items():
            obs = evidence.get(k, {})
            epoch_rows.append([esc(e["epoch"]), esc(heading(k)), fmt(amount, "net"), esc(obs.get("source")),
                               esc(obs.get("status", "Unavailable")), esc(obs.get("responsibility")),
                               esc("Prorated" if len(e["allocations"]) > 1 else "Within one month")])
    return (panel("Epoch comparisons", summary_table(comparisons[:120], cols)
                    + '<p><a href="/download?kind=comparisons">Download all source comparisons (CSV)</a></p>')
            + panel("Epoch amounts and evidence selection", table(
                ["Epoch", "Component", "Selected SOL", "Source", "Evidence status", "Payer", "UTC allocation"], epoch_rows)))


def market_price_panel(history):
    market = history.get("market_prices")
    if market is None:
        body = '<p>Birdeye prices appear after the reporting period is fetched with a Birdeye API key in the app’s settings file. The README explains how to add one.</p>'
    else:
        coverage = table(["Asset", "Hours", "Carried", "Stale", "Unverified"],
                         ([esc(r["asset"]), f'{r["available"]:,} / {r["expected"]:,}', f'{r["carried"]:,}',
                           f'{r["stale"]:,}', f'{r["unverified"]:,}'] for r in market["coverage"]), row_headers=True)
        marks = []
        from .practical_market_prices import ASSETS
        states = {"observed": "Available", "carried": "Carried", "stale": "Stale", "unknown": "Age unknown"}
        for month in sorted(market["checkpoints"]):
            for asset in ASSETS:
                mark = market["checkpoints"][month].get(asset)
                observed = mark.get("observed_at") if mark else None
                when = datetime.fromtimestamp(observed, timezone.utc) if observed is not None else None
                status = states[mark["status"]] if mark else "Missing"
                note = ""
                if mark:
                    observation = when.strftime("%Y-%m-%d %H:%M:%S UTC") if when else "unknown"
                    note = table_note(f'{mark["method"]}. Last observation {observation}.')
                marks.append([esc(month), esc(asset), fmt(mark["price"] if mark else None, "net_usd"), esc(status) + note])
        body = ('<p>Birdeye prices are marked stale after six hours without an observed trade. Unverified prices have '
                'no known trade time. Missing, stale, or unverified SOL/USD hours leave the USD earnings estimate open.</p>' + coverage
                + '<details><summary>Month-end market prices</summary>'
                + table(["Month", "Asset", "USD per token", "Status"], marks, row_headers=True)
                + '</details>')
    return panel("Historical market prices", body, anchor="market-prices")


def statements_view(history, rows, capital_enabled=False):
    statements = [("monthly", "Monthly statement", "CSV"), ("annual", "Annual statement", "CSV"),
                  ("print", "Printable financial statement", "HTML")]
    links = '<ul class="statement-downloads">' + ''.join(
        f'<li><a href="/download?kind={kind}">{label} <small>{file_format}</small></a></li>'
        for kind, label, file_format in statements) + '</ul>'
    if capital_enabled:
        from .practical_capital_dashboard import REPORT_LINKS
        links += '<details><summary>Statements with capital analysis</summary><p>' + REPORT_LINKS + '</p></details>'
    kinds = [("scenarios", "Monthly scenario comparison CSV"), ("evidence", "Local revenue evidence index"),
             ("capital", "Private personal contribution report")]
    evidence_links = '<ul class="evidence-links">' + ''.join(
        f'<li><a href="/download?kind={kind}">{label}</a></li>' for kind, label in kinds) + '</ul>'
    limitations = [*history.get("limitations", []), *history.get("source_gaps", [])]
    return (panel("Statements", links, anchor="statements")
            + panel("Evidence and analysis downloads", evidence_links)
            + '<details><summary>Reporting basis and limitations</summary><div id="basis">'
            + '<p>Epoch earnings are prorated at UTC calendar boundaries. SOL amounts use integer lamports. '
              'USD uses historical prices. Open amounts can change the result.</p><ul>'
            + ''.join('<li>' + esc(item) + '</li>' for item in limitations) + '</ul>'
            + quality(rows) + '</div></details>' + TAB_BOOKMARKS_SCRIPT)


def source_comparisons_view(history):
    cols = ("month", "epoch", "stream", "primary", "comparison", "absolute_sol", "pct_of_comparison",
            "pct_of_gross", "pct_of_net", "difference_usd", "complete_comparison", "warning")
    comparisons = [dict(c, absolute_sol=sol(c["absolute_lamports"]))
                   for c in history.get("comparisons", []) if c.get("month")]
    return panel("Source comparisons", '<p>Each comparison covers matching observations. JPool and SVT share a publisher. '
                 'Provider agreement alone cannot verify a reward.</p>'
                 + '<div class="page-destinations">' + page_destination("/reports?detail=epochs", "Open epoch evidence") + '</div>'
                 + summary_table(comparisons[:40], cols)
                 + '<p class="hint"><a href="/download?kind=comparisons">Download all source comparisons (CSV)</a></p>',
                 anchor="source-differences")


def report_view(query):
    if query.get("detail") == "historical":
        return "historical"
    view = query.get("view")
    return view if view in {"sources", "prices"} else "statements"


def report_navigation(query):
    return view_navigation("Report views", REPORT_VIEWS, report_view(query), swap=".page")
