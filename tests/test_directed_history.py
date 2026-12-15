import json

from validator_ledger import practical_directed_history as source
from validator_ledger.practical_kamino_sources import PROVIDER_MINTS
from validator_ledger.practical_stake import save_wallet


VOTE = "Chorus6Kis8tFHA7AowrPMcRJk3LbApHTYpgSNXzY5KE"
WALLET = "So11111111111111111111111111111111111111112"
ACCOUNT = "11111111111111111111111111111111"
MARKER = "8pXGNkCoy7GYuyddZAdXDK9TVf4Xn5Asbb2AKtHRzqLB"
MEMO = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
SCOPE = ("2025-01-01", "2025-04-01")
FEBRUARY = 1738368000


def signature(n, memo=None, *, stamp=FEBRUARY, err=None):
    return dict(signature="1" * 63 + str(n + 1), blockTime=stamp, slot=100 - n, memo=memo, err=err)


def instruction(program, action, **info):
    return dict(programId=program, parsed={"type": action, "info": info})


def transaction(row, memo, *, mint=None, owner=WALLET, signer=True, program=MEMO, marker=False):
    keys = [dict(pubkey=WALLET, signer=signer), dict(pubkey=ACCOUNT, signer=False)]
    top = [dict(programId=program, parsed=memo)]
    if marker:
        top.append(instruction(ACCOUNT, "transfer", source=WALLET, destination=MARKER, lamports=2))
    inner, balances = [], []
    if mint:
        inner = [dict(instructions=[instruction(TOKEN, "mintTo", mint=mint, account=ACCOUNT, amount="145")])]
        balances = [dict(accountIndex=1, mint=mint, owner=owner)]
    return dict(blockTime=row["blockTime"], slot=row["slot"],
                transaction=dict(signatures=[row["signature"]], message=dict(accountKeys=keys, instructions=top)),
                meta=dict(err=None, postTokenBalances=balances, innerInstructions=inner))


def register(root):
    return save_wallet(root, VOTE, dict(address=WALLET, label="Synthetic wallet", start_date="2025-01-01",
                                       ownership_declaration="Synthetic test"))


def rpc_reply(method, result):
    return 200, json.dumps(dict(jsonrpc="2.0", id=1, result=result), separators=(",", ":")).encode()


def test_shared_deposit_memo_requires_a_provider_mint_and_wallet_owner():
    memo = f"direct:{VOTE}"
    row = signature(1, memo)
    for provider in ("JPool", "Definity"):
        tx = transaction(row, memo, mint=PROVIDER_MINTS[provider])
        assert [(e["provider"], e["action"], e["target_vote"]) for e in source.direction_events(row, tx, WALLET)] == [
            (provider, "Directed deposit", VOTE)]
    assert not source.direction_events(row, transaction(row, memo), WALLET)
    assert not source.direction_events(row, transaction(row, memo, mint=PROVIDER_MINTS["Definity"], owner=VOTE), WALLET)
    assert not source.direction_events(row, transaction(row, memo, mint=PROVIDER_MINTS["Definity"], signer=False), WALLET)


def test_provider_specific_memos_require_on_chain_instructions():
    jpool = f"jpool:ds-set:{VOTE}:25000000"
    cls = json.dumps(dict(type="cls/validator_stake/lamports", value=dict(validator=VOTE)))
    row = signature(1, jpool)
    tx = transaction(row, jpool, marker=True)
    assert source.direction_events(row, tx, WALLET)[0]["provider"] == "JPool"
    assert not source.direction_events(row, transaction(row, jpool), WALLET)
    assert not source.direction_events(row, transaction(row, jpool, marker=True, program=TOKEN), WALLET)
    row = signature(2, cls)
    assert source.direction_events(row, transaction(row, cls, mint=PROVIDER_MINTS["SolBlaze"]), WALLET)[0]["provider"] == "SolBlaze"
    assert not source.direction_events(row, transaction(row, cls, mint=PROVIDER_MINTS["Definity"]), WALLET)


def test_backfill_resumes_cursor_retries_missing_transaction_and_uses_saved_report(tmp_path, monkeypatch):
    register(tmp_path)
    memo = f"direct:{VOTE}"
    row = signature(1, f"[{len(memo)}] {memo}")
    older = signature(4, stamp=1735603200)
    ignored = signature(3, memo, err={"failed": True})
    calls = []

    def transport(body):
        request = json.loads(body)
        name, params = request["method"], request["params"]
        calls.append((name, params))
        if name == "getSignaturesForAddress":
            return rpc_reply(name, [older] if "before" in params[1] else [row, ignored])
        assert params[0] == row["signature"]
        result = transaction(row, memo, mint=PROVIDER_MINTS["Definity"])
        return rpc_reply(name, result if "before" in calls[-2][1][1] else None)

    monkeypatch.setattr(source, "_read", transport)
    monkeypatch.setattr(source, "PAGES_PER_FETCH", 1)
    first = source.capture_history(tmp_path, VOTE, WALLET, *SCOPE)
    assert first["scan_state"] == "in progress"
    assert not first["events"] and list(first["pending"]) == [row["signature"]]
    second = source.capture_history(tmp_path, VOTE, WALLET, *SCOPE)
    assert second["scan_state"] == "reached start" and not second["pending"]
    assert second["events"][0]["timestamp"].startswith("2025-02-01")
    assert second["events"][0]["provider"] == "Definity"
    assert calls[2][1][1]["before"] == ignored["signature"]
    frozen = source.read_history(tmp_path, VOTE, WALLET, *SCOPE, verify=True)
    assert frozen == second
    assert source.capture_history(tmp_path, VOTE, WALLET, *SCOPE) == second and len(calls) == 4
    assert not (tmp_path / "practical-stake" / VOTE / "provider-epochs").exists()


def test_definity_token_account_recovers_a_deposit_without_indexed_memo(tmp_path, monkeypatch):
    row = signature(1)
    older = signature(3, stamp=1735603200)
    memo = f"direct:{VOTE}"
    ata = source.definsol_token_account(WALLET)
    calls = []

    def transport(body):
        request = json.loads(body)
        name, params = request["method"], request["params"]
        calls.append((name, params[0]))
        if name == "getSignaturesForAddress":
            assert params[0] in (WALLET, ata)
            return rpc_reply(name, [row, older])
        assert params[0] == row["signature"]
        tx = transaction(row, memo, mint=PROVIDER_MINTS["Definity"])
        message = tx["transaction"]["message"]
        message["accountKeys"][1]["pubkey"] = ata
        tx["meta"]["innerInstructions"][0]["instructions"][0]["parsed"]["info"]["account"] = ata
        return rpc_reply(name, tx)

    monkeypatch.setattr(source, "_read", transport)
    # The previously exhausted wallet scan would have skipped the transaction.
    initial = source.capture_history(tmp_path, VOTE, WALLET, *SCOPE)
    assert initial["scan_state"] == "reached start" and not initial["events"]
    recovered = source.capture_history(tmp_path, VOTE, WALLET, *SCOPE, discover_definity=True)
    event, = recovered["events"]
    assert event["provider"] == "Definity" and event["token_base_units"] == 145
    assert recovered == source.read_history(tmp_path, VOTE, WALLET, *SCOPE, verify=True)
    assert recovered == source.capture_history(tmp_path, VOTE, WALLET, *SCOPE, discover_definity=True)
    assert calls == [("getSignaturesForAddress", WALLET), ("getSignaturesForAddress", ata),
                     ("getTransaction", row["signature"])]


def test_extending_a_covered_period_reuses_old_events_and_only_scans_the_new_range(tmp_path, monkeypatch):
    memo = f"direct:{VOTE}"
    february = signature(2, memo)
    may = signature(1, stamp=1746057600)
    january = signature(3, stamp=1735603200)
    pages = [[february, january], [may, february]]
    calls = []

    def transport(body):
        request = json.loads(body)
        name = request["method"]
        calls.append(name)
        return rpc_reply(name, pages.pop(0) if name == "getSignaturesForAddress" else
                         transaction(february, memo, mint=PROVIDER_MINTS["Definity"]))

    monkeypatch.setattr(source, "_read", transport)
    previous = source.capture_history(tmp_path, VOTE, WALLET, *SCOPE)
    extended = source.capture_history(tmp_path, VOTE, WALLET, "2025-01-01", "2025-06-01")
    assert previous["scan_state"] == extended["scan_state"] == "reached start"
    assert extended["events"] == previous["events"]
    assert calls == ["getSignaturesForAddress", "getTransaction", "getSignaturesForAddress"]


def test_month_coverage_distinguishes_evidence_from_effective_stake():
    def epoch(number, start, end):
        return {"epoch": number, "start": start + "T00:00:00Z", "end": end + "T00:00:00Z"}

    history = {"epochs": [
        epoch(1, "2025-01-01", "2025-02-01"),
        epoch(2, "2025-02-01", "2025-03-01"),
        epoch(3, "2025-03-02", "2025-04-01"),
    ]}
    results = {
        1: {"providers": {"JPool": {"direct_active": 0}, "SolBlaze": {"pool_total": 1}}},
        2: {"providers": {"JPool": {"direct_active": 12, "gap_estimate": {"fields": ["direct_active"]}}}},
        3: {"providers": {"JPool": {"direct_active": 7}}},
    }
    events = [dict(provider="Definity", target_vote=VOTE, timestamp="2025-02-01T00:00:00+00:00",
                   signature=signature(1)["signature"])]
    monthly = source.monthly_coverage(VOTE, ["2025-01", "2025-02", "2025-03"], history, results,
                                      [{"events": events}])
    assert [row["JPool"]["label"] for row in monthly] == ["Covered", "Estimated", "Partial coverage"]
    assert monthly[0]["SolBlaze"]["label"] == "Pool total only"
    assert monthly[1]["Definity"]["label"] == "1 event"
    assert monthly[2]["Definity"]["label"] == "Gap"


def test_fetch_backfills_an_existing_wallet_and_monthly_panel_reads_saved_evidence(tmp_path, monkeypatch):
    from tests.server import local_server
    from tests.test_dashboard import post_and_finish, synthetic_example, synthetic_sources
    from validator_ledger import practical_capital_dashboard, practical_jobs, practical_pool_sources, practical_revenue
    from validator_ledger.dashboard_profile import VOTES

    root = tmp_path / "synthetic"
    vote = VOTES["public-kurash"]
    memo = f"direct:{vote}"
    row = signature(1)
    ata = source.definsol_token_account(WALLET)
    calls = []

    def read(body):
        request = json.loads(body)
        name, params = request["method"], request["params"]
        calls.append((name, params[0]))
        if name == "getSignaturesForAddress":
            return rpc_reply(name, [row, signature(3, stamp=1735603200)])
        return rpc_reply(name, transaction(row, memo, mint=PROVIDER_MINTS["Definity"]))

    queries = [("getSignaturesForAddress", WALLET), ("getSignaturesForAddress", ata),
               ("getTransaction", row["signature"])]
    monkeypatch.setattr(source, "_read", read)
    monkeypatch.setattr(practical_capital_dashboard, "capture_wallet_sources", lambda *_, **__: "")
    monkeypatch.setattr(practical_jobs, "capture_delegation", lambda *_, **__: "")
    monkeypatch.setattr(practical_pool_sources, "has_jpool_capture", lambda *_, **__: True)
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, root)
        save_wallet(root, vote, dict(address=WALLET, label="Pilot wallet", start_date="2025-01-01",
                                    ownership_declaration="Synthetic dated declaration"))
        assert b"<td>1 event</td>" not in web.get("/stake")
        monkeypatch.setattr(practical_revenue, "capture_history", lambda *_, **__: [])
        monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)
        post_and_finish(web, "/settings", "p-retrieve")
        assert calls == queries
        monkeypatch.setattr(practical_pool_sources, "_read",
                            lambda _: (200, json.dumps({"success": True, "stakes": {vote: "12.5"}}).encode()))
        practical_pool_sources.capture_current(root, vote, "SolBlaze", WALLET)
        page = web.get("/stake?view=epochs")
        coverage = web.get("/stake?view=wallets").split(b'id="directed-history"', 1)[1].split(b"</section>", 1)[0]
        assert b"SolBlaze and Definity estimate status" in coverage
        assert b"<td>SolBlaze</td><td>No tagged deposit found" in coverage
        assert b"<td>Definity</td><td>No estimate for this period yet" in coverage
        assert b"<td>CLS target</td><td>12.50</td>" in coverage
        assert b"No principal estimate for this epoch" in page
        assert b"<th scope=\"row\">2025-02</th>" in coverage
        assert b"<td>1 event</td>" in coverage and b'<td><span class="status status-absent">Missing</span> no coverage</td>' in coverage
        assert b"Directed deposit" in coverage
        epoch = web.get("/stake?epoch=800").split(b'id="provider-coverage"', 1)[1].split(b"</section>", 1)[0]
        definity = epoch.split(b"<td>Definity", 1)[1].split(b"</tr>", 1)[0]
        assert b"1 wallet event, amount unknown" in definity and b'Not counted</span> not selected' in definity
        assert b"Wallet direction events in this epoch" in epoch
        assert (b'Pilot wallet</td><td>Definity</td><td>Directed deposit</td>'
                b'<td><span class="amount" title="0.000000145">&lt;0.01</span> definSOL</td>') in epoch
        evidence = json.loads(web.get("/download?kind=capital"))
        saved, = evidence["directed_wallet_history"]
        assert saved["events"][0]["target_vote"] == vote
        assert evidence["directed_monthly_coverage"][0]["Definity"] == {"label": "1 event", "events": 1, "gap": True}
        assert all(r["providers"]["Definity"]["direct_active"] is None for r in evidence["epochs"])
        post_and_finish(web, "/settings", "p-wallet-refresh")
        assert calls == queries

        from validator_ledger import practical_directed_estimates
        principal = {800: {"Definity": [dict(wallet=WALLET, basis="Dated pool NAV",
                                           estimated_principal_lamports=125_000_000_000)]}}
        monkeypatch.setattr(practical_directed_estimates, "wallet_estimates", lambda *_, **__: principal)
        page = web.get("/stake?epoch=800")
        assert b'<td><span class="status status-estimated">Estimated</span> principal</td>' in web.get("/stake?view=wallets")
        assert b"Estimated directed principal" in page and b"<td>125.00</td><td>Dated pool NAV</td>" in page
        epoch = page.split(b'id="provider-coverage"', 1)[1].split(b"</section>", 1)[0]
        row = epoch.split(b"<td>Definity", 1)[1].split(b"</tr>", 1)[0]
        cells = row.split(b"</td>")
        # Direct stake stays unknown; the traced 125 SOL is shown with the reason it was not counted.
        assert b"Unknown" in cells[1]
        # Definity is not selected here, so the reason moves into the note.
        assert cells[4].startswith(b'<td><span class="status status-uncounted">Not counted</span> not selected') and b"Your tagged deposits: 125.00 SOL, not counted" in cells[4]
        assert b"Turn on Estimate historical stake gaps" in cells[4]
        details = epoch.split(b"Details and source data", 1)[1]
        assert b"<td>Definity</td><td>125.00</td>" in details
        exported = json.loads(web.get("/download?kind=capital"))
        assert exported["estimated_directed_principal"]["800"]["Definity"][0]["estimated_principal_lamports"] == 125_000_000_000
        assert exported["epochs"][0]["providers"]["Definity"]["direct_active"] is None
