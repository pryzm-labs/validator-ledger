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
    # Another program, or this program without the bond's account, is never a posting or refund: a wallet loss
    # there is unrecognised, and a gain is nothing.
    for other in (dict(program=OTHER), dict(bond=OTHER)):
        assert [e["kind"] for e in phase_bonds.bond_events(bond_tx(signature("x"), at(5), -SOL, **other), BOND, WALLET)] \
            == ["unrecognised"]
        assert phase_bonds.bond_events(bond_tx(signature("y"), at(5), SOL, **other), BOND, WALLET) == []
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


# The Monthly ledger, through the test server: a synthetic three-month workspace with a bond saved by a capture.
# Posted 25 SOL on 5 February 2025 at 200 USD = 5,000; refunded 25.1 SOL on 10 April 2025, 25 at the posting
# price and 0.1 at 300 USD = -5,030.
FEB_POST = int(datetime(2025, 2, 5, 12, 30, tzinfo=timezone.utc).timestamp())
APR_REFUND = int(datetime(2025, 4, 10, 12, 30, tzinfo=timezone.utc).timestamp())
NOTICE = ("Phase bond found: 25.00 SOL from wallet " + WALLET[:4] + "…" + WALLET[-4:]
          + ", posted 5 February 2025. Count it as a refundable deposit?")
UNCONFIRMED = "Phase bond found, not confirmed"
CONFIRMED = "Phase bond, posted on chain"
DEPOSIT_HEAD = '<th scope="col">Refundable deposits</th>'


def ledger(tmp_path, monkeypatch, web, *, refund=True):
    """A built workspace whose capture found one bond, with hourly prices for its posting and refund."""
    from html import unescape
    from tests.test_monthly_ledger import build
    from validator_ledger import practical_market_prices
    from validator_ledger.dashboard_profile import read_profile

    root = tmp_path / "ledger"
    build(web, root)
    profile = read_profile(root)
    chain = Chain()
    posted_and_returned(chain, post_at=FEB_POST, refund_at=APR_REFUND if refund else False)
    bonds.capture_bonds(root, profile, HISTORY, call=chain)
    hourly = prices(p=(FEB_POST, 200), r=(APR_REFUND, 300))
    monkeypatch.setattr(practical_market_prices, "snapshot", lambda root, first, last: dict(
        hourly=hourly, coverage=[], checkpoints={}))
    return root, profile, lambda: unescape(web.get("/monthly").decode())


def month_row(page, month):
    import re
    return re.search(r'<tr[^>]* id="month-' + month + r'".*?</tr>', page, re.S).group(0)


def breakdown(page):
    return page[page.index('id="expenses"'):page.index('id="labor-scenarios"')]


def breakdown_row(page, month):
    import re
    return re.search(r"<tr><td>" + month + r"</td>.*?</tr>", breakdown(page), re.S).group(0)


def test_a_found_bond_asks_once_and_counts_after_its_mine(tmp_path, monkeypatch):
    from tests.server import local_server
    from tests.test_monthly_ledger import FEBRUARY, cells

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        web.post("/monthly?month=2025-02", "p-month", FEBRUARY)
        before = page()
        assert before.count(NOTICE) == 1 and "It's mine" in before and "Not mine" in before
        assert before.index(NOTICE) < before.index('id="months"')
        # The months it would touch carry the note; nothing is counted yet.
        assert UNCONFIRMED in month_row(before, "2025-02") and UNCONFIRMED in month_row(before, "2025-04")
        assert UNCONFIRMED not in month_row(before, "2025-03")
        assert cells(before, "2025-02")[4].startswith("3,250.00")
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        after = page()
        opened = web.get("/monthly?month=2025-03").decode()
    assert NOTICE not in after and UNCONFIRMED not in after
    # 3,250 of February costs plus the 5,000 bond.
    assert cells(after, "2025-02")[4].startswith("8,250.00")
    assert "5,000.00" in breakdown_row(after, "2025-02") and CONFIRMED in breakdown_row(after, "2025-02")
    assert "-5,030.00" in breakdown_row(after, "2025-04") and CONFIRMED in breakdown_row(after, "2025-04")
    assert "still held" not in after
    assert CONFIRMED not in breakdown_row(after, "2025-03")
    assert bonds.bonds(root, profile["vote"])[0]["status"] == "confirmed"
    assert "Blank uses the Phase bond" not in opened   # March has no bond figure to suggest


def test_the_action_returns_to_the_months(tmp_path, monkeypatch):
    from http.client import HTTPConnection
    from urllib.parse import urlencode
    from tests.server import Forms, local_server

    with local_server(tmp_path / "home") as web:
        ledger(tmp_path, monkeypatch, web)
        fields = dict(Forms(web.get("/monthly")).actions["p-phase-bond"], choice="mine")
        conn = HTTPConnection("127.0.0.1", web.server.server_port, timeout=30)
        try:
            conn.request("POST", "/action", urlencode(fields), {
                "Content-Type": "application/x-www-form-urlencoded", "Authorization": web.authorization,
                "Origin": "http://127.0.0.1:" + str(web.server.server_port)})
            response = conn.getresponse()
            response.read()
        finally:
            conn.close()
    assert (response.status, response.getheader("Location")) == (303, "/monthly#months")


def test_not_mine_hides_the_bond_for_good(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        assert DEPOSIT_HEAD in page()   # an unconfirmed bond is enough to show the column
        web.post("/monthly", "p-phase-bond", dict(choice="not-mine"))
        first, second = page(), page()
    for shown in (first, second):
        assert NOTICE not in shown and UNCONFIRMED not in shown and CONFIRMED not in shown
        assert DEPOSIT_HEAD not in shown
    assert bonds.bonds(root, profile["vote"])[0]["status"] == "rejected"


def test_the_bond_works_without_javascript(tmp_path, monkeypatch):
    import re
    from tests.server import local_server
    from tests.test_monthly_ledger import Controls

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        shown = page()
        form = re.search(r'<form method="post" action="/action"[^>]*>(?:(?!</form>).)*'
                         r'name="action" value="p-phase-bond".*?</form>', shown, re.S).group(0)
        assert '<button type="submit" name="choice" value="mine">It\'s mine</button>' in form
        assert re.search(r'<button type="submit" name="choice" value="not-mine"[^>]*>Not mine</button>', form)
        fields = Controls(form).forms["p-phase-bond"]
        assert {"workspace", "stamp", "token", "revision"} <= set(fields) and fields["account"] == BOND
        # A browser sends the hidden fields and the pressed button's name and value: nothing else is needed.
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
    assert bonds.bonds(root, profile["vote"])[0]["status"] == "confirmed"


def test_a_bond_from_a_registered_wallet_asks_nothing(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        save_wallet(root, profile["vote"], dict(address=WALLET, label="Synthetic", ownership_declaration="Synthetic",
                                                start_date="2025-01-01"))
        shown = page()
    assert NOTICE not in shown and UNCONFIRMED not in shown
    assert "Count it as a refundable deposit?" not in shown   # only the folded list, where it can be undone
    assert "5,000.00" in breakdown_row(shown, "2025-02") and CONFIRMED in breakdown_row(shown, "2025-02")


def test_a_bond_still_held_at_the_period_end_says_so_in_the_last_month(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web, refund=False)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        shown = page()
        opened = web.get("/monthly?month=2025-02").decode()
    assert CONFIRMED + " · still held" in breakdown_row(shown, "2025-04")
    assert "still held" not in breakdown_row(shown, "2025-02") and CONFIRMED in breakdown_row(shown, "2025-02")
    assert "still held" not in breakdown_row(shown, "2025-03")
    # The empty field of the posting month shows the bond figure under it.
    assert "Blank uses the Phase bond: 5,000.00" in opened


def test_a_bond_posted_before_the_period_and_held_says_it_adds_nothing(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web, refund=False)
        before = int(datetime(2025, 1, 20, 12, 30, tzinfo=timezone.utc).timestamp())
        state = bonds._load(root, profile["vote"])
        state["bonds"][BOND]["events"][0]["at"] = before
        bonds._store(root, profile["vote"], state)
        shown = page()
    assert "posted 20 January 2025. Count it as a refundable deposit?" in shown
    assert "Posted before this period, so it adds nothing here." in shown
    assert UNCONFIRMED not in shown


def test_a_refund_paid_elsewhere_is_named_in_the_notice(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web, refund=False)
        state = bonds._load(root, profile["vote"])
        state["bonds"][BOND]["events"].append(dict(kind="returned", lamports=0, at=APR_REFUND, signature="x",
                                                   elsewhere=True))
        bonds._store(root, profile["vote"], state)
        shown = page()
    assert NOTICE in shown
    assert "Its refund was paid to another wallet; enter it by hand if it was yours." in shown
    assert UNCONFIRMED not in month_row(shown, "2025-04")   # a refund to another wallet touches nothing here


def test_an_unknown_bond_account_is_refused(tmp_path, monkeypatch):
    from html import unescape
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        answer = web.post("/monthly", "p-phase-bond", dict(account=OTHER, choice="mine"), expected=400).decode()
        assert "Choose a Phase bond shown on this page." in answer
        answer = web.post("/monthly", "p-phase-bond", dict(choice="maybe"), expected=400).decode()
        assert "Choose It's mine or Not mine." in unescape(answer)
    assert not (bonds._dir(root, profile["vote"]) / "choices.json").exists()
    assert bonds.bonds(root, profile["vote"])[0]["status"] == "unconfirmed"


def test_a_damaged_choices_file_shows_an_error_and_is_kept(tmp_path, monkeypatch):
    from tests.server import Forms, local_server
    from validator_ledger import practical_forms

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        fields = dict(Forms(web.get("/monthly")).actions["p-phase-bond"], choice="mine")
        path = bonds._dir(root, profile["vote"]) / "choices.json"
        path.write_bytes(b"{broken")
        assert NOTICE not in page()   # the page still opens, without the notice
        fields["stamp"] = practical_forms.record_stamp(root, profile, "p-phase-bond")
        origin = "http://127.0.0.1:" + str(web.server.server_port)
        from urllib.parse import urlencode
        status, answer = web.request("POST", "/action", urlencode(fields), {
            "Content-Type": "application/x-www-form-urlencoded", "Origin": origin})
    assert status == 400
    assert "The saved file choices.json couldn’t be read" in answer.decode()
    assert path.read_bytes() == b"{broken"


def test_a_confirmed_bond_without_a_price_shows_as_missing_everywhere(tmp_path, monkeypatch):
    import csv
    import io
    from tests.server import local_server
    from tests.test_monthly_ledger import FEBRUARY, cells
    from validator_ledger import practical_market_prices

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        web.post("/monthly?month=2025-02", "p-month", FEBRUARY)
        # No stored close for the posting or refund hour.
        monkeypatch.setattr(practical_market_prices, "snapshot", lambda root, first, last: dict(
            hourly={}, coverage=[], checkpoints={}))
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        monthly, overview = page(), unescape_page(web.get("/overview"))
        download = list(csv.DictReader(io.StringIO(web.get("/download?kind=monthly").decode())))
    february = cells(monthly, "2025-02")
    assert february[5].startswith("—")   # Operating PnL is unknown, never a number
    assert "Missing Refundable deposits" in month_row(monthly, "2025-02")
    assert "Refundable deposits" in overview
    row = next(r for r in download if r["month"] == "2025-02")
    assert row["operating_surplus_usd"] == "" and "Refundable deposits" in row["gaps"]
    assert CONFIRMED in breakdown_row(monthly, "2025-02")


def test_a_bond_month_that_nets_to_zero_still_names_the_bond(tmp_path, monkeypatch):
    from tests.server import local_server
    from validator_ledger import practical_market_prices

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web, refund=False)
        state = bonds._load(root, profile["vote"])
        refund = int(datetime(2025, 2, 20, 12, 30, tzinfo=timezone.utc).timestamp())
        state["bonds"][BOND]["events"].append(dict(kind="returned", lamports=25 * SOL, at=refund, signature="r",
                                                   elsewhere=False))
        bonds._store(root, profile["vote"], state)
        hourly = prices(p=(FEB_POST, 200), r=(refund, 300))   # the refund is valued at the posting price: 0 net
        monkeypatch.setattr(practical_market_prices, "snapshot", lambda root, first, last: dict(
            hourly=hourly, coverage=[], checkpoints={}))
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        shown = page()
    assert "0.00" in breakdown_row(shown, "2025-02") and CONFIRMED in breakdown_row(shown, "2025-02")


def unescape_page(body):
    from html import unescape
    return unescape(body.decode())


# Classification stays conservative until checked against real bond transactions: only the bond's first wallet loss
# through the program is the posting. Any other wallet loss is unrecognised: never a second posting, and its month
# is unknown for a confirmed bond.
NEW_ACCOUNT = encode58(sha256(b"synthetic new account").digest())
TOKEN_ACCOUNT = encode58(sha256(b"synthetic wsol token account").digest())


def shaped_tx(sig, stamp, changes, *, fee=5000):
    """A transaction in which the bond program acts on the bond; ``changes`` maps accounts to their lamport change."""
    keys = [WALLET, BOND, PROGRAM, *[k for k in changes if k not in (WALLET, BOND, PROGRAM)]]
    pre = [100 * SOL, 2_000_000, 1] + [10 * SOL] * (len(keys) - 3)
    post = [p + changes.get(k, 0) for k, p in zip(keys, pre)]
    instruction = dict(programId=PROGRAM, accounts=[WALLET, IDENTITY, BOND])
    return dict(slot=1, blockTime=stamp, transaction=dict(signatures=[sig], message=dict(
        accountKeys=[dict(pubkey=k, signer=k == WALLET, writable=True) for k in keys], instructions=[instruction])),
        meta=dict(err=None, fee=fee, preBalances=pre, postBalances=post, innerInstructions=[]))


def confirmed_bond(tmp_path, *later):
    """A bond posted for 25 SOL on 5 October at 200 USD, then ``later`` transactions, confirmed by its operator."""
    chain = Chain()
    chain.add(bond_tx(signature("post"), at(5), -25 * SOL))
    for tx in later:
        chain.add(tx)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    return bonds.bonds(tmp_path, VOTE)[0]


def test_a_dissolve_that_also_funds_a_new_account_is_not_a_second_posting(tmp_path):
    # The refund of 25 SOL arrives, but the wallet also funds a new account with 30 SOL: 5 SOL net out.
    dissolve = shaped_tx(signature("dissolve"), at(10, month=11), {WALLET: 25 * SOL - 30 * SOL - 5000,
                                                                    NEW_ACCOUNT: 30 * SOL})
    bond = confirmed_bond(tmp_path, dissolve)
    assert [(e["kind"], e["signature"]) for e in bond["events"]] == [
        ("posted", signature("post")), ("unrecognised", signature("dissolve"))]
    hourly = prices(p=(at(5), 200), r=(at(10, month=11), 300))
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000"), "2026-11": None}
    assert bonds.bond_lamports_by_month(tmp_path, PROFILE) == {"2026-10": 25 * SOL, "2026-11": None}


def test_an_exit_whose_swap_leaves_wsol_in_a_token_account_is_unrecognised(tmp_path):
    # The exit swaps into wSOL that lands in a new token account: the wallet pays its rent and gains no lamports.
    rent = 2_039_280
    exit_tx = shaped_tx(signature("exit"), at(10, month=11), {WALLET: -rent - 5000, TOKEN_ACCOUNT: 25 * SOL + rent})
    [raw] = phase_bonds.bond_events(exit_tx, BOND, WALLET)
    assert raw["elsewhere"] is False   # the wallet lost more than its fee: not a refund paid elsewhere
    bond = confirmed_bond(tmp_path, exit_tx)
    assert [e["kind"] for e in bond["events"]] == ["posted", "unrecognised"]
    hourly = prices(p=(at(5), 200), r=(at(10, month=11), 300))
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000"), "2026-11": None}


def test_a_clean_refund_counts_back_at_the_posting_price(tmp_path):
    refund = shaped_tx(signature("refund"), at(10, month=11), {WALLET: 25 * SOL - 5000})
    bond = confirmed_bond(tmp_path, refund)
    assert [(e["kind"], e["lamports"]) for e in bond["events"]] == [("posted", 25 * SOL), ("returned", 25 * SOL - 5000)]
    hourly = prices(p=(at(5), 200), r=(at(10, month=11), 300))
    # 24.999995 SOL back at the posting price of 200 USD.
    assert bonds.bond_usd_by_month(tmp_path, PROFILE, hourly) == {"2026-10": D("5000"), "2026-11": D("-4999.999")}
    assert bonds.bond_lamports_by_month(tmp_path, PROFILE) == {"2026-10": 25 * SOL, "2026-11": -(25 * SOL - 5000)}


def test_a_later_wallet_loss_without_the_program_is_unrecognised():
    tx = bond_tx(signature("x"), at(5), -SOL, program=OTHER)
    assert [e["kind"] for e in phase_bonds.bond_events(tx, BOND, WALLET)] == ["unrecognised"]
    # A loss of the fee alone is nothing.
    assert phase_bonds.bond_events(bond_tx(signature("y"), at(5), -5000, program=OTHER), BOND, WALLET) == []


def test_the_posting_is_the_first_in_history_order_when_block_times_tie(tmp_path):
    # Same block time: the signature history lists the newer first, so the first one added is the older.
    chain = Chain()
    chain.add(bond_tx(signature("first"), at(5), -25 * SOL))
    chain.add(bond_tx(signature("second"), at(5), -7 * SOL))
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    events = bonds.bonds(tmp_path, VOTE)[0]["events"]
    assert [(e["kind"], e["lamports"]) for e in events] == [("posted", 25 * SOL), ("unrecognised", 7 * SOL)]


def test_bond_lamports_count_confirmed_bonds_in_the_period_only(tmp_path):
    chain = Chain()
    posted_and_returned(chain, refund=25 * SOL)
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    assert bonds.bond_lamports_by_month(tmp_path, PROFILE) == {}   # not confirmed
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    assert bonds.bond_lamports_by_month(tmp_path, dict(PROFILE, start_month="2026-11")) == {"2026-11": -25 * SOL}
    assert bonds.bond_lamports_by_month(tmp_path / "empty", PROFILE) == {}


def test_the_sol_return_counts_a_refunded_bond_as_its_lamports_not_its_usd(tmp_path, monkeypatch):
    from validator_ledger import practical_capital as capital
    from validator_ledger import practical_finance as finance
    from validator_ledger import practical_market_prices
    from validator_ledger import practical_statement as model

    # 25 SOL put up with a 5,000 lamport fee in October at 200 USD, 25 SOL back less the fee in November at 300 USD.
    chain = Chain()
    chain.add(bond_tx(signature("post"), at(5), -(25 * SOL + 5000)))
    chain.add(bond_tx(signature("refund"), at(10, month=11), 25 * SOL - 5000))
    bonds.capture_bonds(tmp_path, PROFILE, HISTORY, call=chain)
    bonds.save_choice(tmp_path, VOTE, BOND, True)
    monkeypatch.setattr(practical_market_prices, "snapshot", lambda root, first, last: dict(
        hourly=prices(p=(at(5), 200), r=(at(10, month=11), 300)), coverage=[], checkpoints={}))
    for month in ("2026-10", "2026-11"):
        finance.save_month(tmp_path, dict(month=month, mainnet_usd="100", testnet_usd="0", management_usd="0",
                                          rpc_software_usd="0", other_usd="0"))
    rows = [dict(r, net=10 * SOL) for r in model.statement(tmp_path, PROFILE, model.revenue(tmp_path, PROFILE))]
    assert [(r["deposits_usd"], r["deposit_source"]) for r in rows] == [(D("5000.001"), "bond"), (D("-4999.999"), "bond")]

    def close(month, price):
        stamp = int(datetime(2026, int(month[5:]), 28, tzinfo=timezone.utc).timestamp())
        return {"SOL": dict(observed_at=stamp, price=price, status="observed", method="Close")}

    history = dict(epochs=[], market_prices=dict(checkpoints={"2026-10": close("2026-10", "200"),
                                                              "2026-11": close("2026-11", "300")}))
    october, november = capital.performance(tmp_path, PROFILE, history, baseline=rows,
                                            include_attribution=False)["months"]
    # The other costs convert at each month's rate; the bond counts its own lamports.
    assert october["operating_surplus_sol"] == 10 - D(100) / 200 - D("25.000005")
    assert november["operating_surplus_sol"] == 10 - D(100) / 300 + D("24.999995")
    # Over the two months the bond costs its fees only, not the 8.33 SOL its USD figures would convert to.
    bond_effect = (october["operating_surplus_sol"] + november["operating_surplus_sol"]) - (20 - D(100) / 200 - D(100) / 300)
    assert bond_effect == D("-0.00001")


def test_the_sol_return_keeps_an_unknown_bond_month_unknown_and_a_typed_deposit_in_usd():
    from validator_ledger import practical_capital as capital

    fixing = dict(usd_per_sol=D(200))
    bond_month = dict(net=10 * SOL, known_expenses_usd=D(5100), missing_expenses=[], labor_value_usd=None,
                      deposits_usd=D(5000), deposit_source="bond")
    assert capital._validator_returns_sol(bond_month, fixing, None, bond_lamports=None)["operating_surplus_sol"] is None
    assert capital._validator_returns_sol(bond_month, fixing, None, bond_lamports=25 * SOL)["operating_surplus_sol"] \
        == 10 - D("0.5") - 25
    # An unpriced bond month whose lamports are known still has a SOL figure.
    unpriced = dict(bond_month, known_expenses_usd=D(100), deposits_usd=None, missing_expenses=["deposits_usd"])
    assert capital._validator_returns_sol(unpriced, fixing, None, bond_lamports=25 * SOL)["operating_surplus_sol"] \
        == 10 - D("0.5") - 25
    typed = dict(bond_month, deposit_source="entered")
    assert capital._validator_returns_sol(typed, fixing, None, bond_lamports=25 * SOL)["operating_surplus_sol"] \
        == 10 - D(5100) / 200


# The Phase bonds area on the Monthly ledger: one place for the question, the check, damaged files and the list.
ELSEWHERE_NOTE = "Refund paid to another wallet, not counted"
NOT_CHECKED = "Phase bond not checked."
SHORT = WALLET[:4] + "…" + WALLET[-4:]


def area(page):
    """The Phase bonds area, which sits above the Months table."""
    start = page.index('id="phase-bonds"')
    assert start < page.index('id="months"')
    return page[start:page.index('id="months"')]


def bond_list(page):
    """The folded list of every found bond, with the page's other details after the results."""
    start = page.rindex("<details", 0, page.index('id="phase-bond-list"'))
    assert page.index('id="months"') < start
    return page[start:page.index("</details>", start)]


def add_elsewhere_refund(root, profile):
    state = bonds._load(root, profile["vote"])
    state["bonds"][BOND]["events"].append(dict(kind="returned", lamports=25 * SOL, at=APR_REFUND, signature="x",
                                               elsewhere=True))
    bonds._store(root, profile["vote"], state)


def test_a_confirmed_bond_whose_refund_went_elsewhere_says_so(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web, refund=False)
        add_elsewhere_refund(root, profile)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        shown = page()
    assert NOTICE not in shown
    assert ("Phase bond from wallet " + SHORT + ": its refund was paid to another wallet; enter it by hand if it was "
            "yours.") in area(shown)
    assert ELSEWHERE_NOTE in breakdown_row(shown, "2025-04")
    # The wallet never got it back, so the bond is still held at the period's end.
    assert CONFIRMED + " · still held" in breakdown_row(shown, "2025-04")
    assert ELSEWHERE_NOTE not in breakdown_row(shown, "2025-02")


def test_a_workspace_never_checked_shows_no_bond_area(tmp_path, monkeypatch):
    from html import unescape
    from tests.server import local_server
    from tests.test_monthly_ledger import build

    import shutil
    from validator_ledger.dashboard_profile import read_profile

    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)   # the build's fetch checks for bonds and finds none
        found_none = unescape(web.get("/monthly").decode())
        shutil.rmtree(bonds._dir(root, read_profile(root)["vote"]))
        never = unescape(web.get("/monthly").decode())
    for shown in (found_none, never):
        assert 'id="phase-bonds"' not in shown and "Phase bond" not in shown and 'id="phase-bond-list"' not in shown


def test_a_refused_first_check_says_not_checked(tmp_path, monkeypatch):
    import shutil
    from html import unescape
    from tests.server import local_server
    from tests.test_monthly_ledger import build
    from validator_ledger.dashboard_profile import read_profile

    with local_server(tmp_path / "home") as web:
        root = tmp_path / "ledger"
        build(web, root)
        chain = Chain()
        chain.fail = RPC_ERRORS[0]("refused")
        vote = read_profile(root)["vote"]
        shutil.rmtree(bonds._dir(root, vote))   # no bond state saved before
        assert bonds.capture_bonds(root, read_profile(root), HISTORY, call=chain)["unchecked"] is True
        assert not bonds.saved(root, vote)
        shown = unescape(web.get("/monthly").decode())
        # A later check that works clears it.
        chain.fail = None
        chain.accounts = {}
        bonds.capture_bonds(root, read_profile(root), HISTORY, call=chain)
        cleared = unescape(web.get("/monthly").decode())
    assert NOT_CHECKED + " The chain couldn’t be read." in area(shown)
    assert NOT_CHECKED not in cleared
    record = (bonds._dir(root, vote) / "check.json").read_text()
    assert "lamports" not in record and "SOL" not in record   # the time and the outcome only


def test_a_refused_later_check_keeps_the_saved_bonds_and_says_not_checked(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        assert NOT_CHECKED not in page()
        chain = Chain()
        chain.fail = RPC_ERRORS[0]("refused")
        bonds.capture_bonds(root, profile, HISTORY, call=chain)
        shown = page()
    assert NOT_CHECKED + " The chain couldn’t be read." in area(shown)
    assert NOTICE in area(shown)


def test_damaged_bond_files_are_named_in_the_bond_area(tmp_path, monkeypatch):
    from tests.server import local_server

    for name in ("phase-bonds.json", "choices.json"):
        with local_server(tmp_path / name / "home") as web:
            root, profile, page = ledger(tmp_path / name, monkeypatch, web)
            web.post("/monthly", "p-phase-bond", dict(choice="mine"))
            (bonds._dir(root, profile["vote"]) / name).write_bytes(b"{broken")
            shown = page()
        assert f"The saved file {name} couldn’t be read, so Phase bonds aren’t counted." in area(shown)
        assert CONFIRMED not in shown


def test_the_bond_list_changes_a_rejected_bond_to_mine_and_back(tmp_path, monkeypatch):
    from tests.server import local_server
    from tests.test_monthly_ledger import FEBRUARY, cells

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        web.post("/monthly?month=2025-02", "p-month", FEBRUARY)
        web.post("/monthly", "p-phase-bond", dict(choice="not-mine"))
        rejected = page()
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        mine = page()
        web.post("/monthly", "p-phase-bond", dict(choice="not-mine"))
        again = page()
    listed = bond_list(rejected)
    assert "Phase bonds" in listed and "<details" in listed and " open" not in listed[:listed.index(">")]
    for text in (SHORT, "5 February 2025", "25.00 SOL", "Not counted", "It's mine"):
        assert text in listed
    assert "Not mine" not in listed
    assert cells(rejected, "2025-02")[4].startswith("3,250.00")
    assert "Counted" in bond_list(mine) and "Not mine" in bond_list(mine) and "It's mine" not in bond_list(mine)
    assert cells(mine, "2025-02")[4].startswith("8,250.00")
    assert "-5,030.00" in breakdown_row(mine, "2025-04")
    assert cells(again, "2025-02")[4].startswith("3,250.00")
    assert bonds.bonds(root, profile["vote"])[0]["status"] == "rejected"


def test_a_bond_counted_from_a_registered_wallet_can_be_marked_not_mine(tmp_path, monkeypatch):
    import re
    from tests.server import local_server
    from tests.test_monthly_ledger import Controls

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        save_wallet(root, profile["vote"], dict(address=WALLET, label="Synthetic", ownership_declaration="Synthetic",
                                                start_date="2025-01-01"))
        shown = page()
        form = re.search(r'<form method="post" action="/action"[^>]*>(?:(?!</form>).)*'
                         r'name="action" value="p-phase-bond".*?</form>', bond_list(shown), re.S).group(0)
        assert Controls(form).forms["p-phase-bond"]["account"] == BOND
        web.post("/monthly", "p-phase-bond", dict(choice="not-mine"))
        after = page()
    assert "Counted: wallet registered as yours" in bond_list(shown)
    assert re.search(r'<button type="submit" name="choice" value="not-mine"[^>]*>Not mine</button>', form)
    assert "5,000.00" not in breakdown(after) and CONFIRMED not in after
    assert "Not counted" in bond_list(after)


def test_a_month_with_its_own_deposit_has_no_unconfirmed_note(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        web.post("/monthly?month=2025-02", "p-month", dict(deposits_usd="100"))
        shown = page()
    assert UNCONFIRMED not in month_row(shown, "2025-02")
    assert UNCONFIRMED in month_row(shown, "2025-04")


def test_an_unrecognised_bond_transaction_is_named_in_its_month(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web, refund=False)
        state = bonds._load(root, profile["vote"])
        state["bonds"][BOND]["events"].append(dict(kind="posted", lamports=3 * SOL, at=APR_REFUND, signature="u",
                                                   elsewhere=False))
        bonds._store(root, profile["vote"], state)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        shown = page()
    assert "Phase bond transaction not recognised" in breakdown_row(shown, "2025-04")
    import re
    deposit = re.findall(r"<td>(.*?)</td>", breakdown_row(shown, "2025-04"), re.S)[6]
    assert deposit.startswith('<span class="muted" aria-label="Unavailable">—</span>')   # unknown, never a number
    assert "Phase bond transaction not recognised" not in breakdown_row(shown, "2025-02")


def test_the_printed_operating_inputs_include_the_deposit(tmp_path, monkeypatch):
    import re
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        ledger(tmp_path, monkeypatch, web)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        printed = unescape_page(web.get("/download?kind=print"))
    inputs = printed[printed.index("<h2>Operating inputs · USD</h2>"):]
    inputs = inputs[:inputs.index("</table>")]
    heads = re.findall(r'<th scope="col">(.*?)</th>', inputs)
    assert heads.index("Refundable deposits (USD)") == heads.index("Other operating expenses (USD)") + 1
    february = re.search(r"<tr><td>2025-02</td>.*?</tr>", inputs, re.S).group(0)
    assert "5,000" in february


def test_the_input_receipt_pins_the_bond_evidence_and_choices(tmp_path, monkeypatch):
    import csv
    import io
    import json
    from tests.server import local_server

    def receipt(web):
        rows = list(csv.DictReader(io.StringIO(web.get("/download?kind=monthly").decode())))
        return rows[0]["input_receipt"]

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        web.post("/monthly", "p-phase-bond", dict(choice="not-mine"))
        rejected = receipt(web)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        mine = receipt(web)
    assert rejected != mine
    pinned = json.loads((root / "practical-statements" / mine).read_text())["phase_bonds"]
    assert pinned["choices"] == {BOND: True}
    [bond] = pinned["bonds"]
    assert [(e["signature"], e["evidence"]) for e in bond["events"]] == [(signature("post"), "digest"),
                                                                       (signature("refund"), "digest")]
    assert (bond["account"], bond["pending"], bond["unreadable"]) == (BOND, [], [])


def test_a_public_example_never_checks_for_bonds(tmp_path, monkeypatch):
    from validator_ledger import practical_capital_dashboard as page

    def unexpected(*args, **kwargs):
        raise AssertionError("A public example reads no Phase bonds")

    monkeypatch.setattr(bonds, "capture_bonds", unexpected)
    progress = []
    assert page.capture_phase_bonds(tmp_path, dict(PROFILE, public_example=True), HISTORY, progress.append) == ""
    assert progress == [] and not list(tmp_path.rglob("phase-bonds"))


def attention_panel(web):
    from html import unescape
    page = unescape(web.get("/overview").decode())
    if 'id="needs-attention"' not in page:
        return ""
    start = page.index('id="needs-attention"')
    return page[start:page.index("</section>", start)]


BOND_ITEM = "A Phase bond was found. Confirm whether it’s yours."


def test_a_found_bond_waiting_for_an_answer_is_on_the_overview(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        ledger(tmp_path, monkeypatch, web)
        waiting = attention_panel(web)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        answered = attention_panel(web)
    assert BOND_ITEM in waiting and 'href="/monthly#phase-bonds"' in waiting and "Review Phase bonds" in waiting
    assert waiting.index("attention-action") < waiting.index(BOND_ITEM)   # an action, counted in the title
    assert BOND_ITEM not in answered


def test_a_failed_bond_check_and_a_damaged_bond_file_are_on_the_overview(tmp_path, monkeypatch):
    from tests.server import local_server

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        web.post("/monthly", "p-phase-bond", dict(choice="mine"))
        chain = Chain()
        chain.fail = RPC_ERRORS[0]("refused")
        bonds.capture_bonds(root, profile, HISTORY, call=chain)
        failed = attention_panel(web)
        (bonds._dir(root, profile["vote"]) / "choices.json").write_bytes(b"{broken")
        damaged = attention_panel(web)
    assert "Phase bonds weren’t checked in the last fetch." in failed and 'href="/settings#retrieval"' in failed
    assert "The saved file choices.json couldn’t be read, so Phase bonds aren’t counted." in damaged
    assert 'href="/monthly#phase-bonds"' in damaged


def test_a_public_example_lists_no_bond_items(tmp_path, monkeypatch):
    from tests.server import local_server
    from validator_ledger.dashboard_profile import read_profile, write_profile

    with local_server(tmp_path / "home") as web:
        root, profile, page = ledger(tmp_path, monkeypatch, web)
        write_profile(root, {**read_profile(root), "public_example": True})
        shown = attention_panel(web)
    assert "Phase bond" not in shown
