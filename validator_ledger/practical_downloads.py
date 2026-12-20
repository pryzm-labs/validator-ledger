"""Downloads: CSV exports, the printable statement and the Kamino capital report."""
import csv
from decimal import Decimal
import hashlib
import io
import json

from . import practical_finance as finance
from . import practical_statement as model
from .allocation import months
from .dashboard_html import esc
from .dashboard_profile import InputError
from .evidence import _publish_blob, child, private_root
from .amounts import json_bytes, sol
from .dashboard_validators import display_name
from .practical_dashboard import VAULT_ESTIMATE_NOTE, quality, summary_table


def _public_csv(fields, rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fields, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        cleaned = {}
        for k in fields:
            value = row.get(k)
            if isinstance(value, (dict, list, tuple)):
                value = json.dumps(value, ensure_ascii=False, default=str)
            if isinstance(value, str) and value.lstrip().startswith(("=", "@", "+", "-")):
                try:
                    Decimal(value)
                except ArithmeticError:
                    value = "'" + value
            cleaned[k] = value
        writer.writerow(cleaned)
    return output.getvalue().encode()


def capital_report(root, profile, history, attribution):
    from .practical_stake import scenario_amounts
    rows = []
    for epoch in history["epochs"]:
        r = attribution[epoch["epoch"]]
        modes = {m: scenario_amounts(epoch["streams"], r, m) for m in ("BCDE" if "combined_active_lamports" in r else "BCD")}
        def difference(first, second):
            return {k: model.subtract(first.get(k), second.get(k)) for k in model.DEPENDENT}
        rows.append(dict(r, start=epoch["start"], end=epoch["end"],
                         personal_revenue_lamports=difference(epoch["streams"], modes["B"]),
                         incremental_bonus_revenue_lamports=difference(modes["B"], modes["C"]),
                         selected_pool_revenue_lamports=difference(epoch["streams"], modes["D"]),
                         combined_revenue_lamports=difference(epoch["streams"], modes["E"]) if "E" in modes else None))
    from .practical_directed_estimates import wallet_estimates
    from .practical_directed_history import monthly_coverage, saved_wallet_history
    from .practical_pool_sources import current_observations
    from .practical_stake import wallets
    registry = wallets(root, profile["vote"])
    directed = saved_wallet_history(root, profile, registry, verify=True)
    estimated = wallet_estimates(root, profile["vote"], directed, history["epochs"], registry=registry, verify=True)
    return dict(current_observations=current_observations(root, profile["vote"], confidential=True),
                directed_wallet_history=directed,
                estimated_directed_principal=estimated,
                directed_monthly_coverage=monthly_coverage(profile["vote"],
                    months(profile["start_month"], profile["end_month"]), history, attribution, directed,
                    registry=registry, estimated=estimated)
                if registry else [],
                vote=profile["vote"], first_month=profile["start_month"], last_month=profile["end_month"],
                historical_revenue=profile.get("revenue_digest"), epochs=rows, selected_pools=profile.get("selected_pools", []),
                basis="Whole earned epochs. The monthly scenario CSV prorates their earnings to the selected UTC period. "
                      "Holdings are inclusive of eligible leverage. Ownership relies on dated local declarations. "
                      "The direction-only counterfactual holds the pool and other validators constant. "
                      "Leader income uses expected earning capacity. Active bonus requires separate evidence or an explicit estimate.")


def price_note(sources):
    """Price sources in words: what was used for each pair, and any terms that apply."""
    parts = []
    for pair, source in sources.items():
        text = " · ".join(str(v) for v in source.values() if v) if isinstance(source, dict) else str(source)
        parts.append(f"{pair.replace('_', '/').upper()} prices: {text}")
    return " ".join(parts)


def download(root, profile, query):
    kind, mode = query.get("kind"), query.get("mode", "A")
    if mode not in model.MODES:
        raise InputError("Choose a supported reporting view.")
    history = model.revenue(root, profile)
    if kind == "evidence":
        return "private-revenue-evidence.json", "application/json", json_bytes(history)
    if kind == "comparisons":
        fields = ("epoch", "month", "epochs", "complete_comparison", "stream", "primary", "comparison",
                  "primary_lamports", "comparison_lamports", "signed_lamports", "absolute_lamports",
                  "pct_of_comparison", "pct_of_gross", "pct_of_net", "difference_usd", "warning", "evidence")
        return "source-comparison.csv", "text/csv; charset=utf-8", _public_csv(fields, history["comparisons"])
    if kind not in {"monthly", "annual", "print", "scenarios", "capital"}:
        raise InputError("Select an available export.")
    include_performance = query.get("performance") == "1"
    if include_performance and (not profile.get("capital_performance") or mode != "A" or kind not in {"monthly", "annual", "print"}):
        raise InputError("Enable capital performance and select a recorded monthly, annual or printable report.")
    attribution = model.stake_history(root, profile, history) if mode != "A" or include_performance or kind in {"scenarios", "capital"} else None
    if kind == "capital":
        report = capital_report(root, profile, history, attribution)
        if profile.get("capital_performance"):
            from .practical_capital import performance
            report["capital_performance"] = performance(root, profile, history, reports=attribution)
            return "private-stake-contribution.json", "application/json", json.dumps(report, default=str, sort_keys=True, indent=2).encode()
        return "private-stake-contribution.json", "application/json", json_bytes(report)

    rows = model.statement(root, profile, history, mode, attribution)
    analysis = None
    if include_performance:
        from . import practical_capital
        analysis = practical_capital.performance(root, profile, history, reports=attribution, baseline=rows)
    if kind == "scenarios":
        rows = [r for m in model.MODES for r in model.statement(root, profile, history, m, attribution)]
    elif kind == "annual":
        rows = model.rollup(rows, lambda r: r["month"][:4])

    if include_performance:
        practical_capital.attach_to_report(rows, analysis, kind == "annual")

    # The receipt stays local, so ordinary statements can identify the exact inputs without disclosing notes or wallets.
    receipt = dict(vote=profile["vote"], selected_revenue=profile.get("revenue_digest"), manual=finance.read_months(root),
                   selected_months=[profile["start_month"], profile["end_month"]], method="practical-earned-1",
                   attribution=attribution, pricing=history.get("price_sources"), cost_responsibility=profile.get("cost_evidence", {}))
    recurring = finance.read_recurring(root)
    if recurring:
        receipt["recurring"] = recurring
    from .practical_phase_bonds import receipt as bond_receipt
    bonds = bond_receipt(root, profile["vote"])
    if bonds is not None:   # a workspace without bonds keeps the receipt it had
        receipt["phase_bonds"] = bonds
    # Monthly rows carry the inputs taken from recurring values as a list; exports show them as text.
    rows = [dict(r, recurring_inputs="; ".join(r["recurring_inputs"])) if isinstance(r.get("recurring_inputs"), list) else r
            for r in rows]
    if attribution is not None and model.vault_estimate_enabled(profile):
        receipt["vault_estimate_period"] = profile["vault_estimate_period"]
    if attribution is not None and profile.get("estimate_stake_gaps"):
        receipt["estimate_stake_gaps"] = True
    if analysis is not None:
        receipt["capital_performance"] = json.loads(json.dumps(analysis, default=str))
    body = json_bytes(receipt)
    pin = hashlib.sha256(body).hexdigest()
    directory = private_root(child(root, "practical-statements"))
    _publish_blob(child(directory, pin), body)
    notes = " | ".join(history.get("limitations", []))
    rights = price_note(history.get("price_sources", {}))
    if kind == "print":
        capital_html = ""
        if include_performance:
            from .practical_capital_dashboard import monthly_table
            capital_html = '<h2>Personal capital performance · SOL</h2>' + monthly_table(rows, exact=True)
        columns = ("month", "gross", "vote_cost", "vat", "net", "net_usd", "known_expenses_usd",
                   "operating_surplus_usd", "labor_value_usd", "economic_profit_usd")
        title = display_name(profile, root)
        html = ('<!doctype html><html lang="en"><meta charset="utf-8"><title>' + esc(title) + ' · financial statement</title>'
                '<style>body{font:14px system-ui;margin:3vw;color:#193936}table{border-collapse:collapse;width:100%}'
                'td,th{padding:.45em;border-bottom:1px solid #bbb;text-align:right}h1{font:36px Georgia}details{margin:1em 0}'
                'code{overflow-wrap:anywhere}p{max-width:95ch}@page{size:landscape}</style><main><h1>'
                + esc(title) + '</h1><p>Vote account ' + esc(profile["vote"]) + '</p><p>'
                + esc(model.MODES[mode]) + ' · Earned UTC · ' + esc(profile["start_month"]) + ' through ' + esc(profile["end_month"])
                + ' · Historical estimates for internal use</p>'
                + ('<p>Synthetic expense and labor assumptions accompany the public historical revenue.</p>' if profile.get("public_example") else '')
                + ('<p>' + VAULT_ESTIMATE_NOTE + '</p>' if mode in {"B", "C"} and model.vault_estimate_enabled(profile) else '')
                + summary_table(rows, columns, exact=True) + '<h2>Operating inputs · USD</h2>'
                + summary_table(rows, ("month", *finance.EXPENSE_FIELDS, finance.DEPOSIT_FIELD, "management_cost_usd", "management_status", "status",
                                       *(("recurring_inputs",) if recurring else ())), exact=True)
                + capital_html
                + quality(rows).replace('<details>', '<details open>') + '<p>' + esc(notes) + '</p><p>'
                + esc(rights) + '</p><p>Local statement receipt <code>' + esc(pin) + '</code></p></main></html>')
        return "financial-statement.html", "text/html; charset=utf-8", html.encode()
    fields = ("month", "start", "end", "mode", *(k + "_sol" for k in model.NATIVE), *model.MONEY,
              # A workspace without recurring values keeps the columns it had before they existed.
              "management_status", *(("recurring_inputs",) if recurring else ()), "labor_hours",
              "break_even_hours_month", "break_even_hours_week", "break_even_annual_usd",
              "status", "gaps", "warnings", "vote", "evidence_id", "input_receipt", "scope", "limitations", "pricing")
    if include_performance:
        fields = (*fields, *practical_capital.EXPORT_FIELDS)
    records = [dict(r, **{k + "_sol": sol(r[k]) if r[k] is not None else "" for k in model.NATIVE},
                    vote=profile["vote"], input_receipt=pin, scope=("Public revenue, synthetic expenses and labor"
                    if profile.get("public_example") else "Internal earned-basis estimate"), limitations=notes, pricing=rights) for r in rows]
    return "validator-" + kind + ".csv", "text/csv; charset=utf-8", _public_csv(fields, records)
