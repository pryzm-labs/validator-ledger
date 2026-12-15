import json
from datetime import datetime, timezone
from decimal import Decimal

from validator_ledger import practical_market_prices as market
from validator_ledger.practical_revenue import adjusted_allocations


def stamp(value):
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())


def test_price_cache_reuses_ranges_and_records_staleness_and_corrections(tmp_path, monkeypatch):
    asset = market.ASSETS["SOL"]
    start = stamp("2025-02-01")
    mark = stamp("2025-03-01") - 1
    calls = []
    price = "100"

    def transport(path, params, key):
        calls.append((path, params.copy()))
        if path.endswith("historical_price_unix"):
            data = dict(value=price, updateUnixTime=mark - 25_200)
        else:
            at = max(start, params["time_from"] // 3600 * 3600)
            items = [dict(unixTime=t, value=price) for t in range(at, params["time_to"] + 1, 3600)]
            if path.endswith("ohlcv"):
                items = [dict(unix_time=r["unixTime"], c=price, v=1) for r in items if r["unixTime"] == start]
            data = dict(items=items)
        return json.dumps(dict(success=True, data=data)).encode()

    monkeypatch.setattr(market, "credential", lambda: "synthetic")
    monkeypatch.setattr(market, "_read", transport)
    monkeypatch.setattr(market, "ASSETS", {"SOL": asset})
    market.backfill(tmp_path, "2025-02", "2025-02", lambda *args: None)
    snapshot = market.snapshot(tmp_path, "2025-02", "2025-02")
    assert snapshot["hourly"][start]["status"] == "observed"
    assert snapshot["hourly"][start + 3600]["status"] == "carried"
    assert snapshot["hourly"][start + 7 * 3600]["status"] == "stale"
    assert snapshot["checkpoints"]["2025-02"]["SOL"]["status"] == "stale"
    assert snapshot["coverage"][0]["stale"] > 0
    requests = len(calls)
    market.backfill(tmp_path, "2025-02", "2025-02", lambda *args: None)
    assert len(calls) == requests
    price = "110"
    market.backfill(tmp_path, "2025-02", "2025-02", lambda *args: None, reingest=True)
    assert market.snapshot(tmp_path, "2025-02", "2025-02")["hourly"][start]["price"] == "110"
    assert snapshot["hourly"][start]["price"] == "100"


def test_hourly_prices_value_their_own_side_of_month_end():
    feb = stamp("2025-02-28T23:00:00")
    mar = stamp("2025-03-01T00:00:00")
    epoch = dict(start="2025-02-28T23:30:00Z", end="2025-03-01T01:00:00Z",
                 hourly_prices={str(feb): dict(price="90", status="observed"),
                                str(mar): dict(price="120", status="observed")})
    rows = adjusted_allocations(epoch, {"inflation": 3_000_000_000})
    assert [(row["streams"]["inflation"], Decimal(row["stream_usd"]["inflation"])) for row in rows] == [
        (1_000_000_000, Decimal(90)), (2_000_000_000, Decimal(240))]
    epoch["hourly_prices"][str(mar)]["status"] = "stale"
    assert adjusted_allocations(epoch, {"inflation": 3_000_000_000})[1]["stream_usd"]["inflation"] is None


def test_fetch_publishes_offline_price_coverage_and_replaces_manual_upload(tmp_path, monkeypatch):
    from tests.test_dashboard import local_server, post_and_finish, synthetic_example, synthetic_sources
    from validator_ledger import practical_capital_dashboard, practical_revenue

    root = tmp_path / "workspace"
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        assert b'name="action" value="p-prices"' not in web.get("/settings")
        monkeypatch.setattr(market, "credential", lambda: "synthetic")
        monkeypatch.setattr(market, "ASSETS", {"SOL": market.ASSETS["SOL"]})
        monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)
        monkeypatch.setattr(practical_capital_dashboard, "capture_personal_sources", lambda *_, **__: "")

        def capture(*args, include_prices, **kwargs):
            assert include_prices is False
            return []

        def response(path, params, key):
            if path == market.CHECKPOINT:
                # The actual timestamp, not the requested time, determines the mark's age.
                data = dict(value="123", updateUnixTime=params["unixtime"] - 30_000)
            else:
                hours = range(params["time_from"], params["time_to"] + 1, market.HOUR)
                data = dict(items=[dict(unixTime=t, value="100") if path == market.HISTORY
                                   else dict(unix_time=t, c="100", v=1) for t in hours])
            return json.dumps(dict(success=True, data=data)).encode()

        monkeypatch.setattr(practical_revenue, "capture_history", capture)
        monkeypatch.setattr(market, "_read", response)
        post_and_finish(web, "/settings", "p-retrieve")
        assert (root / "market-prices.sqlite").is_file()
        evidence = json.loads(web.get("/download?kind=evidence"))
        assert evidence["months"][0]["net_usd"] == "9000"
        assert evidence["market_prices"]["checkpoints"]["2025-02"]["SOL"]["status"] == "stale"
        monkeypatch.setattr(market, "_read", lambda *_, **__: (_ for _ in ()).throw(AssertionError("network on page view")))
        reports = web.get("/reports?view=prices")
        assert b"Historical market prices" in reports and b"672 / 672" in reports
        assert b"<td>Stale<button" in reports and b"Timestamp lookup. Last observation" in reports


def test_a_reader_sees_the_last_saved_prices_while_a_fetch_is_writing(tmp_path, monkeypatch):
    """Pages read the cache while a fetch writes it: the read neither waits for nor sees a half-written update."""
    import threading
    from time import monotonic
    asset, start = market.ASSETS["SOL"], stamp("2025-02-01")
    price = ["100"]

    def transport(path, params, key):
        if path.endswith("historical_price_unix"):
            return json.dumps(dict(success=True, data=dict(value=price[0], updateUnixTime=stamp("2025-03-01") - 60))).encode()
        at = max(start, params["time_from"] // 3600 * 3600)
        items = [dict(unixTime=t, value=price[0]) for t in range(at, params["time_to"] + 1, 3600)]
        if path.endswith("ohlcv"):
            items = [dict(unix_time=r["unixTime"], c=price[0], v=1) for r in items]
        return json.dumps(dict(success=True, data=dict(items=items))).encode()

    monkeypatch.setattr(market, "credential", lambda: "synthetic")
    monkeypatch.setattr(market, "_read", transport)
    monkeypatch.setattr(market, "ASSETS", {"SOL": asset})
    market.backfill(tmp_path, "2025-02", "2025-02", lambda *args: None)

    inside, release, upsert = threading.Event(), threading.Event(), market._upsert

    def held_open(db, rows):
        upsert(db, rows)                  # the new rows are written but not committed
        inside.set()
        assert release.wait(30)
    monkeypatch.setattr(market, "_upsert", held_open)
    price[0] = "110"
    writer = threading.Thread(target=market.backfill, args=(tmp_path, "2025-02", "2025-02", lambda *a: None),
                              kwargs=dict(reingest=True))
    writer.start()
    try:
        assert inside.wait(10)
        began = monotonic()
        during = market.snapshot(tmp_path, "2025-02", "2025-02")
        assert monotonic() - began < 2
        assert {q["price"] for q in during["hourly"].values()} == {"100"}
    finally:
        release.set()
        writer.join(30)
    monkeypatch.setattr(market, "_upsert", upsert)
    after = market.snapshot(tmp_path, "2025-02", "2025-02")
    assert {q["price"] for q in after["hourly"].values()} == {"110"}
