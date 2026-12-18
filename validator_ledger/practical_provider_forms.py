"""Multi-provider panels and forms for the Your stake tabs."""
from collections import Counter
from decimal import Decimal

from . import practical_marinade, practical_multi_stake as multi
from . import practical_statement as model
from .practical_stake_extra import MATCHING_NOT_CHECKED_NOTE
from .allocation import utc
from .dashboard_html import (button, grid, STATUS_LABELS, esc, form, input_field as field, page_destination, select_field as select, sol_amount, sol_text,
                             status_label, table_note)
from .dashboard_profile import InputError
from .amounts import sol

COMPONENTS = {"direct": "Your direct stake", "pool_matching": "Dependent pool matching",
              "sfdp": "Dependent SFDP matching"}
SFDP_AMOUNTS = dict(eligible_external_lamports="Eligible non-SFDP stake",
                    residual_target_lamports="Residual Foundation target",
                    foundation_active_lamports="Observed Foundation active",
                    residual_active_lamports="Observed residual active")
AMOUNT_LABELS = ("Eligible directed exposure", "Your direct active stake", "Total pool delegation to vote",
                 "Dependent matching target", "Your share of active matching")
MARINADE = "Marinade matching"
HISTORY_NOTES = {
    "Native": ("Only today’s stake accounts are known", "Past stake needs dated account evidence"),
    "SolBlaze": ("Current CLS targets and past tagged deposits are known", "Past active stake needs dated CLS allocations"),
    "JPool": ("JPool’s allocation covers the whole validator", "Your share needs your JPool assignments"),
    "Definity": ("Current positions and past tagged deposits are known", "Past active stake needs dated allocations"),
    "Marinade bond": ("The bond comes from Marinade’s published auction results",),
    "Validator LST": ("LST amounts are estimates from the pool’s stake and your wallets’ token balances",
                      "They appear only when Estimate historical stake gaps is on"),
}


def sfdp_card_note(f):
    """What the SFDP card measures and the figures behind it, as short lines."""
    def sol(value):
        return sol_text(Decimal(value) / 10**9) + " SOL"
    lines = ["The Foundation matching you would lose without your selected stake"
]
    if f.get("foundation_active_lamports") is not None:
        lines.append(f"Foundation stake on this validator: {sol(f['foundation_active_lamports'])}")
    target = f.get("activation_target_lamports")
    if target is not None:
        without = target - f["activation_marginal_lamports"]
        lines += [f"Matching target (epoch {f['active_target_epoch']}): {sol(target)}",
                  f"Target without your stake: {sol(without)}"]
        if f.get("foundation_active_lamports", 0) > target:
            lines.append(f"Residual, kept either way: {sol(f['foundation_active_lamports'] - target)}")
    elif f.get("matching_active_lamports") == 0:
        lines.append("No Foundation matching is active in this epoch")
    if f.get("estimated"):
        lines.append("Uses the published matching rate and cap; saved SFDP inputs override it")
    return lines


def bullets(lines):
    lines = [line for line in lines if line]
    return lines[0] if len(lines) == 1 else "\n".join("• " + line for line in lines)


def choices(items):
    return [(v, v) for v in items]


def checkbox(name, label, on):
    checked = " checked" if on else ""
    return f'<label class="check"><input type="checkbox" name="{esc(name)}" value="yes"{checked}>{esc(label)}</label>'


def comparison(baseline, adjusted):
    from .practical_dashboard import fmt, pnl_amount, table
    def net_cell(amount, dollars, note=""):
        if amount is None and dollars is None:
            return fmt(None, "net") + note
        # The note sits inside the USD line, so it never starts a third line of its own.
        return ('<span class="figure">' + fmt(amount, "net") + ' SOL</span><small class="cell-note">'
                + fmt(dollars, "net_usd") + ' USD' + note + '</small>')
    def adjusted_cell(row):
        estimates = row.get("stake_gap_estimates")
        return net_cell(row["net"], row["net_usd"], table_note(" · ".join(estimates)) if estimates else "")
    return '<div class="period-table">' + table(
                 ["Month", "Recorded net", "Adjusted net", "Attributable revenue", "Recorded operating PnL · USD",
                  "Adjusted operating PnL · USD", "Recorded PnL after operator time · USD", "Adjusted PnL after operator time · USD"],
                 ([esc(a["month"]), net_cell(a["net"], a["net_usd"]), adjusted_cell(b),
                   net_cell(model.subtract(a["net"], b["net"]), model.subtract(a["net_usd"], b["net_usd"])),
                   *(pnl_amount(r[k]) for k in ("operating_surplus_usd", "economic_profit_usd") for r in (a, b))]
                  for a, b in zip(baseline, adjusted)), row_headers=True) + '</div>'


def _estimate_status(vote, labels, scans, estimated, latest):
    from .practical_dashboard import fmt, table
    from .practical_directed_estimates import DEPOSITS

    tags = Counter(event["provider"] for scan in scans for event in scan["events"]
                   if event["target_vote"] == vote and DEPOSITS.get(event["provider"]) == event["action"])
    counts = Counter(provider for providers in estimated.values() for provider, rows in providers.items() if rows)
    rows = []
    for provider in DEPOSITS:
        if counts[provider]:
            amount = counts[provider]
            status, reason = "Available", f'{amount} earning ' + ("epoch" if amount == 1 else "epochs") + " estimated"
        elif tags[provider]:
            status, reason = "No estimate for this period yet", "A tag was found. The estimate needs a verified deposit and a complete later earning epoch."
        elif scans:
            status, reason = "No tagged deposit found", "The saved wallet history has no recognized deposit directed to this validator."
        else:
            status, reason = "Awaiting wallet history", "The first history check runs with Fetch new data."
        rows.append([esc(provider), esc(status) + table_note(reason)])
    snapshots = ""
    if latest:
        kinds = {"SolBlaze": "CLS target", "Definity": "Directed SOL value"}
        snapshots = ('<p>Latest saved wallet snapshots</p>'
                     + table(["Wallet", "Pool", "Provider measure", "SOL", "Captured (UTC)"],
                             ([esc(labels[r["wallet"]]), esc(r["provider"]), kinds[r["provider"]],
                               fmt(r["lamports"], "net"), esc(r["observed_at"][:10])] for r in latest)))
    return ('<details' + ('' if estimated else ' open') + '><summary>SolBlaze and Definity estimate status</summary>'
            '<p>The historical estimate follows tagged deposits held in wallet token accounts. '
            'bSOL collateral in included Kamino Multiply positions is added from Kamino’s dated metrics, '
            'capped at the latest CLS target.</p>'
            + table(["Pool", "Historical principal"], rows) + snapshots + '</details>')


def pending_history_checks(profile, registry, scans):
    """Wallets in scope with no saved history check, plus saved checks that have not finished."""
    from .practical_directed_history import wallet_scope
    pending = sum(bool(wallet_scope(profile, wallet)) for wallet in registry) - len(scans)
    return pending + sum(s["scan_state"] == "in progress" or bool(s["pending"])
                         or s.get("definsol_scan", {}).get("scan_state") == "in progress"
                         or bool(s.get("definsol_scan", {}).get("pending")) for s in scans)


COVERAGE_LABELS = {"Estimated": ("estimated", ""), "Principal estimate": ("estimated", "principal"),
                   "Partial coverage": ("partial", "coverage"), "Gap": ("absent", "no coverage"),
                   "Pool total only": ("uncounted", "pool total only")}


def shown_status(word):
    """A saved coverage word as the page says it. Saved records and exports keep "retrieval"; the app says "fetch"."""
    return word.replace("_", " ").replace("retrieval", "fetch")


def coverage_label(word):
    """A monthly coverage word as shown on the page. The words themselves are data and are exported unchanged."""
    return status_label(*COVERAGE_LABELS[word]) if word in COVERAGE_LABELS else esc(word)



def directed_panel(profile, history, reports, registry, scans, estimated, latest):
    from .allocation import months
    from .practical_dashboard import panel, table
    from .practical_directed_history import PROVIDERS, monthly_coverage

    if not registry:
        return ""
    selected_months = months(profile["start_month"], profile["end_month"])
    coverage = monthly_coverage(profile["vote"], selected_months, history, reports, scans, registry=registry, estimated=estimated)
    body = ('<p>Covered means active directed stake is available for the month. Direction events and pool totals still leave gaps.</p>'
            + table(["Month", *PROVIDERS],
                    ([esc(row["month"]), *(coverage_label(row[p]["label"]) for p in PROVIDERS)] for row in coverage), row_headers=True))
    if pending_history_checks(profile, registry, scans):
        body += '<p><a href="/settings#retrieval">Fetch new data</a> starts or resumes wallet history checks.</p>'
    labels = {w["address"]: w["label"] for w in registry}
    body += _estimate_status(profile["vote"], labels, scans, estimated, latest)
    activity = sorted((dict(event, wallet=labels[s["wallet"]]) for s in scans for event in s["events"]),
                      key=lambda event: event["slot"], reverse=True)
    if scans:
        status = {"in progress": "More pages to check", "archive ended": "Archive ended within the wallet period",
                  "reached start": "Checked back to the wallet period"}
        checks = table(["Wallet", "Transaction history", "Oldest date seen"], (
            [esc(labels[s["wallet"]]), esc(status[s["scan_state"]])
             + (table_note(" · ".join(s["issues"])) if s["issues"] else ""), esc(s["oldest_day"] or "—")] for s in scans),
             row_headers=True)
        event_table = table(["Date (UTC)", "Wallet", "Pool", "On-chain event"], (
            [esc(event["timestamp"][:10]), esc(event["wallet"]), esc(event["provider"]), esc(event["action"])
             + (table_note("This event targets a different validator.") if event["target_vote"] not in (profile["vote"], None)
                else "")] for event in activity[:25]), empty="No matching on-chain direction events found in the saved checks.")
        export = '<p><a href="/download?kind=capital">Download private evidence</a></p>'
        body += '<details><summary>Wallet history checks and recent events</summary>' + checks + event_table + export + '</details>'
    return panel("Monthly directed stake coverage", body, anchor="directed-history")


def _epoch_events(epoch, vote, registry, scans):
    start, end = utc(epoch["start"]), utc(epoch["end"])
    labels = {w["address"]: w["label"] for w in registry}
    return sorted((dict(event, wallet=labels[scan["wallet"]]) for scan in scans for event in scan["events"]
                   if event["target_vote"] in (vote, None) and start <= utc(event["timestamp"]) < end),
                  key=lambda event: event["slot"], reverse=True)


def _epoch_event_table(events):
    from .practical_dashboard import table

    assets = {"JPool": "JSOL", "SolBlaze": "bSOL", "Definity": "definSOL"}

    def amount(event):
        if "token_base_units" in event:
            return f'{sol_amount(Decimal(event["token_base_units"]) / 10**9)} {assets[event["provider"]]}'
        if "requested_lamports" in event:
            return f'{sol_amount(Decimal(event["requested_lamports"]) / 10**9)} SOL requested'
        return "—"

    return ('<h3>Wallet direction events in this epoch</h3>'
            '<p>These transactions show deposits, withdrawals or direction requests. Wallet stake still needs dated allocation evidence.</p>'
            + table(["Time (UTC)", "Wallet", "Pool", "Event", "Amount"],
                    ([esc(event["timestamp"][:19].replace("T", " ")), esc(event["wallet"]), esc(event["provider"]),
                      esc(event["action"]), amount(event)] for event in events)))


def selection_form(profile):
    """Which providers count as the operator's stake and what the estimate removes."""
    selection = profile.get("stake_selection", multi.DEFAULT_SELECTION)
    controls = form("p-provider-selection",
        '<fieldset><legend>Providers</legend><div class="stake-choices">'
        + ''.join(checkbox(p, p, p in selection["providers"]) for p in multi.PROVIDERS)
        + '</div></fieldset><fieldset><legend>Remove from the estimate</legend><div class="stake-choices">'
        + ''.join(checkbox(k, v, selection[k]) for k, v in COMPONENTS.items())
        + checkbox("marinade", MARINADE, selection.get("marinade")) + '</div></fieldset>'
        + checkbox("estimate_stake_gaps", "Estimate historical stake gaps", profile.get("estimate_stake_gaps"))
        + '<p class="hint">Use neighboring evidence for isolated gaps and for the Vault ranking and bonus in epochs 1001–1051. '
          'Estimate wallet stake from saved transaction history and current snapshots where no record exists. '
          'Pool estimates are capped at the pool’s observed stake on the validator.</p>'
        + button("Apply selection"))
    return controls


def selection_line(profile):
    selection = profile.get("stake_selection", multi.DEFAULT_SELECTION)
    scope = ", ".join(selection["providers"]) or "No providers selected"
    components = ", ".join([label for key, label in COMPONENTS.items() if selection[key]]
                           + [MARINADE] * bool(selection.get("marinade"))) or "No stake components selected"
    return scope + " · " + components


def _amount(value, included=True):
    from .practical_dashboard import fmt
    if not included:
        return status_label("uncounted")
    return '<span class="muted">Unknown</span>' if value is None else fmt(value, "net") + " SOL"


def epoch_cards(profile, r):
    """The four amounts for one epoch: validator stake and the operator's direct stake, pool matching and SFDP matching."""
    selection = profile.get("stake_selection", multi.DEFAULT_SELECTION)
    amount = _amount
    chosen = bool(selection["providers"])
    sfdp_label = "Your SFDP matching"
    if selection["sfdp"] and chosen:
        if r["selected_sfdp_lamports"] is not None:
            sfdp_label += table_note(bullets(sfdp_card_note(r["sfdp"])))
            if r["sfdp"].get("estimated"):
                sfdp_label += " " + status_label("estimated")
        elif r["selected_sfdp_lamports"] is None:
            reasons = list(dict.fromkeys(r["sfdp"]["issues"])) or ["No SFDP inputs for this epoch"]
            if r["sfdp_input"].get("composition_issue"):
                reasons = reasons[:1]
            elif r["sfdp"].get("estimated") and r["sfdp"].get("dependent_target_lamports") is not None:
                reasons = ["No earlier epoch in the period to take the allocation from"]
            if not r["sfdp"].get("estimated") and not r["sfdp"].get("revision") and not profile.get("estimate_stake_gaps"):
                reasons.append("Turn on Estimate historical stake gaps to estimate it")
            sfdp_label += table_note(bullets(reasons))
    metrics = [("Validator active stake", amount(r["validator_active_lamports"])),
               ("Your direct stake", amount(r["selected_direct_lamports"], chosen and selection["direct"])),
               ("Your pool matching", amount(r["selected_pool_match_lamports"], chosen and selection["pool_matching"])),
               (sfdp_label, amount(r["selected_sfdp_lamports"], chosen and selection["sfdp"]
                                   and (selection["direct"] or selection["pool_matching"])))]
    if selection.get("marinade"):
        found = r.get("marinade") or {}
        counted = chosen and (selection["direct"] or selection["pool_matching"])
        shown = counted and r.get("selected_marinade_lamports") is not None and not found.get("note")
        notes = [found.get("note"), *dict.fromkeys(found.get("issues", ())), shown and practical_marinade.MATCHING_NOTE]
        label = "Your Marinade matching" + (table_note(bullets(notes)) if any(notes) else "")
        if r.get("selected_marinade_lamports"):
            label += " " + status_label("estimated")
        # Not checked counts as zero in the totals, but no figure came from Marinade yet.
        unchecked = counted and found.get("note") == MATCHING_NOT_CHECKED_NOTE
        metrics.append((label, '<span class="muted">Not checked</span>' if unchecked
                        else amount(r.get("selected_marinade_lamports"), counted)))
    return ('<div class="metric-grid">' + ''.join('<div class="metric-card"><span class="metric-label">' + label
            + '</span><strong>' + value + '</strong></div>' for label, value in metrics) + '</div>')


def provider_panel(root, profile, history, reports, registry, query, scans, estimated):
    from .practical_dashboard import fmt, table
    selection = profile.get("stake_selection", multi.DEFAULT_SELECTION)
    if not reports:
        return ""
    epoch = next((e for e in reports if str(e) == query.get("epoch")), max(reports))
    r = reports[epoch]
    earning_epoch = next(e for e in history["epochs"] if e["epoch"] == epoch)
    principal = estimated.get(epoch, {})
    events = _epoch_events(earning_epoch, profile["vote"], registry, scans)
    counts = Counter(event["provider"] for event in events)
    options = choices(sorted(reports, reverse=True))
    picker = ('<form method="get" action="/stake#provider-coverage" class="report-toolbar" data-auto-submit>'
              '<input type="hidden" name="view" value="epochs">'
              + select("Earning epoch", "epoch", options, epoch)
              + '<noscript>' + button("Open epoch") + '</noscript></form>')
    amount = _amount
    chosen = bool(selection["providers"])
    amounts = epoch_cards(profile, r)
    from .practical_stake import scenario_amounts
    epoch_streams = earning_epoch["streams"]
    after = scenario_amounts(epoch_streams, r, "E")
    covered_streams = [k for k in model.DEPENDENT if epoch_streams.get(k) is not None]
    loss = model.complete_sum(model.subtract(epoch_streams[k], after.get(k)) for k in covered_streams)
    unknown_parts = {}
    for name in (selection["providers"] if chosen else ()):
        parts = [label for key, field, label in (("direct", "direct_active", "direct stake"),
                                                 ("pool_matching", "matching_active", "matching"))
                 if selection[key] and r["providers"][name][field] is None and not (name == "Native" and key == "pool_matching")]
        if parts:
            unknown_parts[name] = " and ".join(parts)
    uncovered = [f"{name} {parts}" for name, parts in unknown_parts.items()]
    if not chosen or not any(selection[k] for k in COMPONENTS):
        headline = ("No stake is included yet. Choose providers and stake types under "
                    '<a href="/stake#providers">Providers and matching</a> on Summary.')
    elif r["combined_active_lamports"] is None:
        headline = ("The included stake can’t be totalled for this epoch because the validator’s active stake is unknown "
                    "or the selected amounts exceed it. See <em>How it was determined</em> below.")
    else:
        headline = ("Included stake: <strong>" + fmt(r["combined_active_lamports"], "net") + " SOL</strong>, "
                    + fmt(r["combined_active_pct"], "pct_active") + "% of the validator’s stake, earning <strong>"
                    + fmt(loss, "net") + " SOL</strong> of this epoch’s revenue.")
        if uncovered:
            headline += (" " + status_label("uncounted", "because unknown: " + ", ".join(uncovered))
                         + ", so this is a minimum. See <em>How it was determined</em> below.")
    rows, detail_rows = [], []

    def kamino_notes():
        positions = multi.kamino_bsol_positions(root, profile)
        if not positions:
            return []
        if not profile.get("estimate_stake_gaps"):
            return ["turn on Estimate historical stake gaps to count it"]
        targets = multi.latest_cls_targets(root, profile["vote"])
        entry = next(e for e in history["epochs"] if e["epoch"] == r["epoch"])
        start, end = utc(entry["start"]), utc(entry["end"])
        labels = {w["address"]: w["label"] for w in registry}
        notes = []
        for wallet, items in positions.items():
            target, observed = targets.get(wallet, (None, None))
            notes.append(labels.get(wallet, wallet) + ": " + multi.kamino_bsol_note(items, target, observed, start, end))
        return notes
    for name in sorted(multi.PROVIDERS, key=lambda name: name not in selection["providers"]):
        item = r["providers"][name]
        kind = None
        status = item["coverage"]
        traced = principal.get(name) if item["exposure"] is None else None
        traced_sol = sum(w["estimated_principal_lamports"] for w in traced) if traced else None
        if isinstance(status, dict):
            direction = status.get("direction")
            how = ("Vault direction records" if direction == "observed" else
                   "No Vault direction data for this epoch" if direction == "missing_history" else
                   "Vault direction data unavailable")
            lines = [f"{k.replace('_', ' ').capitalize()}: {shown_status(v)}" for k, v in status.items()]
            lines.append("Confidence: " + item["confidence"])
            if item.get("gap_estimate"):
                kind = "estimated"
                how = ("across the 1001–1051 bonus gap" if "following_epoch" in item["gap_estimate"]
                       else f'copied from epoch {item["gap_estimate"]["epoch"]}')
        elif name == "Marinade bond" and status == "not checked":
            # Nothing came from Marinade yet, so the zero is not attributed to its results.
            kind, how, lines = "uncounted", "not checked", [item["note"]]
        elif name == "Marinade bond":
            how = "Your saved records" if item.get("source") == "saved record" else item.get("source", "")
            lines = [shown_status(status).capitalize(), *filter(None, [item.get("note")])]
            if item["direct_active"] is None:
                kind, how = "uncounted", "amount unknown"
                lines += HISTORY_NOTES[name]
        elif item.get("gap_estimate"):
            kind, how, lines = "estimated", f'copied from epoch {item["gap_estimate"]["epoch"]}', [item["confidence"]]
        elif item.get("traced_estimate"):
            kind = "estimated"
            how = "from your current stake accounts" if name == "Native" else "from your wallet history"
            how += " · capped at the pool’s stake" if item["traced_estimate"]["capped"] else ""
            how += " · rate: " + item["rate_basis"] if item.get("rate_basis") else ""
            lines = list(item["traced_estimate"]["basis"])
        elif "missing history" in status:
            lines = list(HISTORY_NOTES[name])
            blocking = [w["label"] for w in item["wallets"] if w["coverage"] == "missing history"
                        and w["ownership_status"] == "operator-declared for the whole epoch"]
            if profile.get("estimate_stake_gaps") and blocking:
                lines = ["No record or estimate for " + ", ".join(blocking),
                         "Fetch new data, add a wallet observation, or deselect this provider"]
            if traced_sol is not None:
                kind, how = "uncounted", "your tagged deposits: " + sol_text(Decimal(traced_sol) / 10**9) + " SOL"
                if not profile.get("estimate_stake_gaps"):
                    lines = ["Turn on Estimate historical stake gaps to count them"]
                elif not blocking:
                    lines = ["The pool’s stake on this validator is unknown for this epoch"]
            elif counts[name]:
                kind, how = "uncounted", f"{counts[name]} wallet " + ("event" if counts[name] == 1 else "events") + ", amount unknown"
            elif item["pool_total"] is not None:
                kind, how = "uncounted", "only the pool’s total is known"
            else:
                kind, how = "uncounted", "no history for your wallets"
            if status != "missing history":
                lines.insert(0, shown_status(status).capitalize())
        elif not item["wallets"]:
            # With wallets registered, an LST without wallet rows has no pool added.
            how, lines = "No pool added" if name == "Validator LST" and registry else "No registered wallets", []
        else:
            how, lines = "Your saved records", [shown_status(status).capitalize()]
        lines += item.get("issues", [])
        if name == "SolBlaze" and name in selection["providers"] and selection["direct"]:
            lines += ["Kamino bSOL, " + note for note in kamino_notes()]
        if name not in selection["providers"]:
            # One label per cell: not counted outranks estimated, and the estimate is said in the note.
            lines.insert(0, how[:1].upper() + how[1:] + (", not counted" if "tagged deposits" in how else "") if kind == "uncounted"
                         else STATUS_LABELS[kind] + " " + how if kind else how)
            kind, how = "uncounted", "not selected"
        note = bullets(lines)
        rows.append([esc(name),
                     "—" if status == "not checked" else amount(item["direct_active"]), "—" if name in multi.UNMATCHED else amount(item["matching_active"]),
                     "—" if name == "Marinade bond" else amount(item["pool_total"]),
                     (status_label(kind, how) if kind else esc(how)) + (table_note(note) if note else "")])
        directed = traced_sol if traced_sol is not None else item["exposure"]
        target = fmt(item["matching_target"], "net")
        if name == "Vault" and r.get("ranking_gap_estimate"):
            target += table_note(r["ranking"]["rule"] + ".")
        detail_rows.append([esc(name), fmt(directed, "net"), target, esc(shown_status(status) if isinstance(status, str) else "Vault records")])
    coverage = table(["Provider", "Your direct stake", "Your pool matching", "Pool’s stake on this validator",
                      "How it was determined"], rows)
    details = ('<p>Targets are what was requested. Active stake above is what earned rewards.</p>'
               + table(["Provider", "Directed target SOL", "Matching target SOL", "Wallet coverage"], detail_rows))
    if principal:
        labels = {w["address"]: w["label"] for w in registry}
        wallet_totals = Counter()
        for pool, values in principal.items():
            for item in values:
                wallet_totals[pool, item["wallet"], item["basis"]] += item["estimated_principal_lamports"]
        details += ('<h3>Estimated directed principal</h3>'
                    '<p>Minimum tracked balance for the epoch, valued at the dated pool rate or the original SOL deposit. '
                    'This covers tagged deposits held in the traced wallet accounts.</p>'
                    + table(["Wallet", "Pool", "Estimated SOL", "Valuation"],
                            ([esc(labels[wallet]), esc(pool), fmt(amount_, "net"), esc(basis)]
                             for (pool, wallet, basis), amount_ in sorted(wallet_totals.items()))))
    elif registry:
        details += '<p>No principal estimate for this epoch. <a href="/stake?view=wallets#directed-history">Review estimate status</a>.</p>'
    if events:
        details += _epoch_event_table(events)
    allocation = r["providers"]["JPool"].get("allocation") or {}
    if allocation:
        details += '<h3>JPool allocation buckets</h3><p>' + esc(allocation.get("detail", allocation.get("coverage"))) + '</p>'
        buckets = allocation.get("allocations", {})
        if buckets:
            details += table(["Validator-wide JPool bucket", "Target SOL", "Reported actual SOL"],
                ([esc(k), fmt(v.get("target_lamports"), "net"), fmt(v.get("actual_lamports"), "net")] for k, v in buckets.items()))
    f = r["sfdp"]
    sf_values = [f.get(k) for k in ("original_target_lamports", "adjusted_target_lamports",
                                   "dependent_target_lamports", "dependent_active_lamports")]
    details += '<h3>SFDP matching</h3>' + (
        table(["Original SFDP target", "Adjusted target", "Marginal target", "Dependent active", "Activation basis"],
              [[*(fmt(value, "net") for value in sf_values), esc(f.get("active_basis"))]])
        if any(v is not None for v in sf_values) else '<p>Historical SFDP matching is unavailable for this epoch.</p>')
    if f.get("issues"):
        details += '<p class="hint">' + esc(" · ".join(dict.fromkeys(f["issues"]))) + '</p>'
    details += '<p><a href="/download?kind=capital">Private wallet attribution and evidence</a></p>'
    output = ('<section class="panel" id="provider-coverage"><h2>Attribution by epoch</h2>' + picker
              + '<p class="hint">Choose what counts as your stake under <a href="/stake#providers">Providers and matching</a> '
                'on Summary.</p>' + amounts
              + '<p>' + headline + '</p>' + coverage
              + '<details><summary>Details and source data</summary>' + details + '</details></section>')
    return output + input_forms(options, epoch, registry, r, query)


def input_forms(epochs, epoch, registry, report, query):
    from .practical_dashboard import HISTORICAL_REVIEW, table
    from .amounts import sol
    wallet_options = [(w["address"], w["label"]) for w in registry]
    if registry:
        existing = [(name, w) for name, summary in report["providers"].items() if name in multi.MANUAL_PROVIDERS
                    for w in summary["wallets"] if w.get("receipt")]
        editing = next((w for name, w in existing if name == query.get("provider")
                        and w["wallet"] == query.get("observation_wallet")), {})
        def quantity(key):
            return sol(editing[key]) if editing.get(key) is not None else ""
        labels = dict(wallet_options)
        listings = table(["Wallet", "Provider", "Coverage", "Source", "Observation"],
            ([esc(labels[w["wallet"]]), esc(name), esc(w["coverage"]), esc(w["evidence"]),
              f'<a href="/stake?view=epochs&amp;epoch={epoch}&amp;provider={name}&amp;observation_wallet={esc(w["wallet"])}#observation">Edit</a>']
             for name, w in existing)) if existing else ""
        record = ('<p>Enter one reconciled total for this wallet, vote and epoch. Count a position once across '
                  'bindings, manual assignments and DeFi balances. Allocate any shared matching award once across wallets. '
                  'Use confirmed absence only when the evidence covers both targets and active tranches for the full epoch.</p>'
                  + listings + form("p-provider-observation", grid(select("Provider", "provider", choices(multi.MANUAL_PROVIDERS), editing.get("provider")),
                    # The bond belongs to the vote account, so its record names the validator, not a wallet.
                    select("Wallet", "wallet", wallet_options + [("validator", "This validator (Marinade bond only)")],
                           editing.get("wallet")), select("Epoch", "epoch", epochs, epoch),
                    select("Coverage", "coverage", [(word, shown_status(word)) for word in multi.COVERAGE], editing.get("coverage")),
                    field("Underlying position IDs (comma-separated)", "position_ids", ", ".join(editing.get("position_ids", []))),
                    field("Historical observation time (ISO 8601 with offset)", "observed_at", editing.get("observed_at")),
                    *(field(label + " (SOL)", k, quantity(k), kind="number") for k, label in zip(multi.AMOUNTS, AMOUNT_LABELS)),
                    field("Direction, timing and source reference", "evidence", editing.get("evidence"), required=True))
                    + button("Save wallet observation")))
    else:
        record = '<p><a href="/stake?view=wallets">Register a wallet</a> to add an observation.</p>'
    sfdp = {} if report["sfdp_input"].get("estimated") else report["sfdp_input"]
    manual_amounts = sfdp.get("manual_amounts", sfdp)
    sf = form("p-sfdp", f'<input type="hidden" name="epoch" value="{epoch}"><p>Earning epoch {epoch}</p>' + grid(
        select("Historical eligibility", "eligibility", choices(("unknown", "eligible", "ineligible")), sfdp.get("eligibility")),
        select("Applicable cap", "policy", [("unknown", "Unknown"), ("matching", "Matching-only cap"), ("total", "Total Foundation cap")], sfdp.get("policy")),
        *(field(label + " (SOL)", k, sol(manual_amounts[k]) if manual_amounts.get(k) is not None else "", "number")
          for k, label in SFDP_AMOUNTS.items()),
        field("Effective target epoch for modeled activation (optional)", "active_target_epoch", sfdp.get("active_target_epoch"), "number"),
        field("Dated vote-specific policy reference", "policy_evidence", sfdp.get("policy_evidence")),
        field("Eligibility, matching basis and timing evidence", "evidence", sfdp.get("evidence"), required=True))
        + checkbox("use_jpool_composition", "Use reconciled historical JPool composition for missing stake amounts",
                   sfdp.get("use_jpool_composition")) + button("Save SFDP inputs"))
    return ('<details id="observation"' + (' open' if query.get("observation_wallet") else '')
            + '><summary>Historical wallet observations</summary>' + record
            + '<div class="page-destinations">'
            + page_destination(f"/{HISTORICAL_REVIEW}#assumption", "Open historical stake overrides") + '</div></details>'
            + '<details><summary>Historical SFDP inputs</summary><p>Enter the eligible external active stake for the vote. '
            'The optional activation model uses a target epoch covered by the statement and the observed active matching tranche. '
            'Select an epoch above to load its saved inputs.</p>' + sf + '</details>')


def submit(app, profile, fields):
    from .practical_actions import _units
    from .practical_sfdp import save_sfdp
    root, vote, action = app.root, profile["vote"], fields["action"]
    if action == "p-provider-selection":
        profile["stake_selection"] = dict(providers=[p for p in multi.PROVIDERS if fields.get(p) == "yes"],
                                          **{k: fields.get(k) == "yes" for k in (*COMPONENTS, "marinade")})
        profile["estimate_stake_gaps"] = fields.get("estimate_stake_gaps") == "yes"
        return None
    row = dict(fields)
    if not row.get("epoch", "").isdigit():
        raise InputError("Choose an epoch in the current statement.", field="epoch")
    row["epoch"] = int(row["epoch"])
    if action == "p-provider-observation":
        row["position_ids"] = [s.strip() for s in fields.get("position_ids", "").split(",") if s.strip()]
        row.update({k: _units(row[k], k) if row.get(k) else None for k in multi.AMOUNTS})
        multi.save_observation(root, vote, row)
    else:
        row.update({k: _units(row[k], k) if row.get(k) else None for k in SFDP_AMOUNTS})
        row["active_target_epoch"] = int(row["active_target_epoch"]) if row.get("active_target_epoch") else None
        row["use_jpool_composition"] = fields.get("use_jpool_composition") == "yes"
        save_sfdp(root, vote, row)
    return None


monthly_effect = comparison
