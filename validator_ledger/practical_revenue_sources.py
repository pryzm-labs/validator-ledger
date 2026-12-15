"""Bounded read-only source capture and replay for the practical earned report."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import gzip
from itertools import groupby
import json
from pathlib import Path
import re
import tempfile
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, Request

from .onchain import VOTE, digest
from . import capture, commission_capture, evidence as evidence_files, network_costs, producer, providers, svt, valuation
from .allocation import last_completed_utc_month, month_start, next_month, utc
from .claims import public_key
from .evidence import child, private_root, REVENUE, screen_evidence
from .historical_sources import HistoricalEvidence

SVT_FIELDS = {"inflation": "commissionReward", "jito": "jitoReward", "leader": "votingReward",
              "subsidy": "votingCompensation", "vote_cost": "votingFee", "vat_debit": "vatDebit",
              "shared": "votingRewardShared", "active_stake": "totalStake"}
TRILLIUM_FIELDS = {"leader": "total_block_rewards_after_burn", "inflation": "validator_inflation_reward",
                   "jito": "mev_to_validator", "subsidy": "sfdp_vote_compensation",
                   "active_stake": "activated_stake"}
PUBLIC_COMMISSIONS = ("m02-commissions-735-749-85d03447",
                      "381fe7c09af58ab375bea3c9d6cda1562a47026cc92ff872421b1979ef342ba5")
EXTRA = re.compile(r"practical-index-([0-9]+)-([0-9]+)-[a-zA-Z0-9_-]{8}")
LIMIT = 16_000_000


def observations(row, fields, source, ref, *, sol=False):
    return {stream: dict(source=source, field=field, lamports=providers._lamports(row[field], sol),
                         evidence=[ref], status="provider-reported")
            for stream, field in fields.items() if row.get(field) not in (None, "", "-", "—")}


def _get(url):
    req = Request(url, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                "User-Agent": "ValidatorLedger/0.1 (historical research)"})
    try:
        with build_opener(capture._NoRedirect).open(req, timeout=25) as response:
            data = response.read(LIMIT + 1)
            if len(data) > LIMIT:
                raise ValueError("Historical response exceeds the bounded size")
            screen_evidence(data)
            return response.status, data
    except HTTPError as exc:
        status = exc.code
        exc.close()
        return status, None
    except (OSError, URLError, HTTPException):
        return None, None


def _json(raw):
    return json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw, parse_float=Decimal)


def _epoch_url(origin, instant):
    return f"{origin}/epochs/epoch-by-timestamp/{int(instant.timestamp() * 1000)}/mainnet"


def _trillium_url(epoch):
    return f"https://api.trillium.so/validator_rewards/{epoch}"


def _prices_url(first, last):
    return f"{capture.BASE}/coins-history/solana?epoch={first}-{last}&network=mainnet"


def _save_get(folder, files, name, url):
    stamp = datetime.now(timezone.utc).isoformat()
    code, raw = _get(url)
    record = dict(url=url, method="GET", http=code, retrieved_utc=stamp)
    files[name] = record
    if raw is not None:
        screen_evidence(raw)
        (folder / name).write_bytes(raw)
        record.update(bytes=len(raw), sha256=digest(raw))
    return raw


def capture_history(root, vote, first_month, last_month, *, captures=(), reingest=False, verify_epochs=(),
                    on_progress=None, include_prices=True):
    """Fetch missing epochs or re-ingest the requested period. Return new evidence pins."""
    public_key(vote)
    first, end = month_start(first_month), next_month(month_start(last_month))
    if first >= end or last_month > last_completed_utc_month():
        raise ValueError("Choose completed calendar months in chronological order")
    archive = private_root(child(private_root(Path(root)), "archive"))
    cached_epochs, cached_bounds, cached_trillium = {}, {}, {}
    if captures and not reingest:
        cached_epochs, cached_bounds, _, _, cached_trillium, *_ = source_data(root, vote, captures, False, None, archive)
    starts = sorted((utc(entry[0]), epoch) for epoch, entry in cached_bounds.items() if entry[0])
    cached_edges = {}
    for (lo, epoch), (hi, following) in zip(starts, starts[1:]):
        if following == epoch + 1:
            for name, instant in (("first.body", first), ("last.body", end - timedelta(milliseconds=1))):
                if lo <= instant < hi:
                    cached_edges[name] = epoch
    pins = []
    with tempfile.TemporaryDirectory(prefix="epoch-lookup-", dir=archive) as tmp:
        lookups = {}
        selected = []
        for name, instant in (("first.body", first), ("last.body", end - timedelta(milliseconds=1))):
            if name in cached_edges:
                selected.append(cached_edges[name])
                continue
            if on_progress:
                edge = "first" if not selected else "last"
                on_progress(f"Looking up the {edge} epoch in the reporting period")
            url = _epoch_url(capture.BASE, instant)
            raw = _save_get(Path(tmp), lookups, name, url)
            if raw is None:
                raise ValueError("SVT could not resolve the reporting dates; retry or select saved evidence")
            rows = _json(raw)["data"]
            rows = [rows] if isinstance(rows, dict) else rows
            if len(rows) != 1 or type(rows[0].get("epoch")) is not int:
                raise ValueError("SVT returned no unique epoch for the reporting dates")
            if not (utc(rows[0]["startTime"]) <= instant < utc(rows[0]["endTime"]) + timedelta(seconds=1)):
                raise ValueError("Resolved epoch does not contain the requested date")
            selected.append(rows[0]["epoch"])
        start, stop = selected
        if not 0 <= start <= stop < 2**31:
            raise ValueError("Invalid historical epoch range")
        checks = set(verify_epochs)
        if any(type(e) is not int or not start <= e <= stop for e in checks):
            raise ValueError("Select historical commission checks inside the reporting period")
        if reingest:
            for name, _ in captures:
                match = commission_capture.BUNDLE.fullmatch(name)
                if match:
                    low, high = map(int, match.groups())
                    checks.update(range(max(low, start), min(high, stop) + 1))
        cached = {epoch for epoch in range(max(0, start - 1), stop + 1)
                  if (cached_epochs.get(epoch, {}).get("observations") or cached_trillium.get(epoch))
                  and cached_bounds.get(epoch, (None,))[0] and cached_bounds.get(epoch + 1, (None,))[0]}
        pending = set() if verify_epochs and not reingest else set(range(start, stop + 1)) - cached
        # VAT is paid in the preceding epoch. Keep the existing padded initial capture.
        if start in pending and start and start - 1 not in cached:
            pending.add(start - 1)
        if pending and not reingest:
            pending.update(epoch - 1 for epoch in list(pending)
                           if epoch >= 1065 and not cached_epochs.get(epoch - 1, {}).get("observations", {}).get("vat_debit"))
        batches = []
        for _, run in groupby(enumerate(sorted(pending)), key=lambda pair: pair[1] - pair[0]):
            epochs = [epoch for _, epoch in run]
            batches.extend((epochs[i], epochs[min(i + capture.MAX_EPOCHS, len(epochs)) - 1])
                           for i in range(0, len(epochs), capture.MAX_EPOCHS))
        if batches:
            svt.required_key()     # the app never fetches without both keys
        for low, high in batches:
            completed = max(0, low - start)
            total = stop - start + 1
            if on_progress:
                on_progress(f"Reading SVT earnings and network costs for epochs {low}–{high}", completed, total)
            fallback = False
            try:
                financial_pin = capture.capture(archive, low, high, authenticated=True, vote=vote)
            except ValueError:
                # Reissue an independently bounded anonymous GET; the credential never leaves the protected client.
                fallback = True
            if fallback:
                if on_progress:
                    on_progress(f"Trying the public SVT history for epochs {low}–{high}", completed, total)
                try:
                    financial_pin = capture.capture(archive, low, high, authenticated=False, vote=vote)
                except ValueError:
                    financial_pin = None
            if financial_pin:
                pins.append(financial_pin)
            folder = Path(tempfile.mkdtemp(prefix=f"practical-index-{low}-{high}-", dir=archive))
            files = dict(lookups)
            for name in lookups:
                (folder / name).write_bytes((Path(tmp) / name).read_bytes())
            if not financial_pin:
                if on_progress:
                    on_progress("Looking up historical epoch boundaries", completed, total)
                _save_get(folder, files, "epochs.body", capture.urls(low, high, vote=vote)["epochs.body"])
            if include_prices:
                if on_progress:
                    on_progress("Fetching historical SOL prices", completed, total)
                _save_get(folder, files, "prices.body", _prices_url(low, high))
            for epoch in range(max(start, low), high + 1):
                if epoch >= 552:
                    if on_progress:
                        on_progress(f"Checking Trillium rewards for epoch {epoch}", epoch - start, total)
                    _save_get(folder, files, f"trillium-{epoch}.body", _trillium_url(epoch))
            if on_progress:
                on_progress("Saving the historical source records", high - start + 1, total)
            raw = capture._save_receipt(folder, dict(version=1, vote=vote, first_month=first_month,
                                                    last_month=last_month, files=files, public_history_fallback=fallback))
            pins.append((folder.name, digest(raw)))
        for epoch in sorted(checks):
            if on_progress:
                on_progress(f"Verifying epoch {epoch} commissions with Solana RPC and Jito")
            pins.append(commission_capture.capture(archive, epoch, epoch, vote))
    return [list(pin) for pin in pins]


def _trillium(data, vote, epoch, ref):
    rows = [r for r in data if r.get("vote_account_pubkey") == vote and r.get("epoch") == epoch]
    if len(rows) > 1:
        raise ValueError("Duplicate Trillium vote/epoch financial records")
    if not rows:
        return {}
    fields = dict(TRILLIUM_FIELDS)
    fields["vote_cost" if epoch < 1064 else "combined_vote_vat"] = "vote_cost"
    return observations(rows[0], fields, "Trillium", ref, sol=True)


def _read_extra(store, name, pin, vote):
    match = EXTRA.fullmatch(name)
    if not match:
        raise ValueError("Unknown historical evidence type")
    low, high = map(int, match.groups())
    if not 0 <= high - low < capture.MAX_EPOCHS:
        raise ValueError("Invalid supplemental capture range")
    manifest = json.loads(store.file(name, "manifest.json", pin))
    if manifest["version"] != 1 or manifest["vote"] != vote:
        raise ValueError("Supplemental evidence does not match the selected validator")
    first = month_start(manifest["first_month"])
    last = next_month(month_start(manifest["last_month"])) - timedelta(milliseconds=1)
    prices, trillium, boundaries, gaps = {}, {}, None, []
    prices_returned = False
    if manifest.get("public_history_fallback"):
        gaps.append("Authenticated financial history unavailable; the public history endpoint was attempted.")
    for file, record in manifest["files"].items():
        epoch = None
        if file in ("first.body", "last.body"):
            instant = first if file == "first.body" else last
            urls = {_epoch_url(host, instant) for host in (svt.ORIGIN, capture.BASE)}
        elif file == "epochs.body":
            urls = {capture.urls(low, high, vote=vote)["epochs.body"]}
            gaps.append("SVT financial history unavailable; using supported Trillium fields where present.")
        elif file == "prices.body":
            urls = {_prices_url(low, high)}
        else:
            m = re.fullmatch(r"trillium-([0-9]+)\.body", file)
            if not m or not low <= int(m[1]) <= high:
                raise ValueError("Unexpected supplemental source")
            epoch = int(m[1])
            urls = {_trillium_url(epoch)}
        if record["url"] not in urls or record["method"] != "GET":
            raise ValueError("Unexpected supplemental request")
        utc(record["retrieved_utc"])
        ref = f"{name}/{file}"
        if record["http"] != 200:
            gaps.append(f"{file} unavailable (HTTP {record['http']})")
            continue
        raw = store.file(name, file, record["sha256"])
        if len(raw) != record["bytes"] or len(raw) > LIMIT:
            raise ValueError("Invalid supplemental response size")
        store.meta(ref, record)
        try:
            if file == "prices.body":
                payload = gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw
                price_rows = providers._rows(payload, low, high)
                prices_returned = True
                for k, row in price_rows.items():
                    try:
                        stamp = datetime.fromtimestamp(int(row["time"]) / 1000, timezone.utc).isoformat()
                        prices[k] = dict(price=str(valuation.positive(str(row["close"]))), time=stamp, evidence=ref)
                    except (ValueError, OverflowError, TypeError, KeyError, OSError):
                        gaps.append(f"Epoch {k}: invalid historical price withheld ({ref})")
            elif file == "epochs.body":
                payload = gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw
                boundaries = providers._starts(payload, low, high)
            elif epoch is not None:
                trillium[epoch] = _trillium(_json(raw), vote, epoch, ref)
        except (ValueError, KeyError, TypeError, ArithmeticError, EOFError):
            gaps.append(f"Unsupported supplemental financial response withheld ({ref})")
    return low, high, prices, prices_returned, trillium, boundaries, gaps


def source_data(root, vote, captures, public_example, price_bundle, archive):
    root = private_root(Path(root))
    public_store = HistoricalEvidence(root, evidence_files.PUBLIC_ARCHIVE, pins={}) if public_example else None
    if public_example and vote != VOTE:
        raise ValueError("The frozen public example requires the Chorus vote account")
    local = HistoricalEvidence(root, Path(archive) if archive else child(root, "archive"), pins={})
    selections = [(public_store, p) for p in providers.RELEASE] if public_example else []
    # Public archive is optional and separate from user-selected imported evidence.
    selections.extend((local, p) for p in captures)
    epochs, boundaries, revisions, prices, trillium, direct, gaps = {}, {}, [], {}, {}, {}, []
    commissions = []
    if public_example:
        commissions.append((public_store, PUBLIC_COMMISSIONS))
        for epoch in (740, 741, 742, 1102):
            bundle, file = (producer.BLOCKS, "trillium-1102.body") if epoch == 1102 else (REVENUE, f"{epoch}-trillium-0.body")
            rows, ref = producer.Capture(public_store, bundle).get(file, _trillium_url(epoch))
            trillium[epoch] = _trillium(rows, vote, epoch, ref)
    for store, (name, pin) in selections:
        if not isinstance(pin, str) or not capture.DIGEST.fullmatch(pin):
            raise ValueError("Invalid selected manifest digest")
        if capture.BUNDLE_NAME.fullmatch(name):
            starts, _ = providers._bounded(store, name, pin, vote)
            manifest = json.loads(store.file(name, "manifest.json", pin))
            low, high = manifest["first_epoch"], manifest["last_epoch"]
            raw = store.file(name, "history.body", manifest["files"]["history.body"]["sha256"])
            data = providers._rows(raw, low, high)
            for epoch in range(low, high+1):
                ref = name + "/history.body"
                if epoch in epochs and ref != epochs[epoch]["ref"]:
                    revisions.append(dict(epoch=epoch, superseded=epochs[epoch]["ref"], selected=ref,
                                          previous_observations=epochs[epoch]["observations"]))
                row = data.get(epoch, {})
                epochs[epoch] = dict(ref=ref, identity=row.get("validatorId"),
                                     observations=observations(row, SVT_FIELDS, "JPool/SVT", ref))
            for epoch in range(low, high+2):
                boundaries[epoch] = (starts.get(epoch), name + "/epochs.body")
        elif commission_capture.BUNDLE.fullmatch(name) or name.startswith("m09-commissions-"):
            commissions.append((store, (name, pin)))
        else:
            low, high, rates, prices_returned, observations_by_epoch, starts, problems = _read_extra(store, name, pin, vote)
            if prices_returned:
                for epoch in range(low, high+1):
                    prices.pop(epoch, None)
            if starts is not None:
                for epoch, start in starts.items():
                    boundaries[epoch] = (start, name + "/epochs.body")
            trillium.update(observations_by_epoch)
            prices.update(rates)
            gaps.extend(problems)
    periods = {n: (start, boundaries[n+1][0]) for n, (start, _) in boundaries.items()
               if start and boundaries.get(n+1, (None,))[0]}
    claims = {}
    if public_store:
        _, debits, rewards, ref = network_costs.admission(public_store, vote)
        if debits:
            direct.setdefault(1065, {})["vat"] = dict(source="Finalized RPC", field="VATDebit",
                    lamports=-debits[0]["lamports"], payer=vote, payment_epoch=1064, evidence=[ref], status="verified")
        if rewards:
            direct.setdefault(1063, {})["inflation"] = dict(source="Finalized RPC", field="Voting",
                    lamports=rewards[0]["lamports"], beneficiary=vote, evidence=[ref], status="verified")
    for store, (name, pin) in commissions:
        events, issues = commission_capture.load(store, name, pin, periods, vote)
        # A later capture of a whole earned epoch replaces its earlier direct observations,
        # including a corrected capture that no longer supports a credit.
        match = re.fullmatch(r"m0[29]-commissions-(\d+)-(\d+)-[0-9a-f]{8}", name)
        if not match:
            raise ValueError("Invalid commission capture")
        for epoch in range(int(match[1]), int(match[2])+1):
            direct.pop(epoch, None)
            claims.pop(epoch, None)
        for e in events:
            status = e["verification"]
            entitlement = status == "entitlement only"
            if status == "reconciled":
                status = "verified"
            if entitlement:
                status = "verified entitlement; receipt unconfirmed"
            direct.setdefault(e["epoch"], {})[e["stream"]] = dict(
                source="Jito commission entitlement" if entitlement else "Finalized RPC/Jito",
                field=e["stream"], lamports=e["lamports"], evidence=e["evidence"], beneficiary=e["account"],
                settlement_utc=e.get("settlement_utc"), entitlement_only=entitlement, status=status)
            if status == "verified" and e["stream"] == "jito":
                claims[e["epoch"]] = (store, e)
        gaps.extend(f"Epoch {r['epoch']} {r['stream']}: {r['reason']}" for r in issues)
    # Restrict fee evidence to the exact selected commission proofs. Older, superseded
    # transactions and sampled vote fees must never supplement an indexed vote-cost total.
    fee_records = {}
    for store in {s for s,_ in claims.values()}:
        active = {e["reference"]: e for s,e in claims.values() if s is store}
        for tx, ref in network_costs.finalized_transactions(store):
            signature = tx["transaction"]["signatures"][0]
            earned = active.get(signature)
            if earned is None or ref not in earned["evidence"]:
                continue
            execution_epoch = tx["slot"] // commission_capture.SLOTS
            identity = epochs.get(execution_epoch, {}).get("identity")
            fee = network_costs.transaction_charge(tx, vote, identity, {signature: earned.get("instruction")}, ref)
            if fee is not None:
                fee_records[signature] = fee
    for fee in fee_records.values():
        direct.setdefault(fee["epoch"], {}).setdefault("claim_fees", []).append(fee)
    rates = (valuation.import_rates(local, *price_bundle) if price_bundle else
             valuation.benchmark(public_store, "USD") if public_example else valuation.Rates({}, {}, {}))
    evidence = {**(public_store.used if public_store else {}), **local.used}
    return epochs, boundaries, revisions, prices, trillium, direct, gaps, rates, evidence
