import hashlib
import io
import json

import pytest

from validator_ledger import capture
from validator_ledger.providers import KURASH, RELEASE, SVT, VOTE, _history, _periods, _starts, load


class ArchiveReader:
    def __init__(self, path):
        self.path = path
        self.retrievals = {}

    def file(self, bundle, filename, digest):
        data = (self.path / bundle / filename).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        return data

    def meta(self, key, values):
        self.retrievals[key] = values


def test_frozen_month_and_separate_provider_precision(archive):
    reader = ArchiveReader(archive)
    periods, observations, refs = load(reader)
    february = {e for e,(s,t) in periods.items()
                if s < "2025-03-01T00:00:00+00:00" and t > "2025-02-01T00:00:00+00:00"}
    assert february == set(range(735, 750))
    for e in february:
        assert periods[e][1] == periods[e+1][0]
        assert all(reader.retrievals[k]["method"] == "GET" for k in refs[e])
    by_field = {(r["epoch"], r["vote"], r["source"], r["stream"]): r for r in observations}
    assert len(by_field) == len(observations)
    for epoch in february:
        assert all(by_field[epoch, VOTE, "SVT JSON", stream]["lamports"] is not None
                   for stream in ("inflation", "jito", "leader"))
    svt = by_field[740, VOTE, "SVT JSON", "leader"]
    rounded = by_field[740, VOTE, "SVT CSV", "leader"]
    assert (svt["value"], svt["lamports"]) == ("57694501334", 57_694_501_334)
    assert (svt["assigned"], svt["produced"], svt["commission_bps"]) == (904, 900, 800)
    assert len(svt["evidence"]) == 2 and f"{SVT}/full.body" in svt["evidence"]
    assert svt["source_family"] == rounded["source_family"] == "JPool/SVT"
    assert (rounded["value"], rounded["lamports"]) == ("57.69", 57_690_000_000)
    assert by_field[740, KURASH, "SVT JSON", "leader"]["lamports"] == 241_937_954
    assert by_field[1102, VOTE, "SVT CSV", "leader"]["value"] == "9.43"
    assert max(r["epoch"] for r in observations) == 1102
    assert min(r["epoch"] for r in observations) == 323
    assert load(reader, RELEASE[0]) == (periods, observations, refs)


def test_changed_dated_identity_and_commission_stay_attached_to_epoch():
    rows = [dict(epoch=800+i, voteId=VOTE, validatorId=identity, fee=rate,
                 feeBps=rate*100, commissionReward="9007199254740993")
            for i, (identity, rate) in enumerate([(VOTE, 8), (KURASH, 5)])]
    fields = list(_history(json.dumps({"data": rows}), "synthetic", VOTE, 800, 801))
    assert [(r["epoch"], r["identity"], r["commission_bps"], r["lamports"])
            for r in fields if r["stream"] == "inflation"] == [
        (800, VOTE, 800, 9_007_199_254_740_993), (801, KURASH, 500, 9_007_199_254_740_993)]
    assert all(r["lamports"] is None for r in fields if r["stream"] == "jito")
    rows[0]["voteId"] = KURASH
    with pytest.raises(ValueError, match="Unexpected vote"):
        list(_history(json.dumps({"data": rows}), "synthetic", VOTE, 800, 801))


def test_missing_next_start_does_not_guess_from_last_block():
    rows = [dict(epoch=800+i, firstSlot=10*i, firstBlock=10*i, lastSlot=10*i+9,
                 startTime=f"2025-02-0{i+1}T00:00:00Z", endTime=f"2025-02-0{i+2}T00:00:00Z")
            for i in [0, 2, 3]]
    starts = _starts(json.dumps({"data": rows}), 800, 802)
    periods, refs = _periods({"synthetic": starts})
    assert not refs.conflicts
    assert periods == {
        802: ("2025-02-03T00:00:00+00:00", "2025-02-04T00:00:00+00:00")}


def test_bounded_capture_replays_exact_bytes_and_rejects_modified_request(archive, tmp_path, monkeypatch):
    bundle, pin = RELEASE[0]
    reader = ArchiveReader(archive)
    original = json.loads(reader.file(bundle, "manifest.json", pin))
    bodies = {r["url"]: reader.file(bundle, name, r["sha256"]) for name, r in original["files"].items()}
    urls_read = []

    class Response(io.BytesIO):
        status = 200

    class Opener:
        def open(self, request, timeout):
            assert request.get_method() == "GET" and not request.has_header("Authorization")
            urls_read.append(request.full_url)
            return Response(bodies[request.full_url])

    monkeypatch.setattr(capture, "build_opener", lambda *args: Opener())
    fresh, digest = capture.capture(tmp_path, 717, 768)
    assert set(urls_read) == bodies.keys() and len(urls_read) == 2
    assert capture.BUNDLE_NAME.fullmatch(fresh)
    manifest = json.loads(ArchiveReader(tmp_path).file(fresh, "manifest.json", digest))
    assert all((tmp_path / fresh / name).read_bytes() == bodies[r["url"]]
               for name, r in manifest["files"].items())

    class Combined(ArchiveReader):
        def file(self, bundle_name, name, pin):
            return ArchiveReader(tmp_path if bundle_name == fresh else archive).file(bundle_name, name, pin)

    _, obs, _ = load(Combined(archive), (fresh, digest))
    item, = (r for r in obs if r["epoch"] == 740 and r["vote"] == VOTE and
             r["source"] == "SVT JSON" and r["stream"] == "leader")
    assert len(item["evidence"]) == 3
    manifest["files"]["history.body"]["url"] = "https://example.invalid/unrelated"
    revised = json.dumps(manifest).encode()
    (tmp_path / fresh / "manifest.json").write_bytes(revised)
    with pytest.raises(ValueError, match="Unexpected public GET"):
        load(Combined(archive), (fresh, hashlib.sha256(revised).hexdigest()))
    with pytest.raises(ValueError, match="Invalid public bundle"):
        load(reader, ("../unrelated", digest))
    with pytest.raises(ValueError, match="at most"):
        capture.capture(tmp_path, 0, capture.MAX_EPOCHS)


def test_recapture_preserves_only_disputed_values_and_excludes_both_boundary_neighbors(archive):
    reader = ArchiveReader(archive)
    anchor, pin = RELEASE[0]
    original = json.loads(reader.file(anchor, "manifest.json", pin))
    bundle = "m02-svt-740-740-revision"
    targets = capture.urls(740, 740)
    files = {}
    receipt = {"version":1, "first_epoch":740, "last_epoch":740, "files":{}}
    for name in targets:
        r = original["files"][name]
        rows = json.loads(reader.file(anchor, name, r["sha256"]))["data"]
        rows = [v for v in rows if v["epoch"] in ([740] if name == "history.body" else [740, 741])]
        if name == "history.body":
            rows[0].update(votingReward="57694501340", fee=9, feeBps=900)
        else:
            rows[0]["startTime"] = "2025-02-10T07:27:44.000Z"
        data = json.dumps({"data": rows}).encode()
        files[name] = data
        receipt["files"][name] = dict(r, url=targets[name], bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    files["manifest.json"] = json.dumps(receipt).encode()

    class Combined(ArchiveReader):
        def file(self, b, name, digest):
            if b != bundle:
                return super().file(b, name, digest)
            assert hashlib.sha256(files[name]).hexdigest() == digest
            return files[name]

    periods, obs, refs = load(Combined(archive), (bundle, hashlib.sha256(files["manifest.json"]).hexdigest()))
    assert set(refs.conflicts) == {739, 740} and 739 not in periods and 740 not in periods
    assert periods[741][0] == "2025-02-12T06:59:08+00:00"
    assert refs.conflicts[739] == [
        {"interval": ("2025-02-08T07:51:02+00:00", "2025-02-10T07:27:43+00:00"),
         "evidence":[f"{anchor}/epochs.body"]},
        {"interval": (None, "2025-02-10T07:27:44+00:00"), "evidence":[f"{bundle}/epochs.body"]},
    ]
    selected = [r for r in obs if r["vote"] == VOTE and r["epoch"] == 740 and r["source"].startswith("SVT JSON")]
    leaders = [r for r in selected if r["stream"] == "leader"]
    assert [(r["lamports"], r["source"]) for r in leaders] == [
        (57_694_501_334, "SVT JSON"), (57_694_501_340, "SVT JSON revision " + bundle)]
    assert all(r["revision_conflict"] and r["source_family"] == "JPool/SVT" for r in leaders)
    assert len(selected) == 5
    inflation, = (r for r in selected if r["stream"] == "inflation")
    assert inflation["lamports"] == 27_537_780_126 and len(inflation["evidence"]) == 3
    assert "revision_conflict" not in inflation and inflation["commission_bps"] is None
    assert [a["value"] for a in inflation["metadata_conflicts"]["commission_bps"]] == [800, 900]


def test_interrupted_second_get_preserves_first_body_and_receipt(tmp_path, monkeypatch):
    class Response(io.BytesIO):
        status = 200

    class Interrupted(Response):
        def read(self, size):
            raise TimeoutError("interrupted read")

    body = b'{"data":[]}'
    replies = iter([Response(body), Interrupted()])

    class Opener:
        def open(self, request, timeout):
            return next(replies)

    monkeypatch.setattr(capture, "build_opener", lambda *args: Opener())
    with pytest.raises(ValueError, match="Incomplete public GET"):
        capture.capture(tmp_path, 740, 740)
    folder, = tmp_path.iterdir()
    files = json.loads((folder / "manifest.json").read_bytes())["files"]
    assert files["history.body"]["http"] == 200 and files["epochs.body"]["http"] is None
    assert files["history.body"]["sha256"] == hashlib.sha256(body).hexdigest()
    assert (folder / "history.body").read_bytes() == body


def test_m09_screen_every_response_before_archiving(tmp_path, monkeypatch):
    class Response(io.BytesIO):
        status = 200
    class Transport:
        def open(self, request, timeout):
            return Response(b'{"password":' + b'"synthetic-admission-control"}')
    monkeypatch.setattr(capture, "build_opener", lambda *args: Transport())
    with pytest.raises(ValueError):
        capture.capture(tmp_path, 820, 820)
    assert not list(tmp_path.iterdir())
