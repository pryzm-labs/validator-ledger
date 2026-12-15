import json

import pytest

from tests.public_accounts import MARKET, OBLIGATION, OLD_OBLIGATION, OLD_WALLET, VOTE, VSOL, WALLET, WSOL
from validator_ledger import practical_kamino_positions as kamino
from validator_ledger.practical_stake import save_wallet
from validator_ledger.practical_stake_sources import folder


def register(root, start="2025-01-01", end=None):
    save_wallet(root, VOTE, dict(address=WALLET, label="Unrelated fixture wallet", start_date=start, end_date=end,
                                 ownership_declaration="Synthetic dated declaration"))


def selection(**changes):
    return dict(dict(wallet=WALLET, market=MARKET, obligation=OBLIGATION, provider="Vault", start_date="2025-03-01",
                     end_date="2025-04-01", allocation_pct="37.5", evidence="Explicit dated Multiply selection"), **changes)


def test_dated_selection_identity_retries_and_updated_ownership(tmp_path):
    with pytest.raises(ValueError, match="dated ownership"):
        kamino.save_position(tmp_path, VOTE, selection())
    register(tmp_path)
    kamino.save_position(tmp_path, VOTE, selection())
    kamino.save_position(tmp_path, VOTE, selection(allocation_pct="50"))
    kamino.save_position(tmp_path, VOTE, selection(start_date="2025-04-01", end_date=None))
    for fields, reason in (({"start_date": "2025-03-15"}, "overlap"), ({"provider": "JPool"}, "another"),
                           ({"provider": "Native"}, "supported"), ({"allocation_pct": "101"}, "percentage"),
                           ({"start_date": "2024-01-01"}, "ownership")):
        with pytest.raises(ValueError, match=reason):
            kamino.save_position(tmp_path, VOTE, selection(**fields))
    register(tmp_path, "2025-03-10", "2025-03-31")
    position, = kamino.positions(tmp_path, VOTE)
    a, b = position["allocations"]
    assert a["allocation_pct"] == "50" and a["ownership_overlap"] and not a["ownership_covered"]
    assert (a["effective_start_date"], a["effective_end_date"]) == ("2025-03-10", "2025-03-31")
    assert not b["ownership_overlap"] and b["effective_start_date"] is None


def test_discovery_captures_distinct_supported_products_without_selecting(tmp_path, monkeypatch):
    register(tmp_path)
    pair = dict(lendingMarket=MARKET, collateralReserve=VSOL, borrowReserve=WSOL, collateralMint=VSOL, debtMint=WSOL)
    live = {"obligationAddress": OBLIGATION, "state": {"tag": "1", "owner": WALLET, "lendingMarket": MARKET,
            "deposits": [{"depositReserve": VSOL, "depositedAmount": "10"}],
            "borrows": [{"borrowReserve": WSOL, "borrowedAmountSf": "1000"}]}}

    def event(account, asset, action, kind="Multiply"):
        return dict(kind="obligation", market=MARKET, obligation=account, liquidityTokenMint=asset, obligationType=kind,
                    createdOn="2025-03-18T12:30:00Z", transactionDisplayName=action)

    seen = []

    def transport(url):
        seen.append(url)
        if "multiply-pairs" in url:
            data = {"multiplyPairs": [pair]}
        elif "obligations" in url:
            data = [live]
        elif "paginationToken" not in url:
            data = {"transactions": [event(OLD_OBLIGATION, VSOL, "deposit"), event(OLD_WALLET, WSOL, "borrow", "Vanilla")],
                    "paginationToken": "token+/="}
        else:
            assert "paginationToken=token%2B%2F%3D" in url
            data = {"transactions": [event(OLD_OBLIGATION, WSOL, "repay"), event(OLD_WALLET, VSOL, "deposit", "Vanilla")]}
        return 200, json.dumps(data).encode()

    monkeypatch.setattr(kamino, "_read", transport)
    result = kamino.discover_positions(tmp_path, VOTE, WALLET)
    assert len(seen) == 4 and len(result["candidates"]) == 2 and not result["issues"]
    assert kamino.positions(tmp_path, VOTE) == []
    indexed = {r["obligation"]: r for r in kamino.candidates(tmp_path, VOTE)}
    assert indexed[OBLIGATION]["status"] == "Currently listed Multiply"
    assert "absent from current" in indexed[OLD_OBLIGATION]["status"]
    for r in result["sources"].values():
        assert r["method"] == "GET" and r["utc"] and r["bytes"] and r["http"] == 200
        assert (folder(tmp_path, VOTE, "raw") / r["sha256"]).is_file()
    with pytest.raises(ValueError, match="identity conflict"):
        kamino.save_position(tmp_path, VOTE, selection(provider="JPool"))
    assert kamino.save_position(tmp_path, VOTE, selection())["allocations"][0]["discovery_evidence"] == result["evidence"]
    monkeypatch.setattr(kamino, "_read", lambda _: (429, b"limited"))
    retry = kamino.discover_positions(tmp_path, VOTE, WALLET)
    assert retry["issues"] and not retry["candidates"]
    assert all("Previously observed" in r["status"] for r in kamino.candidates(tmp_path, VOTE))


def test_public_wallet_events_exclude_vanilla_even_for_supported_collateral(archive):
    with (archive / "stake-m00-20261202-v2" / "old-events.body").open() as source:
        events = json.load(source)["transactions"]
    found = kamino._historical(events, OLD_WALLET)
    assert OLD_OBLIGATION not in found
    assert set(r["provider"] for r in found.values()) == {"SolBlaze"}
