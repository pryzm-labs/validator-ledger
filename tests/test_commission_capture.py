import gzip
from hashlib import sha256
import json

import pytest

from validator_ledger import commission_capture as commissions

BUNDLE = "m02-commissions-735-735-25dba7ff"
PIN = "8d5e599b284f938d295d45288db901b4dfb6058043b65d5a04f51a0a188ec7ed"
PERIOD = {735: ("2025-01-31T08:09:51+00:00", "2025-02-02T08:24:27+00:00")}


class Bodies:
    def __init__(self, path):
        directory = path / BUNDLE
        self.bodies = {f.name: f.read_bytes() for f in directory.iterdir()}
        self.records = [json.loads(line) for line in self.bodies["manifest.jsonl"].splitlines()]
        self.used = {}

    def file(self, bundle, filename, digest):
        assert bundle == BUNDLE
        data = self.bodies[filename]
        if sha256(data).hexdigest() != digest:
            raise ValueError("Body hash mismatch")
        self.used[f"{bundle}/{filename}"] = {"sha256": digest}
        return data

    def meta(self, name, record):
        self.used[name].update(record)

    def revise(self, name, reply):
        record, = (r for r in self.records if r["name"] == "735-" + name)
        data = json.dumps(reply).encode()
        record.update(sha256=sha256(data).hexdigest(), bytes=len(data))
        self.bodies[record["file"]] = data

    def revised_pin(self):
        manifest = b"".join(json.dumps(r).encode() + b"\n" for r in self.records)
        self.bodies["manifest.jsonl"] = manifest
        return sha256(manifest).hexdigest()


def test_additional_epoch_actual_receipts(archive):
    store = Bodies(archive)
    events, errors = commissions.load(store, BUNDLE, PIN, PERIOD)
    assert not errors
    # Derived independently from the adjacent vote balances and signed claim transfer.
    assert [(e["stream"], e["lamports"], e["received_utc"]) for e in events] == [
        ("inflation", 25907293255, "2025-02-02T08:24:27+00:00"),
        ("jito", 67781258166, "2025-02-03T08:20:46+00:00")]
    for e in events:
        assert e["verification"] == "reconciled" and len(e["evidence"]) >= 4
        assert set(e["evidence"]).issubset(store.used)
        assert (e["earned_start"], e["earned_end"]) == PERIOD[735]


def test_consistent_inflation_survives_unsupported_jito_receipt(archive):
    store = Bodies(archive)
    store.revise("claim-1", {"error": {"code": -32015}})
    # A full bounded search in this fixture has only one candidate.
    record, = (r for r in store.records if r["name"] == "735-claim-history")
    raw = store.bodies[record["file"]]
    history = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    history["result"] = [min(history["result"], key=lambda h: h["slot"])]
    store.revise("claim-history", history)
    events, errors = commissions.load(store, BUNDLE, store.revised_pin(), PERIOD)
    inflation, jito = events
    assert inflation["verification"] == "reconciled" and inflation["lamports"] == 25907293255
    assert jito["verification"] == "entitlement only" and jito["lamports"] == 67781258166
    assert jito["received_utc"] is None and jito["settlement_slot"] is None
    assert len(errors) == 1 and errors[0]["stream"] == "jito" and "Unsupported transaction version" in errors[0]["reason"]


def test_jito_survives_missing_vote_history(archive):
    store = Bodies(archive)
    store.revise("boundary-history", {"result": []})
    store.records[:] = [r for r in store.records if r["name"] not in ("735-before", "735-after")]
    events, errors = commissions.load(store, BUNDLE, store.revised_pin(), PERIOD)
    assert len(events) == 1 and (events[0]["stream"], events[0]["lamports"]) == ("jito", 67781258166)
    assert len(errors) == 1 and errors[0]["stream"] == "inflation" and "vote history" in errors[0]["reason"]


def test_missing_dated_period(archive):
    events, errors = commissions.load(Bodies(archive), BUNDLE, PIN, {})
    assert len(errors) == 2 and all("epoch boundaries" in e["reason"] for e in errors)
    assert all(e["earned_start"] is None and e["earned_end"] is None for e in events)
    assert [(e["stream"], e["received_utc"]) for e in events] == [
        ("inflation", "2025-02-02T08:24:27+00:00"), ("jito", "2025-02-03T08:20:46+00:00")]


@pytest.mark.parametrize("mutate", ["response", "address", "filename", "extra"])
def test_failed_capture_integrity_stops_replay(archive, mutate):
    store = Bodies(archive)
    if mutate == "response":
        store.bodies["735-before-0.body"] += b"x"
    elif mutate == "address":
        store.records[0]["request"]["params"][0] = ["different account"]
    elif mutate == "filename":
        store.records[0]["file"] = "../outside"
    else:
        store.records.append({**store.records[0], "name": "unexpected"})
    with pytest.raises(commissions.InvalidArchive):
        commissions.load(store, BUNDLE, store.revised_pin(), PERIOD)


def test_refuse_unbounded_capture_before_touching_archive():
    for first, last in ((-1, 0), (742, 741), (1, 33)):
        with pytest.raises(ValueError, match="consecutive"):
            commissions.capture(None, first, last)
