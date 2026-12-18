"""Phase bonds: decoding, events, capture, confirmation and USD per month, all from synthetic data."""
import base64
from datetime import datetime, timezone
from decimal import Decimal as D
from hashlib import sha256

from validator_ledger import phase_bonds
from validator_ledger import practical_phase_bonds as bonds
from validator_ledger.claims import decode58
from validator_ledger.practical_directed_history import RPC_ERRORS
from validator_ledger.practical_stake import save_wallet
from validator_ledger.stake_pools import encode58

from public_accounts import OLD_WALLET, VOTE, WALLET

PROGRAM = "bndADGARNXWHPt1kucaTgd1De47DZt1pKrdWk5R9owM"
IDENTITY = encode58(sha256(b"synthetic validator identity").digest())
BOND = encode58(sha256(b"synthetic bond account").digest())
OTHER = encode58(sha256(b"synthetic other program").digest())
SOL = 1_000_000_000
PROFILE = dict(vote=VOTE, start_month="2026-10", end_month="2026-11")
HISTORY = dict(epochs=[dict(epoch=900, identity=IDENTITY), dict(epoch=901, identity=None)])


def signature(tag):
    return encode58(sha256(tag.encode()).digest() * 2)


def at(day, hour=12, month=10):
    return int(datetime(2026, month, day, hour, 30, tzinfo=timezone.utc).timestamp())


def hour(stamp):
    return stamp // 3600 * 3600


def bond_bytes(wallet=WALLET, identity=IDENTITY, tokens=22_429_696_976):
    return b"\x02" + decode58(wallet) + decode58(identity) + tokens.to_bytes(8, "little") + bytes(17)


def bond_tx(sig, stamp, change, *, payee=None, fee=5000, program=PROGRAM, bond=BOND, wallet=WALLET):
    """A getTransaction jsonParsed reply: the wallet's lamports change by ``change``; ``payee`` gets the rest."""
    keys = [wallet, bond, program] + ([payee] if payee else [])
    pre = [100 * SOL, 2_000_000, 1, 0][:len(keys)]
    post = list(pre)
    post[0] += change
    if payee:
        post[3] += 24_835_062_915
    instruction = dict(programId=program, accounts=[wallet, IDENTITY, bond], data="")
    return dict(slot=1, blockTime=stamp, transaction=dict(signatures=[sig], message=dict(
        accountKeys=[dict(pubkey=k, signer=k == wallet, writable=True) for k in keys], instructions=[instruction])),
        meta=dict(err=None, fee=fee, preBalances=pre, postBalances=post, innerInstructions=[]))


class Chain:
    """Serves synthetic getProgramAccounts, getSignaturesForAddress and getTransaction replies."""

    def __init__(self):
        self.accounts = {IDENTITY: [(BOND, bond_bytes())]}
        self.signatures, self.transactions, self.calls = {}, {}, []
        self.fail = None

    def add(self, tx):
        sig = tx["transaction"]["signatures"][0]
        self.transactions[sig] = tx
        self.signatures.setdefault(BOND, []).insert(0, dict(signature=sig, slot=1, blockTime=tx["blockTime"], err=None))

    def __call__(self, raw, archive, method, params):
        self.calls.append((method, params))
        if self.fail:
            raise self.fail
        if method == "getProgramAccounts":
            assert params[0] == PROGRAM
            assert params[1]["filters"] == [{"dataSize": 90}, {"memcmp": {"offset": 33, "bytes": IDENTITY}}]
            identity = params[1]["filters"][1]["memcmp"]["bytes"]
            return [dict(pubkey=a, account=dict(owner=PROGRAM, data=[base64.b64encode(b).decode(), "base64"]))
                    for a, b in self.accounts.get(identity, [])], "digest"
        if method == "getSignaturesForAddress":
            return list(self.signatures.get(params[0], [])), "digest"
        return self.transactions[params[0]], "digest"


def posted_and_returned(chain, *, post=25 * SOL, refund=25 * SOL + SOL // 10, post_at=None, refund_at=None,
                        payee=None):
    chain.add(bond_tx(signature("post"), post_at or at(5), -post))
    if refund_at is not False:
        change = -5000 if payee else refund
        chain.add(bond_tx(signature("refund"), refund_at or at(10, month=11), change, payee=payee))


def prices(**by_stamp):
    return {hour(stamp): dict(price=str(price), status="observed") for stamp, price in by_stamp.values()}


def test_a_bond_account_decodes_wallet_identity_and_tokens():
    data = bond_bytes()
    assert len(data) == 90
    assert phase_bonds.PROGRAM == PROGRAM
    assert phase_bonds.decode_bond(data) == dict(wallet=WALLET, identity=IDENTITY, tokens=22429696976)
    for bad in (data[:89], b"\x01" + data[1:]):
        try:
            phase_bonds.decode_bond(bad)
        except ValueError:
            continue
        raise AssertionError("A malformed bond account must be refused")
    assert phase_bonds.bond_filters(IDENTITY) == [{"dataSize": 90}, {"memcmp": {"offset": 33, "bytes": IDENTITY}}]


def test_a_posting_and_its_refund_are_the_funding_wallets_whole_change():
    post = bond_tx(signature("post"), at(5), -24_999_617_613)
    refund = bond_tx(signature("refund"), at(10, month=11), 24_835_062_915)
    assert phase_bonds.bond_events(post, BOND, WALLET) == [dict(
        kind="posted", lamports=24_999_617_613, at=at(5), signature=signature("post"), elsewhere=False)]
    assert phase_bonds.bond_events(refund, BOND, WALLET) == [dict(
        kind="returned", lamports=24_835_062_915, at=at(10, month=11), signature=signature("refund"), elsewhere=False)]
    # Another program, or this program without the bond's account, is not a bond event.
    assert phase_bonds.bond_events(bond_tx(signature("x"), at(5), -SOL, program=OTHER), BOND, WALLET) == []
    assert phase_bonds.bond_events(bond_tx(signature("y"), at(5), -SOL, bond=OTHER), BOND, WALLET) == []
    # An inner instruction of the program counts as invoking it.
    inner = bond_tx(signature("inner"), at(5), -SOL, program=OTHER)
    inner["meta"]["innerInstructions"] = [dict(index=0, instructions=[dict(programId=PROGRAM, accounts=[BOND])])]
    assert phase_bonds.bond_events(inner, BOND, WALLET)[0]["lamports"] == SOL


def test_a_refund_paid_elsewhere_is_flagged_not_counted(tmp_path):
    tx = bond_tx(signature("refund"), at(10, month=11), -5000, payee=OLD_WALLET)
    [event] = phase_bonds.bond_events(tx, BOND, WALLET)
    assert event["kind"] == "returned" and event["elsewhere"] is True
    chain = Chain()
    posted_and_returned(chain, payee=OLD_WALLET)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    result = bonds.bond_usd_by_month(tmp_path, PROFILE, prices(p=(at(5), 200), r=(at(10, month=11), 300)))
    assert result == {"2026-10": D("5000")}
    assert result.get("2026-11", D(0)) == 0


def test_an_rpc_failure_leaves_bonds_not_checked(tmp_path):
    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    assert bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain) == dict(found=1, unchecked=False)
    saved = bonds.bonds(tmp_path, VOTE)
    pointer = (bonds._dir(tmp_path, VOTE) / "phase-bonds.json").read_bytes()
    chain.fail = RPC_ERRORS[0]("refused")
    assert bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)["unchecked"] is True
    assert bonds.bonds(tmp_path, VOTE) == saved
    assert (bonds._dir(tmp_path, VOTE) / "phase-bonds.json").read_bytes() == pointer


def test_a_failed_bond_read_is_named_in_the_fetch_message(tmp_path, monkeypatch):
    from validator_ledger import practical_capital_dashboard as page
    from validator_ledger import practical_directed_history

    def refused(body):
        raise OSError("refused")

    monkeypatch.setattr(practical_directed_history, "_read", refused)
    progress = []
    assert page.capture_phase_bonds(tmp_path, PROFILE, HISTORY, lambda *a: progress.append(a[0])) == \
        "Phase bond not checked."
    assert progress == ["Checking for Phase bonds"]
    # Nothing found adds no note.
    monkeypatch.setattr(practical_directed_history, "_read", lambda body: (200, b'{"jsonrpc":"2.0","id":1,"result":[]}'))
    assert page.capture_phase_bonds(tmp_path, PROFILE, HISTORY, lambda *a: None) == ""


def test_a_bond_counts_only_once_confirmed_or_owned(tmp_path):
    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    hourly = prices(p=(at(5), 200))
    [bond] = bonds.bonds(tmp_path, VOTE)
    assert (bond["account"], bond["wallet"], bond["identity"], bond["status"]) == (BOND, WALLET, IDENTITY, "unconfirmed")
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {}
    # A registered wallet whose ownership ends on the posting day (end exclusive) does not confirm it.
    save_wallet(tmp_path, VOTE, dict(address=WALLET, label="Synthetic", ownership_declaration="Synthetic",
                                     start_date="2026-09-01", end_date="2026-10-05"))
    assert bonds.bonds(tmp_path, VOTE)[0]["status"] == "unconfirmed"
    save_wallet(tmp_path, VOTE, dict(address=WALLET, label="Synthetic", ownership_declaration="Synthetic",
                                     start_date="2026-10-05"))
    assert bonds.bonds(tmp_path, VOTE)[0]["status"] == "confirmed"
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000")}
    # A saved choice outranks the wallet register.
    bonds.save_choice(tmp_path, VOTE, BOND, False)
    assert bonds.bonds(tmp_path, VOTE)[0]["status"] == "rejected"
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {}


def test_a_choice_confirms_a_bond_without_a_registered_wallet(tmp_path):
    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    assert bonds.bonds(tmp_path, VOTE)[0]["status"] == "confirmed"
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, prices(p=(at(5), 200))) == {"2026-10": D("5000")}


def test_a_refund_is_valued_at_the_posting_price_up_to_the_posted_amount(tmp_path):
    chain = Chain()
    posted_and_returned(chain)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    result = bonds.bond_usd_by_month(tmp_path, PROFILE, prices(p=(at(5), 200), r=(at(10, month=11), 300)))
    assert result == {"2026-10": D("5000"), "2026-11": -(D("25") * 200 + D("0.1") * 300)}
    assert result["2026-11"] == D("-5030")


def test_a_missing_price_makes_the_deposit_unknown(tmp_path):
    chain = Chain()
    posted_and_returned(chain)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    result = bonds.bond_usd_by_month(tmp_path, PROFILE, prices(r=(at(10, month=11), 300)))
    assert result["2026-10"] is None
    assert result["2026-11"] is None   # the refund up to the posted amount is valued at the posting price


def test_a_bond_posted_before_the_period_counts_only_its_refund(tmp_path):
    november = dict(PROFILE, start_month="2026-11")
    chain = Chain()
    posted_and_returned(chain, refund=25 * SOL)
    bonds.capture_bonds(tmp_path, november, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    hourly = prices(p=(at(5), 200), r=(at(10, month=11), 300))
    assert bonds.bond_usd_by_month(tmp_path, november, hourly) == {"2026-11": D("-5000")}
    other = tmp_path / "unrefunded"
    other.mkdir(mode=0o700)
    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(other, november, HISTORY, call=chain)
    bonds.save_choice(other, VOTE, BOND, True)
    assert bonds.bond_usd_by_month(other, november, hourly) == {}


def test_a_closed_bond_keeps_its_saved_history_and_reads_its_refund(tmp_path):
    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    # Dissolving closes the account, so the lookup no longer lists it; its refund is still read.
    chain.accounts = {}
    chain.add(bond_tx(signature("refund"), at(10, month=11), 25 * SOL))
    assert bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain) == dict(found=1, unchecked=False)
    assert [e["kind"] for e in bonds.bonds(tmp_path, VOTE)[0]["events"]] == ["posted", "returned"]
    reads = [p[0] for m, p in chain.calls if m == "getTransaction"]
    assert reads.count(signature("post")) == 1   # a transaction already read is not read again


def test_the_statement_counts_a_confirmed_bond_unless_the_month_has_its_own_entry(tmp_path, monkeypatch):
    from validator_ledger import practical_finance as finance
    from validator_ledger import practical_market_prices
    from validator_ledger import practical_statement as model

    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    monkeypatch.setattr(practical_market_prices, "snapshot", lambda root, first, last: dict(
        hourly=prices(p=(at(5), 200)), coverage=[], checkpoints={}))
    october = model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))[0]
    assert (october["deposits_usd"], october["deposit_source"]) == (D("5000"), "bond")
    # A typed 0 replaces the bond figure, so the month's expenses leave it out.
    finance.save_month(tmp_path, {"month": "2026-10", "deposits_usd": "0"})
    october = model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))[0]
    assert (october["deposits_usd"], october["deposit_source"], october["known_expenses_usd"]) == (0, "entered", 0)


def test_a_damaged_bond_file_is_named_and_crashes_nothing(tmp_path):
    from validator_ledger import practical_capital_dashboard as page
    from validator_ledger import practical_statement as model

    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    path = bonds._dir(tmp_path, VOTE) / "phase-bonds.json"
    path.write_bytes(b"not json at all")
    rows = model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))
    warning = "The saved file phase-bonds.json couldn’t be read, so Phase bonds aren’t counted."
    assert [r["month"] for r in rows] == ["2026-10", "2026-11"]
    assert all(warning in r["warnings"] and r["deposits_usd"] == 0 for r in rows)
    result = bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    assert result["unchecked"] is True
    assert path.read_bytes() == b"not json at all"
    assert page.capture_phase_bonds(tmp_path, PROFILE, HISTORY, lambda *a: None) == \
        "Phase bond not checked. The saved file phase-bonds.json couldn’t be read."
    assert path.read_bytes() == b"not json at all"


def test_a_transaction_that_keeps_failing_to_parse_makes_its_month_unknown(tmp_path):
    chain = Chain()
    posted_and_returned(chain)
    refund = signature("refund")
    chain.transactions[refund] = dict(garbled=True)
    for _ in range(3):
        assert bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)["unchecked"] is True
    assert [m for m, p in chain.calls if m == "getTransaction" and p[0] == refund] == ["getTransaction"] * 3
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    assert [p[0] for m, p in chain.calls if m == "getTransaction"].count(refund) == 3   # given up after 3
    [bond] = bonds.bonds(tmp_path, VOTE)
    assert bond["unreadable"] == [at(10, month=11)]
    hourly = prices(p=(at(5), 200), r=(at(10, month=11), 300))
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {}   # not confirmed yet: nothing counts
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000"), "2026-11": None}


def test_a_refund_still_queued_leaves_its_month_unknown(tmp_path, monkeypatch):
    from validator_ledger import practical_market_prices
    from validator_ledger import practical_statement as model

    chain = Chain()
    posted_and_returned(chain)
    refund = signature("refund")
    good = chain.transactions[refund]
    chain.transactions[refund] = dict(garbled=True)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)   # one failed parse: the refund stays queued
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    hourly = prices(p=(at(5), 200), r=(at(10, month=11), 300))
    assert bonds.bonds(tmp_path, VOTE)[0]["pending"] == [at(10, month=11)]
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000"), "2026-11": None}
    monkeypatch.setattr(practical_market_prices, "snapshot", lambda root, first, last: dict(
        hourly=hourly, coverage=[], checkpoints={}))
    rows = model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))
    assert [(r["deposits_usd"], "deposits_usd" in r["missing_expenses"]) for r in rows] == \
        [(D("5000"), False), (None, True)]
    # Once read, the refund counts.
    chain.transactions[refund] = good
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000"), "2026-11": D("-5030")}


def test_a_damaged_choices_file_is_named_and_crashes_nothing(tmp_path):
    from validator_ledger import practical_statement as model

    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    path = bonds._dir(tmp_path, VOTE) / "choices.json"
    path.write_bytes(b"{broken")
    rows = model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))
    warning = "The saved file choices.json couldn’t be read, so Phase bonds aren’t counted."
    assert all(warning in r["warnings"] and r["deposits_usd"] == 0 for r in rows)
    try:
        bonds.save_choice(tmp_path, VOTE, BOND, False)
    except bonds.DamagedSave:
        pass
    else:
        raise AssertionError("A damaged choices file must not be overwritten")
    assert path.read_bytes() == b"{broken"


def test_a_refund_of_a_bond_posted_before_the_period_is_priced_from_the_saved_prices(tmp_path, monkeypatch):
    from validator_ledger import practical_market_prices
    from validator_ledger import practical_statement as model

    november = dict(PROFILE, start_month="2026-11")
    chain = Chain()
    posted_and_returned(chain, refund=25 * SOL + SOL // 10)
    bonds.capture_bonds(tmp_path, november, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    saved = {("2026-10", "2026-10"): prices(p=(at(5), 200)), ("2026-11", "2026-11"): prices(r=(at(10, month=11), 300))}
    asked = []

    def snapshot(root, first, last):   # the price cache, one month at a time as the app stores it
        asked.append((first, last))
        return dict(hourly=saved[(first, last)], coverage=[], checkpoints={})

    monkeypatch.setattr(practical_market_prices, "snapshot", snapshot)
    [row] = model.statement(tmp_path, november, model.revenue(tmp_path, november))
    assert row["deposits_usd"] == -(D("25") * 200 + D("0.1") * 300)
    assert asked == [("2026-11", "2026-11"), ("2026-10", "2026-10")]   # the period, then the posting's month


def test_a_workspace_without_bonds_reads_no_bond_state_or_prices(tmp_path, monkeypatch):
    from validator_ledger import practical_market_prices
    from validator_ledger import practical_statement as model

    def unexpected(*args):
        raise AssertionError("No price read is needed without a confirmed bond")

    monkeypatch.setattr(practical_market_prices, "snapshot", unexpected)
    rows = model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))
    assert [r["deposits_usd"] for r in rows] == [0, 0]
    assert not list(tmp_path.rglob("phase-bonds"))
    chain = Chain()
    posted_and_returned(chain, refund_at=False)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)   # found, not confirmed: still no price read
    assert [r["deposits_usd"] for r in model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))] == [0, 0]


def test_a_transaction_without_the_funding_wallet_is_no_refund_elsewhere():
    tx = bond_tx(signature("crank"), at(10, month=11), 0, payee=OLD_WALLET)
    tx["transaction"]["message"]["accountKeys"][0]["pubkey"] = encode58(sha256(b"synthetic crank").digest())
    tx["transaction"]["message"]["instructions"][0]["accounts"][0] = tx["transaction"]["message"]["accountKeys"][0]["pubkey"]
    assert phase_bonds.bond_events(tx, BOND, WALLET) == []
