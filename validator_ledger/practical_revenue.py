"""One earned-basis estimate from effective epoch evidence, in original integer units."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from . import account_roles
from .allocation import apportion, month_start, months, next_month, utc
from .claims import public_key
from .practical_market_prices import HOUR, SOURCE, TERMS, RIGHTS
from .practical_revenue_sources import capture_history, source_data

UNIT = Decimal(10**9)
INCOME = ("inflation", "jito", "leader", "subsidy")
COSTS = ("vote_cost", "vat", "claim_cost")
STREAMS = (*INCOME, "shared", *COSTS)
LIMITATIONS = [
    "Earned intervals use adjacent first-block times in UTC. Epoch aggregates use elapsed-time proration.",
    "Leader rewards already include retained priority fees. Delegated principal and delegator income are excluded.",
    "Validator-linked vote fees and admission debits are modeled as operator costs unless responsibility is supplied. "
    "VAT paid in the preceding epoch covers the following service epoch.",
    "Undocumented off-chain sharing, rebates, other incentives (including BAM) and additional operating charges "
    "can change the available subtotal. Unreported amounts have no assumed numerical bound.",
    "Provider agreement may reflect shared Solana RPC or Jito inputs. Incomplete block samples never replace whole-epoch income.",
    "Source selection uses a reconciled whole commission credit first, then JPool/SVT integer amounts, then a "
    "like-for-like Trillium field. Supplied capture order determines the effective revision for overlapping requests.",
]


def _price(value):
    return None if value is None else format(value, "f")


def _hour_rate(prices, timestamp):
    row = prices.get(str(int(timestamp.timestamp()) // HOUR * HOUR), {})
    return Decimal(row["price"]) if row.get("status") in ("observed", "carried") else None


def _hour_weighted(start, end, prices):
    tick = timedelta(microseconds=1)
    span = (end - start) // tick
    weighted = priced = 0
    while start < end:
        seconds = (int(start.timestamp()) // HOUR + 1) * HOUR
        edge = min(end, datetime.fromtimestamp(seconds, timezone.utc))
        weight = (edge - start) // tick
        rate = _hour_rate(prices, start)
        if rate is not None:
            priced += weight
            weighted += weight * rate
        start = edge
    return weighted / Decimal(span) if priced else None, priced == span


def _hourly_fee_value(epoch, prices, month, units):
    if not units:
        return Decimal(0), Decimal(0)
    total, dated, known = 0, 0, []
    for fee in epoch.get("claim_fees", ()):
        amount = fee.get("operator_cost_lamports")
        if amount is None or not fee.get("instant"):
            continue
        instant = utc(fee["instant"])
        if instant.strftime("%Y-%m") != month:
            continue
        total += amount
        rate = _hour_rate(prices, instant)
        if rate is not None:
            dated += amount
            known.append(rate * Decimal(amount) / UNIT)
    partial = sum(known, Decimal(0)) if known else None
    return partial if dated == total == units else None, partial


def adjusted_allocations(epoch, adjusted_streams):
    """Reuse the original record's UTC intervals and rates for a scenario's integer streams."""
    if not epoch.get("start") or not epoch.get("end"):
        return []
    start, end = utc(epoch["start"]), utc(epoch["end"])
    ranges = apportion(0, start, end, timezone.utc)
    result = {m: dict(month=m, streams={}, stream_usd={}, priced_stream_usd={}, prorated=len(ranges)>1)
              for m in ranges}
    prices = epoch.get("daily_prices", {})
    fallback = epoch.get("epoch_price")
    hourly = epoch.get("hourly_prices")
    with localcontext() as ctx:
        ctx.prec = 80
        weighted = {m: _hour_weighted(max(start, month_start(m)), min(end, next_month(month_start(m))), hourly)
                    for m in ranges} if hourly is not None else {}
    for stream, units in adjusted_streams.items():
        parts = apportion(units, start, end, timezone.utc) if units is not None else {}
        for month, row in result.items():
            value, partial = None, None
            if month in parts:
                lo = month_start(month)
                days = (apportion(parts[month], max(start, lo), min(end, next_month(lo)), timezone.utc, daily=True)
                        if hourly is None else {})
                if stream == "claim_cost" and epoch.get("claim_fee_days"):
                    # Traceable transaction charges stay on the day they were incurred.
                    actual = epoch["claim_fee_days"]
                    if units != sum(actual.values()):
                        raise ValueError("A scenario cannot reassign an observed transaction fee")
                    days = {d:n for d,n in actual.items() if d.startswith(month)}
                    parts[month] = sum(days.values())
                with localcontext() as ctx:
                    ctx.prec = 80
                    if hourly is not None:
                        if stream == "claim_cost" and epoch.get("claim_fee_days"):
                            value, partial = _hourly_fee_value(epoch, hourly, month, parts[month])
                        else:
                            rate, complete = weighted[month]
                            partial = (Decimal(0) if not parts[month] else
                                       Decimal(parts[month]) * rate / UNIT if rate is not None else None)
                            value = partial if complete or not parts[month] else None
                    else:
                        dated = [Decimal(n) * Decimal(prices[d]) / UNIT for d,n in days.items() if n and d in prices]
                        partial = sum(dated, Decimal(0)) if dated or not parts[month] else None
                        if all(d in prices or not n for d,n in days.items()):
                            value = partial
                        elif fallback is not None:
                            value = partial = Decimal(parts[month]) * Decimal(fallback["price"]) / UNIT
            row["streams"][stream] = parts.get(month)
            row["stream_usd"][stream] = _price(value)
            row["priced_stream_usd"][stream] = _price(partial)
    return list(result.values())


def _totals(values):
    """Report available magnitudes, leaving a wholly uncovered group empty."""
    def subtotal(keys, deductions=()):
        numbers = [values.get(k) for k in keys] + [
            -values[k] if values.get(k) is not None else None for k in deductions]
        found = [n for n in numbers if n is not None]
        return sum(found) if found else None
    gross = subtotal(INCOME, ("shared",))
    network = subtotal(COSTS)
    net = subtotal(INCOME, ("shared", *COSTS)) if gross is not None or network else None
    return dict(gross=gross, network_cost=network, net=net)


def _classify(epoch, sources, external_costs):
    streams, metadata, differences = {}, {}, []
    for stream in STREAMS:
        choices = sources.get(stream, [])
        chosen = choices[0] if choices else None
        streams[stream] = chosen["lamports"] if chosen else None
        if chosen is None:
            metadata[stream] = dict(status="unavailable", evidence=[])
            continue
        metadata[stream] = dict(chosen)
        if stream in ("vote_cost", "vat"):
            responsibility = external_costs.get(stream, "modeled operator")
            metadata[stream].update(responsibility=responsibility, reported_lamports=chosen["lamports"])
            if responsibility == "third party":
                streams[stream] = 0
            elif responsibility == "unknown":
                streams[stream] = None
        for other in choices[1:]:
            p, q = chosen["lamports"], other["lamports"]
            if p is None or q is None:
                metadata[stream]["conflict"] = True
                continue
            if p != q:
                metadata[stream]["conflict"] = True
            differences.append(dict(epoch=epoch, stream=stream, primary=chosen["source"], comparison=other["source"],
                                    primary_lamports=p, comparison_lamports=q,
                                    evidence=sorted(set(chosen["evidence"] + other["evidence"]))))
    return streams, metadata, differences


def _percent(delta, base):
    return _price(Decimal(abs(delta)) * 100 / abs(base)) if base else None


def _compare(row, totals, pct, usd):
    delta = row["primary_lamports"] - row["comparison_lamports"]
    percent = _percent(delta, row["comparison_lamports"])
    row.update(signed_lamports=delta, absolute_lamports=abs(delta), pct_of_comparison=percent,
               pct_of_gross=_percent(delta, totals["gross"]), pct_of_net=_percent(delta, totals["net"]),
               warning=(abs(delta) * 100 > pct * abs(row["comparison_lamports"])
                        or row["difference_usd"] is not None and abs(Decimal(row["difference_usd"])) > usd))
    return row


def _delta_slices(epoch, row):
    parts = adjusted_allocations(epoch, {"a": row["primary_lamports"], "b": row["comparison_lamports"]})
    for part in parts:
        a, b = part["stream_usd"]["a"], part["stream_usd"]["b"]
        yield dict(month=part["month"], a=part["streams"]["a"], b=part["streams"]["b"],
                   usd=Decimal(a) - Decimal(b) if a is not None and b is not None else None)


def _covered(spans, month):
    pos = month_start(month)
    stop = next_month(pos)
    for first, last in sorted(spans):
        if first > pos:
            break
        pos = max(pos, last)
        if pos >= stop:
            return True
    return False


def _summarize(month, records):
    streams, usd, missing, spans = {}, {}, set(), []
    warnings = set()
    for stream in STREAMS:
        matched = [a["streams"][stream] for _, a in records if a["streams"][stream] is not None]
        streams[stream] = sum(matched) if matched else None
        quotes = [a["stream_usd"][stream] for _, a in records if a["streams"][stream] is not None]
        usd[stream] = (sum((Decimal(q) for q in quotes), Decimal(0)) if quotes and None not in quotes else None)
        if len(matched) < len(records) or not records:
            missing.add(stream)
        if None in quotes:
            missing.add("historical SOL/USD")
    for epoch, _ in records:
        spans.append((utc(epoch["start"]), utc(epoch["end"])))
        warnings.update(epoch["warnings"])
    calendar = _covered(spans, month)
    if not calendar:
        missing.add("epoch calendar coverage")
    totals = _totals(streams)
    # A missing known slice's price disables the full USD number; preserve known priced amounts separately.
    available = {s: [Decimal(a["priced_stream_usd"][s]) for _, a in records
                     if a["priced_stream_usd"][s] is not None] for s in STREAMS}
    priced = _totals({s: sum(v) if v else None for s, v in available.items()})
    result = dict(month=month, complete_calendar=calendar, missing=sorted(missing), warnings=sorted(warnings),
                  streams=streams, stream_usd={s: _price(n) for s,n in usd.items()},
                  priced_net_usd=_price(priced["net"]), available_net_usd=_price(priced["net"]),
                  epochs=[e["epoch"] for e, _ in records], estimate_status="conditional available subtotal")
    for key, amount in totals.items():
        keys = (*INCOME, "shared") if key == "gross" else COSTS if key == "network_cost" else STREAMS
        price_gap = any(streams[s] is not None and usd[s] is None for s in keys)
        result[key+"_lamports"] = amount
        result[key+"_usd"] = None if price_gap else _price(_totals(usd)[key])
    return result


def _rollups(monthly):
    result = []
    for year in sorted({r["month"][:4] for r in monthly}):
        rows = [r for r in monthly if r["month"].startswith(year)]
        item = dict(year=year, months=[r["month"] for r in rows], missing=sorted({m for r in rows for m in r["missing"]}),
                    complete_calendar=len(rows)==12 and all(r["complete_calendar"] for r in rows))
        for key in ("gross", "network_cost", "net"):
            units = [r[key+"_lamports"] for r in rows if r[key+"_lamports"] is not None]
            item[key+"_lamports"] = sum(units) if units else None
            values = [r[key+"_usd"] for r in rows if r[key+"_lamports"] is not None]
            item[key+"_usd"] = _price(sum(Decimal(v) for v in values)) if values and None not in values else None
        result.append(item)
    return result


def _matching_role(mappings, role, account, *instants):
    if not account or not all(instants):
        return None
    return next((m for m in mappings if m["role"] == role and m["account"] == account
                 and all(account_roles.effective(m, t) for t in instants)), None)


def revenue_report(root, vote, first_month, last_month, *, captures=(), public_example=False, price_bundle=None,
                   threshold_pct="5", threshold_usd="250", archive=None, cost_responsibility=None, mappings=(), market=None):
    """Earned report for inclusive UTC months. All returned amounts are JSON-safe and unrounded."""
    public_key(vote)
    mappings = account_roles.normalized(mappings)
    selected = months(first_month, last_month)
    pct, usd = Decimal(str(threshold_pct)), Decimal(str(threshold_usd))
    if not all(n.is_finite() and n >= 0 for n in (pct, usd)):
        raise ValueError("Reconciliation thresholds must be nonnegative and finite")
    if cost_responsibility is None:
        cost_responsibility = {}
    defaults, overrides = {}, {}
    for key, value in cost_responsibility.items():
        if key in COSTS and key != "claim_cost":
            defaults[key] = value
        elif str(key).isdigit() and isinstance(value, dict) and set(value) <= {"vote_cost", "vat"}:
            overrides[int(key)] = value
        else:
            raise ValueError("Invalid network cost responsibility")
    if any(v not in ("operator", "third party", "unknown") for group in (defaults, *overrides.values()) for v in group.values()):
        raise ValueError("Invalid network cost responsibility")
    (svt_rows, boundaries, revisions, prices, trillium, direct, gaps, rates, evidence) = source_data(
        Path(root), vote, captures, public_example, price_bundle, archive)
    with localcontext() as ctx:
        ctx.prec = 80
        return _assemble(vote, selected, svt_rows, boundaries, revisions, prices, trillium, direct, gaps, rates,
                         evidence, defaults, overrides, pct, usd, mappings, market=market)


def _assemble(vote, selected, svt_rows, boundaries, revisions, prices, trillium, direct, gaps, rates,
              evidence, defaults, overrides, pct, usd, mappings, *, market=None):
    epochs, unallocated, comps, by_month, pairs = [], [], [], defaultdict(list), defaultdict(list)
    lo, hi = month_start(selected[0]), next_month(month_start(selected[-1]))
    timeline = [(n, utc(v)) for n,(v,_) in sorted(boundaries.items()) if v is not None]
    if any(a[1] >= b[1] for a,b in zip(timeline, timeline[1:])):
        raise ValueError("Effective epoch boundaries are out of sequence")
    for e in sorted(set(svt_rows) | set(trillium) | set(direct)):
        start, start_ref = boundaries.get(e, (None, None))
        end, end_ref = boundaries.get(e+1, (None, None))
        if not (start and end):
            gaps.append(f"Epoch {e}: missing start or following boundary; income and costs unallocated")
            unallocated.append(dict(epoch=e, start=start, end=end, selected_vote=vote,
                                    svt=svt_rows.get(e), direct=direct.get(e), trillium=trillium.get(e)))
            continue
        if utc(start) >= hi or utc(end) <= lo:
            continue
        row = svt_rows.get(e, {})
        svt = row.get("observations", {})
        options = {s: [v[s] for v in (direct.get(e, {}), svt, trillium.get(e, {})) if s in v] for s in STREAMS}
        # Never charge both the reported debit and its subsequent service allocation.
        if e <= 1064:
            options["vat"] = [dict(source="Mainnet activation", field="pre-admission service", lamports=0,
                                  status="protocol rule", evidence=["https://solana.com/upgrades/bls-pubkey-vat"])]
        else:
            debit = svt_rows.get(e-1, {}).get("observations", {}).get("vat_debit")
            if debit is not None:
                options["vat"].append(dict(debit, payment_epoch=e-1))
        last_instant = (utc(end) - timedelta(microseconds=1)).isoformat()
        matched_roles = []
        identity_role = _matching_role(mappings, "Validator identity", row.get("identity"), start, last_instant)
        if identity_role:
            matched_roles.append(dict(declaration=identity_role, basis="indexed epoch identity",
                                      evidence=[row["ref"]]))
        charges = [dict(c) for c in direct.get(e, {}).get("claim_fees", [])]
        claim_fee_days = defaultdict(int)
        for charge in charges:
            payer_role = _matching_role(mappings, "Operating payer", charge.get("payer"), charge["instant"])
            if payer_role:
                matched_roles.append(dict(declaration=payer_role, basis="dated transaction fee payer",
                                          evidence=charge["evidence"]))
                if (charge["operator_cost_lamports"] is None and charge.get("category") == "claim transaction"
                        and charge.get("purpose") == "validator operation"):
                    charge.update(operator_cost_lamports=charge["lamports"], responsibility="operator-declared",
                                  payer_declaration=payer_role)
            if charge["operator_cost_lamports"] is not None and charge["instant"]:
                instant = utc(charge["instant"])
                if not utc(start) <= instant < utc(end):
                    raise ValueError("Claim fee execution time and epoch conflict")
                claim_fee_days[instant.date().isoformat()] += charge["operator_cost_lamports"]
        if claim_fee_days:
            options["claim_cost"] = [dict(source="Finalized RPC", field="meta.fee", lamports=sum(claim_fee_days.values()),
                       evidence=sorted({r for c in charges for r in c["evidence"]}), status=("conditional payer allocation" if any(c.get("payer_declaration") for c in charges)
                               else "verified subtotal"))]
        responsibilities = {**defaults, **overrides.get(e, {})}
        streams, meta, comparisons = _classify(e, options, responsibilities)
        outside_beneficiary = [s for s in ("inflation", "jito") if meta[s].get("beneficiary")
                               and meta[s]["beneficiary"] not in (vote, row.get("identity"))]
        withheld_beneficiary = []
        for s in ("inflation", "jito"):
            evidence_row = meta[s]
            instants = [start, last_instant]
            if not evidence_row.get("entitlement_only"):
                instants.append(evidence_row.get("settlement_utc"))
            recipient = _matching_role(mappings, "Reward recipient", evidence_row.get("beneficiary"), *instants)
            if recipient and s in direct.get(e, {}) and evidence_row.get("lamports") is not None:
                matched_roles.append(dict(declaration=recipient, basis="earned interval and beneficiary evidence",
                                          evidence=evidence_row["evidence"]))
            else:
                recipient = None
            if s in outside_beneficiary:
                if recipient and s == "jito" and streams[s] is not None:
                    evidence_row.update(status="conditional declared recipient", observed_status=evidence_row["status"],
                                        recipient_declaration=recipient)
                else:
                    evidence_row.update(status="operator entitlement unconfirmed", observed_lamports=streams[s])
                    streams[s] = None
                    withheld_beneficiary.append(s)
        fallback = prices.get(e) if market is None and not rates.sources else None
        if fallback:
            # Epoch closes may precede the next first-block boundary by several hours.
            stamp = utc(fallback["time"])
            if not (utc(start) <= stamp < utc(end) + timedelta(days=1)):
                gaps.append(f"Epoch {e}: mismatched provider price timestamp; SOL/USD withheld")
                fallback = None
        daily = {}
        if market is None:
            days = apportion(0, utc(start), utc(end), timezone.utc, daily=True)
            daily = {d: str(rates.prices[d]) for d in days if d in rates.prices}
        warnings = []
        if any(m.get("recipient_declaration") for m in meta.values()):
            warnings.append("Jito commission attributed conditionally using a dated operator beneficiary declaration.")
        if any(c.get("payer_declaration") for c in charges):
            warnings.append("Claim fee allocated conditionally using a dated operator payer declaration.")
        if withheld_beneficiary:
            warnings.append("Commission to a separate beneficiary withheld pending evidence of operator entitlement.")
        if "combined_vote_vat" in trillium.get(e, {}):
            warnings.append("Trillium's vote cost includes admission in this era; retained as a combined observation outside component totals.")
        if streams["shared"] is None:
            warnings.append("Downstream reward sharing unconfirmed; available gross and net are before any unknown share.")
        elif streams["shared"]:
            warnings.append("Reported shared rewards deducted as a modeled downstream amount; retention terms require confirmation.")
        if any(v == "unknown" and options.get(s) and options[s][0]["lamports"] for s, v in responsibilities.items()):
            warnings.append("Charge responsibility unresolved; the reported debit is excluded from the available subtotal.")
        if any(c["operator_cost_lamports"] is None for c in charges):
            warnings.append("Observed claim fees have an external payer or unresolved purpose; operator liability unconfirmed.")
        if any(s in options and options[s] and options[s][0]["lamports"] and s not in responsibilities for s in ("vote_cost", "vat")):
            warnings.append("Validator-linked charges modeled as operator-funded; reimbursement and ultimate responsibility unconfirmed.")
        if e >= 990:
            warnings.append("BAM or other token-denominated incentives may require separate evidence and valuation.")
        if any(meta[s].get("conflict") for s in STREAMS):
            warnings.append("Provider observations differ; see matched-coverage comparisons.")
        stake = svt.get("active_stake") or trillium.get(e, {}).get("active_stake") or {}
        epoch = dict(epoch=e, vote=vote, identity=row.get("identity"), start=start, end=end,
                     active_stake_lamports=stake.get("lamports"), active_stake_evidence=stake, streams=streams,
                     combined_vote_vat=trillium.get(e, {}).get("combined_vote_vat"),
                     stream_evidence=meta, evidence=sorted(set([start_ref,end_ref]+[r for m in meta.values() for r in m["evidence"]])),
                     observations=options, daily_prices=daily, epoch_price=fallback, warnings=warnings,
                     claim_fees=charges, claim_fee_days=dict(claim_fee_days), matched_roles=matched_roles,
                     price_source=rates.sources.get("sol_usd") or ("SVT historical epoch close" if fallback else None))
        if market is not None:
            first = int(utc(start).timestamp()) // HOUR * HOUR
            stop = utc(end).timestamp()
            hourly = {str(at): market["hourly"][at] for at in range(first, int(stop) + 1, HOUR)
                      if at in market["hourly"] and at < stop}
            epoch.update(hourly_prices=hourly, price_source="Birdeye hourly SOL/USD")
            if any(row["status"] in ("stale", "unknown") for row in hourly.values()):
                warnings.append("Stale or undated Birdeye SOL/USD hours were excluded from valuation.")
        epoch["allocations"] = adjusted_allocations(epoch, streams)
        amounts = _totals(streams)
        epoch.update({k+"_lamports": v for k,v in amounts.items()})
        for a in epoch["allocations"]:
            if a["month"] in selected:
                by_month[a["month"]].append((epoch, a))
        for c in comparisons:
            slices = list(_delta_slices(epoch, c))
            values = [s["usd"] for s in slices]
            c["difference_usd"] = _price(sum(values)) if None not in values else None
            comps.append(_compare(c, amounts, pct, usd))
            for s in slices:
                if s["month"] in selected:
                    pairs[s["month"], c["stream"], c["primary"], c["comparison"]].append((c,s))
        epochs.append(epoch)
    monthly = [_summarize(m, by_month[m]) for m in selected]
    indexed = {r["month"]: r for r in monthly}
    for (m, stream, primary, other), matching in sorted(pairs.items()):
        differences = [s["usd"] for _,s in matching]
        c = dict(month=m, stream=stream, primary=primary, comparison=other,
                 primary_lamports=sum(s["a"] for _,s in matching), comparison_lamports=sum(s["b"] for _,s in matching),
                 epochs=[r["epoch"] for r,_ in matching], evidence=sorted({f for r,_ in matching for f in r["evidence"]}),
                 difference_usd=_price(sum(differences)) if None not in differences else None)
        row = indexed[m]
        c["complete_comparison"] = row["complete_calendar"] and c["epochs"] == row["epochs"]
        comps.append(_compare(c, _totals(row["streams"]), pct, usd))
        if c["warning"]:
            row["warnings"].append(f"Review {primary} vs {other} {stream} difference on {len(matching)} matched epochs.")
    price_sources = rates.sources or ({"sol_usd": "SVT historical epoch close; upstream fixing and business redistribution rights unresolved."}
                                     if prices else {})
    if market is not None:
        price_sources = {"sol_usd": dict(provider=SOURCE, method="Hourly close, weighted by UTC overlap",
                                         terms=TERMS, rights=RIGHTS)}
    return dict(vote=vote, basis="earned UTC", epochs=epochs, months=monthly, years=_rollups(monthly),
                account_mappings=[dict(**m, observed_epochs=[r["epoch"] for r in epochs if any(
                    matched["declaration"] == m for matched in r["matched_roles"])]) for m in mappings],
                comparisons=comps, revisions=revisions, unallocated_epochs=unallocated, source_gaps=gaps, evidence=evidence, limitations=LIMITATIONS,
                price_sources=price_sources,
                **({"market_prices": {k: market[k] for k in ("coverage", "checkpoints")}} if market is not None else {}),
                thresholds=dict(percent=str(pct), usd=str(usd)))
