"""Financial controls with expected units derived independently from source measurements."""
from decimal import Decimal
from datetime import datetime, timezone
import hashlib
import json

import pytest

from validator_ledger import capture, practical_revenue as practical
from validator_ledger.practical_revenue_sources import VOTE
from validator_ledger.valuation import Rates


def test_frozen_february_earned_controls(tmp_path, archive):
    # Independent records: February verified commissions total 1,036,021,703,184.
    # SVT producer subtotal and vote-fee subtotal are separate source fields.
    report = practical.revenue_report(tmp_path, VOTE, "2025-02", "2025-03", public_example=True)
    feb, march = report["months"]
    assert feb["complete_calendar"] and march["complete_calendar"]
    assert feb["streams"]["inflation"] + feb["streams"]["jito"] == 1_036_021_703_184
    assert feb["streams"]["leader"] == 702_275_850_965
    assert feb["gross_lamports"] == 1_738_297_554_149
    assert feb["network_cost_lamports"] == 30_289_611_499
    assert feb["net_lamports"] == 1_708_007_942_650
    assert Decimal(feb["net_usd"]).quantize(Decimal(".01")) == Decimal("316252.57")
    assert set(feb["missing"]) >= {"shared", "claim_cost"}
    assert report["years"][0]["net_lamports"] == feb["net_lamports"] + march["net_lamports"]
    monthly, = [c for c in report["comparisons"] if c.get("month") == "2025-02" and c["stream"] == "leader"]
    assert monthly["epochs"] == [740, 741, 742] and not monthly["complete_comparison"]
    assert monthly["absolute_lamports"] == 18_023_121_564
    assert Decimal(monthly["pct_of_comparison"]) > 10 and monthly["warning"]
    records = [e for e in report["epochs"] if 735 <= e["epoch"] <= 749]
    assert all(e["stream_evidence"]["inflation"]["status"] == "verified" for e in records)
    charges = [fee for e in report["epochs"] for fee in e["claim_fees"]]
    assert charges and all(fee["operator_cost_lamports"] is None for fee in charges)
    assert all(e["streams"]["claim_cost"] is None for e in records)
    json.dumps(report)


def observation(n):
    return dict(lamports=n, source="synthetic", field="test", status="provider-reported", evidence=["synthetic"])


def test_cutover_both_costs_attribution_and_proration(tmp_path, monkeypatch):
    # 1064 pays the next ticket, so the 11-unit legacy vote cost and the previously
    # paid ticket are both expensed in 1065. Half of each interval falls in each month.
    data = {1064: dict(ref="r1", observations={"vat_debit": observation(9)}),
            1065: dict(ref="r2", observations={k:observation(v) for k,v in
                       dict(inflation=40, leader=30, jito=20, subsidy=10, shared=6, vote_cost=11, vat_debit=800).items()})}
    boundaries = {1065: ("2025-01-31T12:00:00Z", "f"), 1066: ("2025-02-01T12:00:00Z","f")}
    rates = Rates({"2025-01-31":Decimal("100"),"2025-02-01":Decimal("200")}, {}, {"sol_usd": "synthetic"})
    monkeypatch.setattr(practical, "source_data", lambda *args: (data,boundaries,[],{}, {},{},[],rates,{}))
    report = practical.revenue_report(tmp_path, VOTE, "2025-01", "2025-02")
    jan, feb = report["months"]
    # Independent integer split: 11 -> 6/5. Ticket 9 -> 5/4. Net 47-11=36, 47-9=38.
    assert (jan["gross_lamports"], jan["network_cost_lamports"], jan["net_lamports"]) == (47, 11, 36)
    assert (feb["gross_lamports"], feb["network_cost_lamports"], feb["net_lamports"]) == (47, 9, 38)
    assert Decimal(jan["net_usd"]) == Decimal("0.0000036")
    assert Decimal(feb["net_usd"]) == Decimal("0.0000076")
    assert jan["epochs"] == [1065] and not jan["complete_calendar"]
    covered = practical.revenue_report(tmp_path, VOTE, "2025-01", "2025-02",
                                       cost_responsibility={"1065":{"vote_cost":"third party", "vat":"unknown"}})
    a, b = covered["months"]
    assert a["streams"]["vote_cost"] == b["streams"]["vote_cost"] == 0
    assert a["streams"]["vat"] is None and a["net_lamports"] == 47 and "vat" in a["missing"]
    del rates.prices["2025-02-01"]
    no_price = practical.revenue_report(tmp_path, VOTE, "2025-02", "2025-02")["months"][0]
    assert no_price["net_lamports"] == 38 and no_price["net_usd"] is None
    assert "historical SOL/USD" in no_price["missing"]


def synthetic_capture(archive, suffix, row):
    first, last = 800, 800
    name = f"m02-svt-{first}-{last}-{suffix}"
    folder = archive / name
    folder.mkdir(parents=True)
    manifest = dict(version=1, first_epoch=first,last_epoch=last,files={})
    starts = [{"epoch":e, "firstSlot":e*432000, "lastSlot":(e+1)*432000-1, "firstBlock":e*432000,
               "startTime":f"2025-0{e-798}-01T00:00:00Z"} for e in (800,801)]
    history = [dict(epoch=800,voteId=VOTE,validatorId=VOTE,**row)] if row is not None else []
    for file, url in capture.urls(first,last,vote=VOTE).items():
        body = json.dumps({"data": history if file == "history.body" else starts}).encode()
        (folder/file).write_bytes(body)
        manifest["files"][file] = dict(method="GET",http=200,retrieved_utc="2025-04-01T00:00:00Z",url=url,
                                       bytes=len(body),sha256=hashlib.sha256(body).hexdigest())
    record = json.dumps(manifest).encode()
    (folder/"manifest.json").write_bytes(record)
    return name, hashlib.sha256(record).hexdigest()


def test_revision_whole_record_and_empty_correction(tmp_path):
    archive = tmp_path / "archive"
    first = synthetic_capture(archive,"11111111",dict(commissionReward="100",jitoReward="400",votingFee="3"))
    next_pin = synthetic_capture(archive,"22222222",dict(commissionReward="66",votingFee="7"))
    blank = synthetic_capture(archive,"33333333",None)
    def report(*pins):
        return practical.revenue_report(tmp_path,VOTE,"2025-02","2025-02",captures=pins)
    revised = report(first,next_pin, next_pin)
    month, = revised["months"]
    assert month["gross_lamports"] == 66 and month["net_lamports"] == 59
    assert month["streams"]["jito"] is None and "jito" in month["missing"]
    assert revised["revisions"][0]["previous_observations"]["jito"]["lamports"] == 400
    assert report(first,next_pin,blank)["months"][0]["gross_lamports"] is None
    altered = archive / next_pin[0] / "history.body"
    altered.write_bytes(b'{"data":[]}')
    with pytest.raises(ValueError,match="digest mismatch"):
        report(first,next_pin)


def test_targets_epoch_prices_and_zero_denominator_thresholds(tmp_path, monkeypatch):
    fees = [dict(instant="2025-02-01T08:00:00Z", operator_cost_lamports=17, lamports=17, evidence=["tx"])]
    def inputs(*args):
        return ({800:dict(observations={"inflation":observation(100_000_000_000)},ref="S")}, {
            800:("2025-01-31T12:00:00Z","S"),801:("2025-02-01T12:00:00Z","S")}, [],
            {800:dict(price="10",time="2025-02-01T00:00:00Z")},
            {800:dict(inflation=dict(observation(0),source="comparison"))},{800:dict(claim_fees=fees)},[],
            Rates({}, {}, {}),{})
    monkeypatch.setattr(practical, "source_data", inputs)
    r = practical.revenue_report(tmp_path,VOTE,"2025-01","2025-02")
    a,b = r["months"]
    assert a["streams"]["claim_cost"] == 0 and b["streams"]["claim_cost"] == 17
    assert Decimal(b["net_usd"]) == Decimal("499.99999983")
    c, = [c for c in r["comparisons"] if c.get("month") == "2025-01"]
    assert c["difference_usd"] == "500" and c["pct_of_comparison"] is None and c["warning"]


def test_supplement_when_primary_unavailable_with_partial_daily_prices(tmp_path, monkeypatch):
    from validator_ledger import practical_revenue_sources as sources
    monkeypatch.setattr(sources.svt, "credential", lambda *a: "stand-in")
    def unavailable(*a, **kw):
        raise ValueError("Unavailable history")
    monkeypatch.setattr(capture, "capture", unavailable)
    calls = []
    rewards = "28"
    rewards_unavailable = False
    def get(url):
        calls.append(url)
        if "epoch-by-timestamp" in url:
            millis = int(url.split("/")[-2])
            month = datetime.fromtimestamp(millis / 1000, timezone.utc).month
            data = {"data": {"epoch": 798 + month, "startTime": f"2025-0{month}-01T00:00:00Z",
                             "endTime": f"2025-0{month + 1}-01T00:00:00Z"}}
        elif "/epochs/mainnet" in url:
            low, high = map(int, url.rsplit("=", 1)[-1].split("-"))
            data = {"data":[dict(epoch=e,firstBlock=e*432000,firstSlot=e*432000,lastSlot=(e+1)*432000-1,
                                 startTime=f"2025-0{e-798}-01T00:00:00Z") for e in range(low, high+1)]}
        elif "/coins-history" in url:
            data = {"data":[{"epoch":800,"close":"-1","time":0}]}
        else:
            epoch = int(url.rsplit("/", 1)[-1])
            if rewards_unavailable:
                return 503, None
            data = [dict(vote_account_pubkey=VOTE,epoch=epoch,total_block_rewards_after_burn=rewards,
                         activated_stake=95000,vote_cost="2.8")]
        return 200, json.dumps(data).encode()
    monkeypatch.setattr(sources, "_get", get)
    activity = []
    pins = practical.capture_history(tmp_path,VOTE,"2025-02","2025-02", on_progress=lambda *update: activity.append(update))
    assert activity[0] == ("Looking up the first epoch in the reporting period",)
    assert ("Checking Trillium rewards for epoch 800", 0, 1) in activity
    assert activity[-1] == ("Saving the historical source records", 1, 1)
    assert len(pins) == 1
    r = practical.revenue_report(tmp_path,VOTE,"2025-02","2025-02",captures=pins)
    month, = r["months"]
    assert month["gross_lamports"] == 28_000_000_000
    assert month["net_lamports"] == 25_200_000_000 and month["net_usd"] is None
    assert r["epochs"][0]["active_stake_lamports"] == 95_000_000_000_000
    assert r["epochs"][0]["stream_evidence"]["leader"]["source"] == "Trillium"
    epoch = dict(r["epochs"][0], daily_prices={"2025-02-01":"75"})
    part, = practical.adjusted_allocations(epoch, {"leader":28_000_000_000})
    assert part["stream_usd"]["leader"] is None
    assert Decimal(part["priced_stream_usd"]["leader"]) == Decimal(75)
    initial_count = len(calls)
    assert practical.capture_history(tmp_path, VOTE, "2025-02", "2025-02", captures=pins) == []
    assert len(calls) == initial_count
    rewards = "30"
    latest = practical.capture_history(tmp_path, VOTE, "2025-02", "2025-02", captures=pins, reingest=True)
    assert len(calls) == 2 * initial_count and latest != pins
    revised = practical.revenue_report(tmp_path, VOTE, "2025-02", "2025-02", captures=pins + latest)
    assert revised["months"][0]["gross_lamports"] == 30_000_000_000
    assert practical.revenue_report(tmp_path, VOTE, "2025-02", "2025-02", captures=pins)["months"] == r["months"]
    calls.clear()
    extended = practical.capture_history(tmp_path, VOTE, "2025-02", "2025-03", captures=pins + latest)
    assert len(extended) == 1
    assert sum("epoch-by-timestamp" in url for url in calls) == 1
    assert any(url.endswith("/validator_rewards/801") for url in calls)
    assert not any(url.endswith("/validator_rewards/800") for url in calls)
    rewards_unavailable = True
    failed = practical.capture_history(tmp_path, VOTE, "2025-02", "2025-02", captures=pins + latest, reingest=True)
    after_failure = practical.revenue_report(tmp_path, VOTE, "2025-02", "2025-02", captures=pins + latest + failed)
    assert after_failure["months"][0]["gross_lamports"] == 30_000_000_000
    assert "trillium-800.body unavailable (HTTP 503)" in after_failure["source_gaps"]


def test_corrected_direct_evidence_and_unmapped_beneficiary(tmp_path, monkeypatch):
    # The selected block no longer has the voting credit. A settled Jito payment went
    # to an unrelated address. The unchanged historical index cannot establish retention.
    data = {800:dict(identity=VOTE, observations={k:observation(v) for k,v in
                     dict(inflation=80,jito=40,leader=20).items()})}
    corrections = {800:dict(inflation=dict(observation(None),source="RPC",status="absent in complete finalized rewards"),
                            jito=dict(observation(40),source="RPC",beneficiary="11111111111111111111111111111111"))}
    monkeypatch.setattr(practical, "source_data", lambda *args: (data, {
        800:("2025-02-01T00:00:00Z","S"),801:("2025-03-01T00:00:00Z","S")}, [],{}, {},corrections,[],
        Rates({}, {}, {}),{}))
    report = practical.revenue_report(tmp_path, VOTE, "2025-02", "2025-02")
    row, = report["months"]
    assert row["gross_lamports"] == 20
    assert row["streams"]["inflation"] is None and row["streams"]["jito"] is None
    assert report["epochs"][0]["stream_evidence"]["jito"]["observed_lamports"] == 40


def test_dated_declared_recipient_and_observed_fee_payer(tmp_path, monkeypatch):
    address = "11111111111111111111111111111111"
    start, end = "2025-02-01T00:00:00Z", "2025-03-01T00:00:00Z"
    receipt = "2025-03-02T03:00:00Z"
    claims = dict(jito=dict(observation(100_000), beneficiary=address, settlement_utc=receipt, status="verified"))
    fee = dict(payer=address, lamports=5000, operator_cost_lamports=None, instant=receipt,
               category="claim transaction", purpose="validator operation", evidence=["fee"])
    def source(*args):
        return ({e:dict(identity=VOTE, ref="r", observations={}) for e in (800,801)},
                {800:(start,"f"),801:(end,"f"),802:("2025-04-01T00:00:00Z","f")},
                [],{}, {},{800:claims,801:dict(claim_fees=[fee])},[], Rates({}, {}, {}),{})
    monkeypatch.setattr(practical, "source_data", source)
    def role(kind, start_date="2025-02-01", end_date="2025-03-03"):
        return dict(role=kind,account=address,start_date=start_date,end_date=end_date,source="Private synthetic statement")
    def report(*roles):
        return practical.revenue_report(tmp_path,VOTE,"2025-02","2025-03",mappings=roles)
    for declaration in (
        role("Reward collector"), role("Reward recipient", start_date="2025-02-02"),
        role("Reward recipient", end_date="2025-03-02"), dict(role("Reward recipient"), account=VOTE),
    ):
        result = report(declaration)
        assert result["epochs"][0]["streams"]["jito"] is None
        assert result["epochs"][1]["streams"]["claim_cost"] is None
    joined = report(role("Reward recipient"), role("Operating payer", start_date="2025-03-02"))
    feb, mar = joined["epochs"]
    assert feb["streams"]["jito"] == 100_000 and feb["stream_evidence"]["jito"]["status"] == "conditional declared recipient"
    assert mar["streams"]["claim_cost"] == 5000 and mar["stream_evidence"]["claim_cost"]["status"] == "conditional payer allocation"
    assert mar["claim_fees"][0]["payer_declaration"]["source"] == "Private synthetic statement"
    assert all(r["observed_epochs"] for r in joined["account_mappings"])
    fee["purpose"] = "mixed"
    assert report(role("Operating payer"))["epochs"][1]["streams"]["claim_cost"] is None
    claims["jito"]["settlement_utc"] = None
    assert report(role("Reward recipient"))["epochs"][0]["streams"]["jito"] is None
