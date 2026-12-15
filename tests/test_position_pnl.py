from decimal import Decimal

import pytest

from validator_ledger.allocation import utc
from validator_ledger.practical_kamino_sources import PROVIDER_MINTS
from validator_ledger.practical_position_pnl import position_period
from validator_ledger.stake_sources import WSOL


A, B, C = ("2025-08-01T00:00:00Z", "2025-09-01T00:00:00Z", "2025-10-01T00:00:00Z")


def event(timestamp, pnl, usd, invested=100, equity=105, kind="mark-to-market"):
    return dict(timestamp=timestamp, event=kind, pnl_sol=str(pnl), pnl_usd=str(usd),
                invested_sol=str(invested), equity_sol=str(equity),
                invested_usd=str(invested * 10), equity_usd=str(equity * 10))


def metric(timestamp, **overrides):
    row = dict(timestamp=timestamp, tag=1, deposit_mints=[PROVIDER_MINTS["Vault"]], borrow_mints=[WSOL],
               gross_sol="300", gross_usd="3000", equity_sol="105", equity_usd="1050")
    return dict(row, **overrides)


def capture(history, **overrides):
    row = dict(history=history, metrics=[metric(C)], provider="Vault", multiply_verified=True,
               accounting_version=2, status="complete", truncated=False, reasons=[], issues=[],
               summary={"pnl_sol": "9999", "pnl_usd": "123456"}, use_stake_rate=True)
    return dict(row, **overrides)


def period(rows, start=B, end=C):
    return position_period(rows, utc(start), utc(end))


def test_pnl_cash_flows_and_units_reconcile_across_months():
    # 100 SOL contributed initially, 300 added, 150 withdrawn. Equity grows from
    # 105 to 409 then falls to 256. Net profit moves from 5 to 9 to 6.
    h = capture([event(A, 5, 50), event("2025-08-15T12:00:00Z", 5, 50, 400, 405, "deposit"),
                 event(B, 9, 40, 400, 409), event("2025-09-20T08:00:00Z", 9, 40, 250, 259, "withdraw"),
                 event(C, 6, 70, 250, 256)], metrics=[metric(C, equity_sol="256", equity_usd="2560")])
    aug, sep, whole = period(h, A, B), period(h), period(h, A, C)
    assert (aug["pnl_sol"], aug["pnl_usd"]) == (4, -10)
    assert (sep["pnl_sol"], sep["pnl_usd"]) == (-3, 30)
    assert (whole["pnl_sol"], whole["pnl_usd"]) == (1, 20)
    assert (sep["invested_sol"], sep["equity_sol"], sep["gross_sol"], sep["cumulative_usd"]) == (250, 256, 300, 70)


def test_no_lookahead_and_adjacent_periods_share_boundary():
    aug = "2025-08-31T23:45:07.766Z"
    sep = "2025-09-30T23:45:06.886Z"
    h = capture([event(A, 0, 0), event(aug, "-0.085542788770610182", "324.55027962310616"),
                 event(sep, "-0.318576307416987714", "933.22675072257503"), event(C, 999, 999, kind="deposit")])
    measured = period(h)
    assert measured["opening_mark"] == period(h, A, B)["closing_mark"] == aug
    assert measured["closing_mark"] == sep
    assert measured["metrics_mark"] is None  # The exact-midnight deposit belongs to October.
    assert (measured["pnl_sol"], measured["pnl_usd"]) == (Decimal("-0.233033518646377532"), Decimal("608.67647109946887"))
    assert measured["issues"]


@pytest.mark.parametrize("fields", [
    {"accounting_version": 1}, {"status": "partial"}, {"truncated": True}, {"truncated": None},
])
def test_unusable_accounting_leaves_independent_balances(fields):
    r = period(capture([event(B, 10, 11), event(C, 25, 28)], reasons=["Provider coverage gap"], **fields))
    assert r["pnl_sol"] is r["pnl_usd"] is r["cumulative_sol"] is None
    assert r["equity_sol"] == 105 and r["gross_usd"] == 3000
    assert "Provider coverage gap" in r["issues"]


def test_fresh_opening_and_reopen_or_missing_lifetime():
    opened = "2025-09-10T01:00:00Z"
    rows = [event(opened, -1, -2, kind="create"), event(C, 5, -12)]
    assert period(capture(rows))["pnl_sol"] == 5
    assert period(capture(rows))["pnl_usd"] == -12
    assert period(capture(rows, metrics=[metric(B), metric(C)]))["pnl_sol"] is None
    assert period(capture([event(B, 3, 9), *rows]))["pnl_sol"] is None
    assert period(capture([event(opened, 0, 0, kind="deposit"), event(C, 25, 28)]))["pnl_sol"] is None
    assert period(capture([event(A, 3, 9), event(B, 0, 0, kind="create"), event(C, -5, 20)]))["pnl_sol"] == -5


def test_missing_closing_observation_and_close_without_lifetime_proof():
    first = event(B, 3, 9)
    last = event("2025-09-30T20:00:00Z", 6, 30, -6, 0, "repay-and-withdraw")
    assert period(capture([first]))["pnl_sol"] is None
    assert period(capture([first, last]))["pnl_sol"] is None
    # The provider directly marks the closed lifetime at the boundary.
    historical = period(capture([first, last, event(C, 6, 30, -6, 0)]))
    assert (historical["pnl_sol"], historical["pnl_usd"]) == (3, 21)
    assert period({})["pnl_sol"] is None


def test_unrecognized_lifecycle_event_cannot_bridge_cumulative_series():
    rows = [event(B, 3, 10), event("2025-09-10T00:00:00Z", 0, 0, kind="new-lifetime"), event(C, 7, 18)]
    result = period(capture(rows))
    assert result["pnl_sol"] is None and any("Unrecognized" in s for s in result["issues"])


@pytest.mark.parametrize("fields", [
    {"tag": 0}, {"deposit_mints": [PROVIDER_MINTS["SolBlaze"]]}, {"borrow_mints": [PROVIDER_MINTS["JPool"]]},
])
def test_historical_pair_conflict_blocks_amounts(fields):
    rejected = period(capture([event(B, 0, 0), event(C, 20, 200)], metrics=[metric(B, **fields), metric(C)]))
    assert rejected["identity_conflict"] and rejected["pnl_sol"] is rejected["gross_usd"] is None
