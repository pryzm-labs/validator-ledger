"""Portable controls for Kamino capture, identity, status and provenance."""
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from tests import public_accounts as public
from validator_ledger import practical_kamino_sources as source
from validator_ledger.practical_stake_sources import folder

POSITION = dict(market=public.MARKET, obligation=public.OBLIGATION, wallet=public.WALLET, provider="Vault")
DATE = "2025-07-20T00:00:00.000Z"
STAMP = int(datetime(2025, 7, 20, tzinfo=timezone.utc).timestamp() * 1000)
PAIR = dict(sol="-1.25", usd="20.01")


def response_data():
    meta = dict(accountingVersion=2, reasons=[], status="complete")
    # These are independent accounting controls. The reported current totals and
    # historical marks diverge even on the same retrieval.
    mark = dict(timestamp=STAMP, type="withdraw", pnl=PAIR, positionValue=dict(sol="5.75", usd="520.01"),
                investment=dict(sol="7", usd="500"))
    totals = dict(sol="-2", usd="401")
    metric = dict(timestamp=DATE, tag=1, deposits=[dict(mintAddress=public.VSOL)], borrows=[dict(mintAddress=public.WSOL)],
                  refreshedStats=dict(userTotalDeposit="1100.10", userTotalBorrow="580.09", netAccountValue="520.01"),
                  obligationSolValues=dict(collateralValueSol="12.25", debtValueSol="6.50", netValueSol="5.75"))
    return {"pnl": dict(**meta, **totals), "pnl/history": dict(**meta, truncatedHistory=False,
            totalPnl=totals, invested=dict(sol="8", usd="500"), history=[mark]),
            "metrics/history": dict(obligation=public.OBLIGATION, history=[metric])}


def fake(docs, calls):
    def get(url):
        parsed = urlsplit(url)
        assert parsed.netloc == "api.kamino.finance"
        name = parsed.path.split(public.OBLIGATION + "/")[1]
        params = parse_qs(parsed.query)
        calls.append((name, params))
        data = docs[name]
        return data if isinstance(data, tuple) else (200, json.dumps(data).encode())
    return get


def capture(tmp_path, rate=True):
    return source.capture_position(tmp_path, public.VOTE, POSITION, "2025-07", "2025-07", rate)


def test_current_and_historical_marks_are_independent_and_body_is_verified(tmp_path, monkeypatch):
    docs, calls = response_data(), []
    monkeypatch.setattr(source, "_read", fake(docs, calls))
    r = capture(tmp_path)
    assert r["history"][0]["pnl_sol"] == "-1.25" and r["summary"]["pnl_sol"] == "-2"
    assert r["history"][0]["invested_usd"] == "500" and r["metrics"][0]["equity_usd"] == "520.01"
    assert r["status"] == "complete" and r["multiply_verified"]
    assert calls[0] == ("pnl", {"useStakeRate": ["true"]})
    assert calls[-1][1] == dict(useStakeRateForObligation=["true"], start=["2025-06-30T00:00:00.000Z"],
                                end=["2025-08-02T00:00:00.000Z"])
    assert source.read_position(tmp_path, public.VOTE, POSITION, True) == r
    assert source.read_position(tmp_path, public.VOTE, POSITION, False) == {}
    path = folder(tmp_path, public.VOTE, "raw") / r["sources"]["history"]["sha256"]
    path.chmod(0o600)
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="digest mismatch"):
        source.read_position(tmp_path, public.VOTE, POSITION, True)


def test_partial_version_truncation_empty_metrics_and_failed_refresh(tmp_path, monkeypatch):
    docs = response_data()
    docs["pnl/history"].update(truncatedHistory=True, accountingVersion=3, status="partial", reasons=["missing prices"])
    monkeypatch.setattr(source, "_read", fake(docs, []))
    row = capture(tmp_path)
    assert row["accounting_version"] == 3 and row["truncated"] and row["status"] == "partial"
    assert row["reasons"] == ["missing prices"]
    docs["pnl/history"] = (503, b'{"error":"offline"}')
    attempt = capture(tmp_path)
    assert attempt["status"] == "unavailable" and attempt["sources"]["history"]["http"] == 503
    assert source.read_position(tmp_path, public.VOTE, POSITION, True)["evidence"] == row["evidence"]
    docs["pnl/history"] = response_data()["pnl/history"]
    docs["pnl/history"]["history"] = []
    docs["metrics/history"]["history"] = []
    empty = capture(tmp_path, False)
    assert not empty["history"] and not empty["multiply_verified"] and empty["status"] == "unavailable"
    assert empty["summary"]["pnl_usd"] == "401"


@pytest.mark.parametrize("tag,mint", [(0, public.VSOL), (1, public.WSOL)])
def test_wrong_product_and_asset_remain_outside_supported_performance(tmp_path, monkeypatch, tag, mint):
    docs = response_data()
    docs["metrics/history"]["history"][0].update(tag=tag, deposits=[dict(mintAddress=mint)])
    monkeypatch.setattr(source, "_read", fake(docs, []))
    row = capture(tmp_path)
    assert not row["multiply_verified"] and row["status"] == "unavailable"
    assert row["provider_status"] == "complete"


def test_repeated_conflicting_marks_are_not_paired_across_lifetimes(tmp_path, monkeypatch):
    docs = response_data()
    point = docs["pnl/history"]["history"][0]
    docs["pnl/history"]["history"].append(dict(point, type="create"))
    monkeypatch.setattr(source, "_read", fake(docs, []))
    row = capture(tmp_path)
    assert row["status"] == "unavailable" and row["history"] == []
    assert row["sources"]["history"]["http"] == 200 and row["issues"]


def test_retrieval_extends_prior_selected_window_and_keeps_rate_modes_separate(tmp_path, monkeypatch):
    docs, calls = response_data(), []
    monkeypatch.setattr(source, "_read", fake(docs, calls))
    capture(tmp_path)
    longer = source.capture_position(tmp_path, public.VOTE, POSITION, "2025-08", "2025-09", True)
    assert longer["start_month"] == "2025-07" and longer["end_month"] == "2025-09"
    capture(tmp_path, False)
    assert calls[-2][1]["useStakeRate"] == ["false"]
    assert source.read_position(tmp_path, public.VOTE, POSITION, True) == longer


@pytest.mark.parametrize("http_status", [None, 503])
def test_bsol_history_recovers_after_a_transient_error(tmp_path, monkeypatch, http_status):
    docs, calls = response_data(), []
    position = dict(POSITION, provider="SolBlaze")
    docs["metrics/history"]["history"][0]["deposits"] = [dict(mintAddress=source.PROVIDER_MINTS["SolBlaze"])]
    get = fake(docs, calls)

    def transport(url):
        if "/pnl/history?" in url and not any(name == "pnl/history" for name, _ in calls):
            calls.append(("pnl/history", {}))
            if http_status is None:
                raise TimeoutError("simulated network timeout")
            return http_status, b'{"error":"unavailable"}'
        return get(url)

    monkeypatch.setattr(source, "_read", transport)
    result = source.capture_position(tmp_path, public.VOTE, position, None, None, False)
    assert result["multiply_verified"] and result["status"] == "complete"
    assert result["history"][0]["pnl_sol"] == "-1.25"
    assert result["sources"]["history"]["http"] == 200
    assert result["sources"]["history first attempt"]["http"] == http_status
    assert source.read_position(tmp_path, public.VOTE, position, False) == result
    assert [name for name, _ in calls] == ["pnl", "pnl/history", "pnl/history", "metrics/history"]
