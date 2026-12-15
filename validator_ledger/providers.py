"""Dated secondary observations for the unrelated public validator controls."""
import csv
import io
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext

from .onchain import VOTE, require
from validator_ledger.capture import BUNDLE_NAME, DIGEST, urls
from validator_ledger.claims import public_key
from .evidence import admission
from .capture_selection import active_sources, pins

SVT = "jpool-svt-20261202"
MANIFEST = "a7327489075b42e0933f28b6b8eefc31ebe036a780bce51ea78fb2dd01f013a7"
KURASH = "6ZDsQFqdBNmcLho9KLv4M3ggzHxAh8G1EdR6DCjajPvK"
RELEASE = (
    ("m02-svt-717-768-bd14762r", "966e09a00bc76dc91fb52217bbdd15640d9614f7a0766a7b72cf0b614f1a9db2"),
    ("m02-svt-1060-1102-88okegum", "8b5e061293b6a810963bf52b262dc427c11e8774894675d7f7c0a90b4080e366"),
)
EXPORTS = (
    (739, 743, "2025-02-09", "2025-02-18", "577358c19ae7a1149037f450e2c4197c99f07a5aa68ae3d96d577d4a99f4de7a"),
    (1074, 1102, "2026-11-02", "2026-12-02", "203fe91724e5561276fbb9c5b19aaec4b54755ce0e1ee5edc4f5598739ee7a77"),
)
SVT_FIELDS = {"inflation": "commissionReward", "jito": "jitoReward", "leader": "votingReward",
              "voting compensation": "votingCompensation"}
CSV_FIELDS = {"inflation": "Comm.", "jito": "MEV", "leader": "Rewards", "voting compensation": "Comp."}
TRILLIUM_FIELDS = {"inflation": "validator_inflation_reward", "jito": "mev_to_validator",
                   "voting compensation": "sfdp_vote_compensation"}


def _lamports(value, sol):
    native = str(value)
    if not sol:
        require(re.fullmatch(r"[0-9]{1,20}", native), "Expected integer provider lamports")
        amount = int(native)
    else:
        try:
            number = Decimal(native.replace(",", ""))
        except InvalidOperation as exc:
            raise ValueError("Invalid provider SOL amount") from exc
        require(number.is_finite() and 0 <= number < 2**35, "Invalid provider SOL amount")
        with localcontext() as context:
            context.prec = max(28, len(number.as_tuple().digits))
            units = number.scaleb(9)
        require((number == 0 or number >= Decimal("0.000000001")) and units == int(units),
                "Fractional provider lamport")
        amount = int(units)
    require(amount < 2**64, "Provider amount exceeds u64")
    return amount


def _observations(row, fields, context, evidence, *, sol):
    for stream, field in fields.items():
        value = row.get(field)
        amount = None
        if value is not None and value not in ("", "-", "—"):
            amount = _lamports(value, sol)
        yield dict(**context, stream=stream, field=field, evidence=[evidence],
                   value="" if value is None else str(value), lamports=amount)


def trillium_observations(row, evidence):
    """The producer reader resolves this exact row by epoch and vote in the pinned GET."""
    context = dict(epoch=row["epoch"], vote=row["vote_account_pubkey"], identity=row["identity_pubkey"],
                   commission=str(row["commission"]), mev_commission_bps=row["mev_commission"],
                   assigned=row["leader_slots"], produced=row["blocks_produced"],
                   source="Trillium", source_family="Trillium")
    return _observations(row, TRILLIUM_FIELDS, context, evidence, sol=True)


def _rows(raw, first, last):
    data = json.loads(raw, parse_float=Decimal)
    require(isinstance(data, dict) and isinstance(data.get("data"), list), "Invalid SVT data envelope")
    rows = {}
    for r in data["data"]:
        epoch = r.get("epoch")
        require(type(epoch) is int and first <= epoch <= last and epoch not in rows,
                "Duplicate or out-of-range SVT epoch")
        rows[epoch] = r
    return rows


def _history(raw, ref, vote, first, last):
    for epoch, row in _rows(raw, first, last).items():
        require(row.get("voteId") == vote and
                re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", row.get("validatorId") or ""),
                "Unexpected vote or identity in SVT history")
        public_key(row["validatorId"])
        for field in ("votingFee", "vatDebit", "votingRewardShared"):
            if row.get(field) is not None:
                _lamports(row[field], sol=False)
        assigned, produced = row.get("leaderSlotsTotal"), row.get("leaderSlotsDone")
        require(all(v is None or type(v) is int and v >= 0 for v in (assigned, produced)),
                "Invalid SVT production count")
        context = dict(epoch=epoch, vote=vote, identity=row["validatorId"], assigned=assigned,
                       produced=produced, commission=str(row["fee"]) if row.get("fee") is not None else None,
                       commission_bps=row.get("feeBps"), applied_commission_bps=row.get("appliedCommissionBps"),
                       mev_commission_bps=row.get("mevCommission"), source="SVT JSON", source_family="JPool/SVT")
        yield from _observations(row, SVT_FIELDS, context, ref, sol=False)


def _csv(store):
    for first, last, start, end, digest in EXPORTS:
        filename = f"Bitwise Onchain Solutions 02_{first}-{last}.csv"
        ref = f"{SVT}/{filename}"
        body = store.file(SVT, filename, digest)
        store.meta(ref, dict(method="browser export", url=f"https://app.jpool.one/validators/{VOTE}/reports",
                             start=start, end=end, price="epoch prices", columns="default", vote=VOTE))
        rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""), delimiter=";"))
        require(rows and rows[-1]["Epoch"] == "Total" and
                [int(r["Epoch"]) for r in rows[:-1]] == list(range(last, first - 1, -1)),
                "Incomplete SVT export")
        for r in rows[:-1]:
            context = dict(epoch=int(r["Epoch"]), vote=VOTE, assigned=int(r["Slots"].replace(",", "")),
                           source="SVT CSV", source_family="JPool/SVT")
            yield from _observations(r, CSV_FIELDS, context, ref, sol=True)


def _timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(dt.tzinfo is not None, "Undated timezone on archived timestamp")
    return dt.astimezone(timezone.utc).isoformat()


def _starts(raw, first, last):
    rows = _rows(raw, first, last + 1)
    starts = {}
    for epoch, row in rows.items():
        # A missing boundary leaves its adjacent periods unresolved.
        if row.get("firstBlock") is not None and row.get("startTime"):
            require(row["firstSlot"] <= row["firstBlock"] <= row["lastSlot"],
                    "Invalid first block for provider epoch")
            starts[epoch] = _timestamp(row["startTime"])
    for epoch in starts:
        if epoch + 1 in starts:
            require(starts[epoch] < starts[epoch + 1] and
                    rows[epoch]["lastSlot"] + 1 == rows[epoch + 1]["firstSlot"],
                    "Discontinuous provider epoch boundary")
    return starts


def decode_capture(bodies, bundle, first, last, vote=VOTE):
    starts = _starts(bodies["epochs.body"], first, last)
    history = list(_history(bodies["history.body"], f"{bundle}/history.body", vote, first, last))
    return starts, history


@admission()
def _bounded(store, bundle, pin, vote=VOTE, authenticated=None):
    require(BUNDLE_NAME.fullmatch(bundle) and DIGEST.fullmatch(pin), "Invalid public bundle or SHA-256")
    receipt = json.loads(store.file(bundle, "manifest.json", pin))
    require(set(receipt) == {"version", "files", "first_epoch", "last_epoch"} and receipt["version"] in (1, 2),
            "Invalid bounded capture manifest")
    if authenticated is not None:
        require((receipt["version"] == 2) == authenticated, "Capture manifest belongs to a different SVT endpoint")
    first, last = receipt["first_epoch"], receipt["last_epoch"]
    expected = urls(first, last, authenticated=receipt["version"] == 2, vote=vote)
    require(bundle.startswith(f"m02-svt-{first}-{last}-") and set(expected) == set(receipt["files"]),
            "Unexpected bounded capture files")
    bodies = {}
    for name, url in expected.items():
        r = receipt["files"][name]
        require(set(r) == {"url", "method", "http", "retrieved_utc", "bytes", "sha256"} and
                r["url"] == url and r["method"] == "GET" and r["http"] == 200 and
                type(r["bytes"]) is int and 0 <= r["bytes"] <= 2_000_000 and DIGEST.fullmatch(r["sha256"]),
                "Unexpected public GET receipt")
        _timestamp(r["retrieved_utc"])
        body = store.file(bundle, name, r["sha256"])
        require(len(body) == r["bytes"], "Incomplete public GET")
        store.meta(f"{bundle}/{name}", r)
        bodies[name] = body
    starts, history = decode_capture(bodies, bundle, first, last, vote)
    if hasattr(store, "slot_times"):
        for row in json.loads(bodies["epochs.body"])["data"]:
            if row["epoch"] in starts:
                store.slot_times.observe(row["firstBlock"], starts[row["epoch"]], f"{bundle}/epochs.body")
    if hasattr(store, "capture_coverage") and (bundle, pin) in store.capture_sets.get("svt", ()):
        store.capture_coverage[bundle] = {
            "requested_epochs": [first, last], "boundary_starts": sorted(starts),
            "observed": sorted([r["epoch"], r["stream"]] for r in history if r["lamports"] is not None)}
    return starts, history


class BoundaryRefs(dict):
    """Keep the original interval alternatives for periods withheld from allocation."""
    def __init__(self):
        super().__init__()
        self.conflicts = {}
        self.revisions = {}


def _periods(captures, replacements=None):
    periods, refs = {}, BoundaryRefs()
    epochs = {e for starts in captures.values() for e in starts if e + 1 in starts}
    for e in sorted(epochs):
        intervals = defaultdict(list)
        for ref, starts in captures.items():
            span = (starts.get(e), starts.get(e + 1))
            if span != (None, None):
                intervals[span].append(ref)
        def boundary(position):
            values = [(ref.split("/")[0], span[position]) for span, group in intervals.items()
                      for ref in group if span[position] is not None]
            active = active_sources((name for name, _ in values), replacements or {})
            if len({v for _, v in values}) > 1 and any(name not in active for name, _ in values):
                refs.revisions.setdefault(e, {})[("start", "end")[position]] = [
                    dict(bundle=name, value=v, status="active" if name in active else "superseded")
                    for name, v in values]
            return {v for name, v in values if name in active}
        first, last = boundary(0), boundary(1)
        refs[e] = sorted(ref for group in intervals.values() for ref in group)
        if len(first) == len(last) == 1 and min(first) < min(last):
            periods[e] = (first.pop(), last.pop())
        else:
            # Keep each captured pair intact. A partial neighboring capture
            # can still dispute the first or next start in a complete one.
            refs.conflicts[e] = [dict(interval=span, evidence=group) for span, group in intervals.items()]
    return periods, refs


def _history_revisions(observations, replacements=None, reconcile=False):
    fields = defaultdict(list)
    for row in observations:
        fields[row["vote"], row["epoch"], row["field"]].append(row)
    for rows in fields.values():
        by_amount = defaultdict(list)
        for row in rows:
            by_amount[row["lamports"]].append(row)
        active = active_sources((r["evidence"][0].split("/")[0] for r in rows if r["lamports"] is not None),
                                replacements or {})
        live_values = {r["lamports"] for r in rows if r["evidence"][0].split("/")[0] in active}
        groups = list(by_amount.values())
        if reconcile:
            groups.sort(key=lambda group: group[0]["lamports"] not in live_values)
        for index, group in enumerate(groups):
            merged = dict(group[0])
            merged["evidence"] = [ref for r in group for ref in r["evidence"]]
            for key in ("identity", "assigned", "produced", "commission", "commission_bps",
                        "applied_commission_bps", "mev_commission_bps", "value"):
                alternatives = defaultdict(list)
                for r in group:
                    alternatives[r[key]].extend(r["evidence"])
                if len(alternatives) <= 1:
                    continue
                choices = active_sources((ref.split("/")[0] for value, refs in alternatives.items()
                                          for ref in refs if value is not None), replacements or {})
                live = {value for value, refs in alternatives.items() if any(
                    ref.split("/")[0] in choices for ref in refs)}
                merged[key] = live.pop() if reconcile and len(live) == 1 else None
                details = []
                for value, refs in alternatives.items():
                    entry = dict(value=value, evidence=refs)
                    if replacements:
                        entry["status"] = ("superseded" if not any(ref.split("/")[0] in choices for ref in refs) else
                                           "active" if merged[key] is not None else "conflicting; withheld")
                    details.append(entry)
                merged.setdefault("metadata_conflicts", {})[key] = details
            if len(by_amount) > 1:
                merged["revision_conflict"] = True
                if reconcile:
                    if merged["lamports"] is None:
                        merged["selection_status"] = "missing observation"
                    elif merged["lamports"] not in live_values:
                        merged["selection_status"] = "superseded"
                    elif len(live_values) > 1:
                        merged["selection_status"] = "conflicting; withheld"
                    else:
                        merged["selection_status"] = "active"
                        merged["revision_conflict"] = False
                if index:
                    bundle = merged["evidence"][0].split("/")[0]
                    merged["source"] = f"SVT JSON revision {bundle}"
            yield merged


def load(store, extra=None, extra_vote=VOTE, replacements=None):
    selected = pins(extra)
    if set(selected).intersection(RELEASE) and extra_vote != VOTE:
        raise ValueError("The selected SVT release capture belongs to the public Chorus vote")
    records = {r["name"]: r for r in map(json.loads, store.file(SVT, "manifest.jsonl", MANIFEST).splitlines())}
    observations = []
    for name, vote, first, last in (("full", VOTE, 0, 1102), ("control", KURASH, 740, 740)):
        r = records[name]
        filename = name + ".body"
        ref = f"{SVT}/{filename}"
        body = store.file(SVT, filename, r["sha256"])
        require(len(body) == r["bytes"] and r["status"] == "200" and r["code"] == 0,
                "Incomplete frozen history")
        store.meta(ref, r)
        observations.extend(_history(body, ref, vote, first, last))
    boundaries = {}
    bundles = list(RELEASE)
    bundles.extend(pair for pair in selected if pair not in RELEASE)
    for bundle, pin in bundles:
        starts, history = _bounded(store, bundle, pin, VOTE if (bundle, pin) in RELEASE else extra_vote)
        boundaries[f"{bundle}/epochs.body"] = starts
        observations.extend(history)
    periods, refs = _periods(boundaries, replacements)
    return periods, [*_history_revisions(observations, replacements, reconcile=bool(selected)), *_csv(store)], refs
