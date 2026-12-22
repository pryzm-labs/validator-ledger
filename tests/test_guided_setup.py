"""Guided setup: from a vote account to the first result, through the local dashboard."""
from html import unescape
from threading import Event, Thread

import pytest

from tests.public_accounts import MARKET, OLD_WALLET, WALLET
from tests.server import Forms, local_server
from tests.test_dashboard import MONTH, add_and_finish, finish_job, synthetic_sources
from validator_ledger import practical_finance as finance
from validator_ledger import practical_revenue, practical_setup, practical_stake, validator_info
from validator_ledger import practical_setup_steps as steps
from validator_ledger.dashboard_profile import VOTES, InputError, read_profile, write_profile
from validator_ledger.dashboard_validators import read_list

KURASH, CHORUS = VOTES["public-kurash"], VOTES["public-chorus"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    from validator_ledger import svt
    monkeypatch.setattr(svt, "credential", lambda *a: None)      # never look for a key file
    monkeypatch.setattr(practical_revenue, "capture_history", lambda *a, **k: [])
    monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)


def test_startup_names_the_password_file_and_never_the_password(tmp_path, monkeypatch, capsys):
    from validator_ledger import dashboard_http
    home, seen = tmp_path / "home", []

    def stop(server):
        seen.append((home / "dashboard-access.txt").read_text().strip())
        raise KeyboardInterrupt

    monkeypatch.setattr(dashboard_http.Server, "serve_forever", stop)
    dashboard_http.serve(home, 0)
    printed = capsys.readouterr().out
    assert f"Sign in as ledger with the password in {home.resolve() / 'dashboard-access.txt'}" in printed
    assert "Open http://127.0.0.1:" in printed
    assert seen[0] and seen[0] not in printed


def test_the_wallet_form_explains_the_declaration_and_the_date(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        page = unescape(web.get("/stake?view=wallets").decode())
    assert "How you know this wallet is yours, for example “my staking wallet”." in page
    assert "Stake isn’t counted without an Owned from date." in page
    for name, hint in (("ownership_declaration", "declaration-hint"), ("start_date", "owned-from-hint")):
        control = page.split(f'name="{name}"')[1].split(">")[0]
        assert f'aria-describedby="{hint}"' in control and f'id="{hint}"' in page


FOUND = dict(state="vote", name="Northwind Validator", identity=CHORUS, name_read=True)


def checked(monkeypatch, **changes):
    result = dict(FOUND, **changes)
    monkeypatch.setattr(validator_info, "check", lambda vote: result)


def confirm(web, **fields):
    web.post("/setup", "practical-check", dict(vote=KURASH, **fields))
    return web.get("/setup?step=confirm")


def test_period_choices():
    choose = practical_setup.period_choice
    typed = dict(start_month="2024-11", end_month="2025-03")
    assert choose(dict(typed, period="last"), "2026-01") == ("2026-01", "2026-01")
    assert choose(dict(typed, period="twelve"), "2026-01") == ("2025-02", "2026-01")
    assert choose(dict(typed, period="twelve"), "2025-12") == ("2025-01", "2025-12")
    assert choose(dict(typed, period="custom"), "2026-01") == ("2024-11", "2025-03")
    for refused in (dict(typed, period="custom", end_month="2026-02"), dict(typed, period="custom", start_month="2025-04"),
                    dict(typed, period="custom", start_month=""), dict(typed, period="someday")):
        with pytest.raises(InputError):
            choose(refused, "2026-01")


@pytest.mark.parametrize("entered, shown", [
    ({}, "last"), (dict(start_month="2026-01", end_month="2026-01"), "last"),
    (dict(start_month="2025-02", end_month="2026-01"), "twelve"), (dict(start_month="2024-11", end_month="2025-03"), "custom"),
    (dict(period="custom", start_month="2026-01", end_month="2026-01"), "last"), (dict(period="twelve"), "twelve")])
def test_the_period_shows_as_it_was_chosen(entered, shown):
    page = practical_setup.check_form(entered, "2026-01")
    assert [v for v in ("last", "twelve", "custom") if f'value="{v}" checked' in page] == [shown]


@pytest.mark.parametrize("result, sentence, create, again", [
    ({}, "Northwind Validator", "Fetch history", False),
    (dict(name=None), "This is a vote account. It has no published name.", "Fetch history", False),
    (dict(name=None, name_read=False), "This is a vote account. Its published name couldn’t be read.", "Fetch history", False),
    (dict(state="other", name=None, identity=None),
     "This is not a vote account. Check that you haven’t entered a wallet or identity address.", None, False),
    (dict(state="missing", name=None, identity=None), "No account was found at this address.",
     "Continue without checking", False),
    (dict(state="unreachable", name=None, identity=None), "The address couldn’t be checked just now.",
     "Continue without checking", True),
])
def test_each_check_result_and_its_choices(tmp_path, monkeypatch, result, sentence, create, again):
    checked(monkeypatch, **result)
    with local_server(tmp_path / "home", require_login=False) as web:
        body = confirm(web)
        page, forms = unescape(body.decode()), Forms(body).actions
    assert sentence in page and KURASH in page
    for label in ("Fetch history", "Continue without checking"):
        assert (f">{label}</button>" in page) == (label == create)
    assert ("practical-create" in forms) == (create is not None)
    assert (">Try again</button>" in page) == again
    assert ("practical-check" in forms) == (again or create is None)
    assert "<img" not in page                      # the icon's site is not contacted before the validator is confirmed
    if result == {}:
        assert CHORUS in page


def test_nothing_is_written_before_fetch_history(tmp_path, monkeypatch):
    checked(monkeypatch)
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        before = sorted(path.name for path in home.rglob("*"))
        confirm(web, name="Harbor", directory=str(tmp_path / "elsewhere"))
        assert read_list(home) == [] and not (home / "validators").exists() and not (tmp_path / "elsewhere").exists()
        assert sorted(path.name for path in home.rglob("*")) == before


def test_the_check_does_not_hold_the_dashboard(tmp_path, monkeypatch):
    asked, release = Event(), Event()

    def slow(vote):
        asked.set()
        assert release.wait(20)
        return FOUND

    monkeypatch.setattr(validator_info, "check", slow)
    with local_server(tmp_path / "home", require_login=False) as web:
        sent = Thread(target=web.post, args=("/setup", "practical-check", dict(vote=KURASH)))
        sent.start()
        try:
            assert asked.wait(10)
            assert b"Add a validator" in web.get("/validators")
        finally:
            release.set()
            sent.join()


@pytest.mark.parametrize("then", ["check", "create"])
def test_an_abandoned_slow_check_never_replaces_a_newer_one(tmp_path, monkeypatch, then):
    asked, release, landed = Event(), Event(), []

    def check(vote):
        if vote == CHORUS:
            asked.set()
            assert release.wait(20)
        return dict(FOUND, name="Slow Validator" if vote == CHORUS else "Northwind Validator")

    monkeypatch.setattr(validator_info, "check", check)
    with local_server(tmp_path / "home", require_login=False) as web:
        app = web.server.app
        fields = {**Forms(web.get("/setup")).actions["practical-check"], "vote": CHORUS}
        slow = Thread(target=lambda: landed.append(app.apply(fields, {})))
        slow.start()
        try:
            assert asked.wait(10)
            newer = confirm(web, period="custom", start_month=MONTH, end_month=MONTH).decode()
            assert "Northwind Validator" in newer
            if then == "create":
                web.post("/setup?step=confirm", "practical-create")
                finish_job(web, app.root)
        finally:
            release.set()
            slow.join()
        assert landed == ["/setup"]              # the old request doesn't open a confirmation for another address
        page = web.get("/setup?step=confirm").decode()
        assert "Slow Validator" not in page and ("Northwind Validator" in page) == (then == "check")


def test_change_keeps_what_was_typed(tmp_path, monkeypatch):
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        page = confirm(web, name="Harbor", period="custom", start_month="2024-11", end_month="2025-01").decode()
        assert 'href="/setup?step=edit"' in page and "Nov 2024 – Jan 2025" in page
        page = web.get("/setup?step=edit").decode()
        for value in ("Harbor", KURASH, "2024-11", "2025-01"):
            assert f'value="{value}"' in page
        assert 'value="custom" checked' in page
        assert "Harbor" not in web.get("/setup").decode()


def test_last_month_is_the_default_period(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        page = web.get("/setup").decode()
    assert 'value="last" checked' in page and page.count(" checked") == 1
    assert 'data-busy="Checking the address…"' in page and ">Check validator</button>" in page


def test_a_lost_confirmation_shows_an_empty_first_step(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        forms = Forms(web.get("/setup?step=confirm")).actions
        assert "practical-check" in forms and "practical-create" not in forms


def test_a_listed_vote_account_is_pointed_out(tmp_path, monkeypatch):
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        page = confirm(web).decode()
        assert "This validator is already in your list." in page and 'href="/validators"' in page
        assert ">Fetch history</button>" in page
        web.post("/setup", "practical-check", dict(vote=CHORUS))
        assert "already in your list" not in web.get("/setup?step=confirm").decode()


def test_the_first_page_never_calls_the_keys_optional(tmp_path, monkeypatch):
    from validator_ledger import keys
    with local_server(tmp_path / "home", require_login=False) as web:
        monkeypatch.setattr(keys, "problems", lambda: [])
        page = web.get("/setup").decode()
        assert "optional. Without them" not in page and "Both keys are required" not in page
        monkeypatch.setattr(keys, "problems", lambda: ["No SVT key (SVT_API_KEY)."])
        page = web.get("/setup").decode()
        assert "No SVT key (SVT_API_KEY)." in page and "Both keys are required." in page


def test_a_created_validator_uses_the_confirmed_values(tmp_path, monkeypatch):
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, name="Harbor", start_month="2024-11", end_month="2025-02"))
        saved = read_profile(web.server.app.root)
        assert (saved["name"], saved["vote"], saved["start_month"], saved["end_month"]) == (
            "Harbor", KURASH, "2024-11", "2025-02")
        assert web.server.app.setup_draft is None


def test_fetch_history_sent_twice_opens_the_validator_it_made(tmp_path, monkeypatch):
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        app = web.server.app
        page = confirm(web, period="custom", start_month=MONTH, end_month=MONTH)
        assert b'data-busy="Starting the fetch\xe2\x80\xa6">Fetch history</button>' in page
        sent = Forms(page).actions["practical-create"]
        assert app.apply(dict(sent), {}) == "/setup?step=costs"
        assert app.apply(dict(sent), {}) == "/setup?step=costs"
        assert len(read_list(app.home)) == 1
        finish_job(web, app.root)
        assert app.apply(dict(sent), {}) == "/setup?step=costs"          # and once the fetch has ended
        with pytest.raises(InputError, match="out of date"):
            app.apply(dict(sent, vote=CHORUS), {})                       # another answer is still refused
        web.post("/setup?step=result", "p-setup-done")
        with pytest.raises(InputError, match="out of date"):
            app.apply(dict(sent), {})
        assert len(read_list(app.home)) == 1


# Costs and time, and finding the way back

BLANK = {key: "" for key in ("mainnet_usd", "testnet_usd", "rpc_software_usd", "other_usd", "management_usd",
                              "management_estimate_pct")}


@pytest.fixture
def fetching(tmp_path, monkeypatch):
    """A validator just added, its first fetch held until release() ends it."""
    started, finish = Event(), Event()

    def capture(*args, on_progress, **kwargs):
        on_progress("Looking up the first epoch in the reporting period")
        started.set()
        assert finish.wait(30)
        return []

    monkeypatch.setattr(practical_revenue, "capture_history", capture)
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        web.post("/setup", "practical-check", dict(vote=KURASH, period="custom", start_month=MONTH, end_month=MONTH))
        web.landed = location(web, "/setup?step=confirm", "practical-create")
        assert started.wait(10)

        def release():
            finish.set()
            finish_job(web, web.server.app.root)

        try:
            yield web, release
        finally:
            finish.set()


@pytest.fixture
def fetched(tmp_path, monkeypatch):
    """A validator just added, its first fetch finished and nothing else entered."""
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        yield web


def location(web, url, action, changes=None):
    """Post a form and return the address the answer sends the browser to."""
    app, seen = web.server.app, []
    apply = app.apply
    app.apply = lambda fields, files: seen.append(apply(fields, files)) or seen[-1]
    try:
        web.post(url, action, changes)
    finally:
        app.apply = apply
    return seen[0]


def redirected(web, path):
    """Where a page sends the browser, or None when it answers itself."""
    from http.client import HTTPConnection
    conn = HTTPConnection("127.0.0.1", web.server.server_port, timeout=30)
    try:
        conn.request("GET", path)
        answer = conn.getresponse()
        answer.read()
        return answer.headers.get("Location") if answer.status == 303 else None
    finally:
        conn.close()


def state(web):
    return read_profile(web.server.app.root).get("setup")


def step_list(page):
    return page.split('<ol class="steps"')[1].split("</ol>")[0]


def test_fetch_history_opens_costs_beside_the_running_fetch(fetching):
    web, release = fetching
    assert web.landed == "/setup?step=costs"
    page = web.get("/setup?step=costs").decode()
    assert "p-setup-costs" in Forms(page.encode()).actions and "data-retrieval=" in page
    assert 'data-page="/setup?step=costs"' in page and "<h1>Costs and time</h1>" in page
    for label in ("Validator", "Costs and time", "Your stake (optional)", "First result"):
        assert label in step_list(page)
    assert step_list(page).count("aria-current") == 1 and 'href="/settings#period"' in step_list(page)
    assert "fieldset disabled" not in page and "<noscript>" in page


def test_costs_saved_during_the_fetch_survive_it(fetching):
    web, release = fetching
    assert location(web, "/setup?step=costs", "p-setup-costs", dict(mainnet_usd="1000")) != "/setup?step=costs"
    release()
    assert finance.read_recurring(web.server.app.root)["mainnet_usd"] == "1000"
    assert state(web)["costs"] == "done"
    assert 'href="/setup?step=costs"' in step_list(web.get("/setup?step=result").decode())
    assert 'value="1000"' in web.get("/setup?step=costs").decode()


def test_blank_costs_count_as_skipped(fetched):
    web, root = fetched, fetched.server.app.root
    web.post("/setup?step=costs", "p-setup-costs", BLANK)
    assert state(web)["costs"] == "skipped" and finance.read_recurring(root) == {}
    web.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="0"))
    assert state(web)["costs"] == "done"                     # zero is an answer
    web.post("/setup?step=costs", "p-setup-skip")
    assert state(web)["costs"] == "skipped" and finance.read_recurring(root)["mainnet_usd"] == "0"
    web.post("/setup?step=costs", "p-setup-skip", dict(step="validator"), expected=400)


def test_a_refused_cost_returns_to_the_step(fetched):
    page = fetched.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="abc"), expected=400).decode()
    assert 'value="abc"' in page and '<ol class="steps"' in page and 'aria-invalid="true"' in page
    assert "Use a nonnegative decimal for" in page and state(fetched)["costs"] == "open"


def test_the_main_address_resumes_and_others_do_not(tmp_path, fetched):
    web = fetched
    assert redirected(web, "/") == "/setup?step=costs"
    web.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="1"))
    onward = redirected(web, "/")
    assert onward.startswith("/setup?step=") and onward != "/setup?step=costs"
    for path in ("/validators", "/settings", "/overview", "/monthly"):
        assert redirected(web, path) is None


def test_setup_resumes_after_the_app_is_closed(tmp_path, monkeypatch):
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
    with local_server(tmp_path / "home", require_login=False) as web:
        assert redirected(web, "/") == "/setup?step=costs"


def test_other_pages_offer_continue_setup(fetching):
    web, release = fetching
    page = web.get("/overview").decode()
    assert '<a class="page-destination" href="/setup?step=costs">Continue setup</a>' in page
    assert "Your first statement will appear" in page


def test_overview_has_one_finish_note(fetched):
    page = fetched.get("/overview").decode()
    assert page.count("Finish setting up") == 1 and "Add your wallets" not in page
    assert 'href="/setup?step=costs">Continue</a>' in page and ">Dismiss</button>" in page
    fetched.post("/overview", "p-setup-done")
    assert state(fetched) is None and "Finish setting up" not in fetched.get("/overview").decode()
    assert redirected(fetched, "/") is None


def test_older_validators_are_unchanged(fetched):
    root = fetched.server.app.root
    older = dict(read_profile(root), setup_pending=True)
    older.pop("setup")
    write_profile(root, older)
    page = fetched.get("/").decode()
    assert "<h1>Overview</h1>" in page and "Add your wallets to see what your own stake earns" in page
    assert "Finish setting up" not in page
    fetched.post("/overview", "p-setup-done")
    assert "setup_pending" not in read_profile(root)


def test_setup_addresses_without_setup_open_overview(fetched):
    fetched.post("/overview", "p-setup-done")
    assert redirected(fetched, "/setup?step=costs") == "/overview"
    assert "practical-check" in Forms(fetched.get("/setup?step=nonsense")).actions


def test_a_missing_key_stops_the_creation_before_anything_is_made(tmp_path, monkeypatch):
    from validator_ledger import keys
    checked(monkeypatch)

    def refuse():
        raise InputError("Validator Ledger needs both API keys to fetch data.")

    with local_server(tmp_path / "home", require_login=False) as web:
        confirm(web)
        monkeypatch.setattr(keys, "require", refuse)
        page = web.post("/setup?step=confirm", "practical-create", expected=400).decode()
        assert "needs both API keys" in page and KURASH in page
        assert read_list(tmp_path / "home") == []


# Your stake, and wallets entered while a fetch runs

OWNED = dict(start_date="2025-01-25", mine="yes")
STAKE = "/setup?step=stake"


@pytest.fixture
def checks(monkeypatch):
    """The wallet checks that were started, as lists of addresses."""
    from validator_ledger import practical_capital_dashboard as capital
    seen = []

    def capture(root, vote, registry, progress, **kwargs):
        if registry:
            seen.append([w["address"] for w in registry])
        return "Wallets checked."

    monkeypatch.setattr(capital, "capture_wallet_sources", capture)
    monkeypatch.setattr(capital, "capture_directed_history", lambda *a, **k: "")
    return seen


def settle(web):
    """Wait for the running fetch and any check it starts when it ends."""
    app = web.server.app
    while app.worker and app.worker.is_alive():
        app.worker.join(30)


def registered(web):
    return {w["address"]: w for w in practical_stake.wallets(web.server.app.root, KURASH)}


def test_wallet_lines():
    text = f"\n  {WALLET}  \n\n{OLD_WALLET}\n{WALLET}\n{MARKET}\n"
    assert steps.parse_wallets(text, KURASH, {OLD_WALLET}) == [WALLET, MARKET]
    many = [line for line in ("1" * 30 + a + b + "A" for a in "23456789" for b in "ABCDEFGHJK") if _is_key(line)]
    for refused, message in (
            (f"{WALLET}\n\nnot-a-wallet", "Line 3 is not a valid wallet address."),
            (f"{KURASH}\n{WALLET}", "Line 1 is the validator’s vote account, not a wallet."),
            ("\n".join(many[:51]), "Enter up to 50 addresses at a time."),
            ("  \n", "Enter at least one wallet address, or choose Skip for now.")):
        with pytest.raises(InputError) as error:
            steps.parse_wallets(refused, KURASH, set())
        assert (str(error.value), error.value.field) == (message, "addresses")
    assert len(many) >= 51 and len(steps.parse_wallets("\n".join(many[:50]), KURASH, set())) == 50


def _is_key(text):
    from validator_ledger.claims import public_key
    try:
        return bool(public_key(text))
    except ValueError:
        return False


@pytest.mark.parametrize("changes", [
    dict(addresses=f"{WALLET}\nnot-a-wallet"), dict(start_date=""), dict(start_date="2999-01-01"),
    dict(start_date="soon"), dict(mine="")])
def test_a_refused_wallet_list_saves_nothing(fetched, changes):
    fields = {"addresses": WALLET, **OWNED, **changes}
    page = fetched.post(STAKE, "p-setup-wallets", fields, expected=400).decode()
    assert WALLET in page.split("<textarea")[1].split("</textarea>")[0] and 'role="alert"' in page
    assert '<ol class="steps"' in page and registered(fetched) == {}
    assert "setup_wallets" not in read_profile(fetched.server.app.root) and state(fetched)["stake"] == "open"


def test_labels_and_declaration(fetched, checks, monkeypatch):
    from datetime import date
    monkeypatch.setattr(steps, "today", lambda: date(2026, 12, 22))
    root = fetched.server.app.root
    practical_stake.save_wallet(root, KURASH, dict(address=MARKET, label="Wallet 1", ownership_declaration="Mine"))
    fetched.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=f"{MARKET}\n{WALLET}\n{OLD_WALLET}"))
    settle(fetched)
    saved = registered(fetched)
    assert [saved[a]["label"] for a in (MARKET, WALLET, OLD_WALLET)] == ["Wallet 1", "Wallet 2", "Wallet 3"]
    assert saved[MARKET]["ownership_declaration"] == "Mine" and saved[MARKET]["start_date"] is None
    for address in (WALLET, OLD_WALLET):
        assert saved[address]["ownership_declaration"] == "Declared as mine during setup on 22 December 2026"
        assert saved[address]["start_date"] == "2025-01-25"


def test_entering_a_waiting_wallet_again_corrects_its_date(fetching, checks):
    web, release = fetching
    web.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=f"{WALLET}\n{OLD_WALLET}", start_date="2026-01-25"))
    assert location(web, STAKE, "p-setup-wallets", dict(OWNED, addresses=f"{MARKET}\n{WALLET}")) == "/setup?step=result"
    release_only(web, release)
    settle(web)
    assert {a: (w["label"], w["start_date"]) for a, w in registered(web).items()} == {
        WALLET: ("Wallet 1", "2025-01-25"), OLD_WALLET: ("Wallet 2", "2026-01-25"), MARKET: ("Wallet 3", "2025-01-25")}


def test_a_registered_wallet_keeps_its_date_and_the_page_says_so(fetched, checks):
    fetched.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=WALLET))
    settle(fetched)
    assert location(fetched, STAKE, "p-setup-wallets", dict(OWNED, addresses=WALLET)) == "/setup?step=result"
    to = location(fetched, STAKE, "p-setup-wallets", dict(OWNED, addresses=f"{WALLET}\n{MARKET}", start_date="2024-01-25"))
    settle(fetched)
    saved = registered(fetched)
    assert saved[WALLET]["start_date"] == "2025-01-25" and saved[MARKET]["start_date"] == "2024-01-25"
    page = fetched.get(to).decode()
    assert "already added, so its ownership date was not changed" in page
    assert 'href="/stake?view=wallets">Your stake → Wallets</a>' in page


def test_wallets_wait_for_the_fetch_then_get_one_check(fetching, checks):
    web, release = fetching
    assert location(web, STAKE, "p-setup-wallets", dict(OWNED, addresses=f"{WALLET}\n{OLD_WALLET}")) == "/setup?step=result"
    page = web.get(STAKE).decode()
    assert page.count("Waiting for the fetch to finish") == 2 and WALLET in page
    assert registered(web) == {} and state(web)["stake"] == "done"
    web.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=MARKET))
    app = web.server.app
    release_only(web, release)
    settle(web)
    assert {a: w["label"] for a, w in registered(web).items()} == {WALLET: "Wallet 1", OLD_WALLET: "Wallet 2", MARKET: "Wallet 3"}
    assert [sorted(c) for c in checks] == [sorted([WALLET, OLD_WALLET, MARKET])]
    saved = read_profile(app.root)
    assert "setup_wallets" not in saved and saved["job"]["kind"] == "wallets" and saved["job"]["state"] == "Complete"
    assert "Waiting for the fetch" not in web.get(STAKE).decode()


def release_only(web, release):
    """End the held fetch without expecting the job that follows it to be over."""
    try:
        release()
    except AssertionError:
        pass


def failing(monkeypatch):
    def capture(*args, **kwargs):
        raise OSError("Synthetic source failure")
    monkeypatch.setattr(practical_revenue, "capture_history", capture)


def test_wallets_are_registered_after_a_failed_fetch_without_a_check(tmp_path, monkeypatch, checks):
    started, finish = Event(), Event()

    def capture(*args, **kwargs):
        started.set()
        assert finish.wait(30)
        raise OSError("Synthetic source failure")

    monkeypatch.setattr(practical_revenue, "capture_history", capture)
    with local_server(tmp_path / "home", require_login=False) as web:
        try:
            web.add_validator(dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
            assert started.wait(10)
            web.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=WALLET))
        finally:
            finish.set()
        settle(web)
        saved = read_profile(web.server.app.root)
        assert saved["job"]["state"] == "Failed" and saved["job"]["kind"] == "revenue"
        assert list(registered(web)) == [WALLET] and "setup_wallets" not in saved and checks == []


def test_wallets_are_registered_when_the_validator_is_opened_again(tmp_path, monkeypatch, checks):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        root = web.server.app.root
    profile = read_profile(root)
    steps.hold_wallets(root, profile, dict(OWNED, addresses=WALLET))
    profile["job"]["state"] = "Running"
    write_profile(root, profile)
    with local_server(home, require_login=False) as web:
        assert list(registered(web)) == [WALLET]
        saved = read_profile(root)
        assert "setup_wallets" not in saved and saved["job"]["state"] == "Interrupted" and checks == []


def test_unreadable_waiting_wallets_do_not_stop_the_app(tmp_path):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        root = web.server.app.root
    write_profile(root, dict(read_profile(root), setup_wallets=[{"address": "damaged"}]))
    with local_server(home, require_login=False) as web:
        assert web.server.app.root == root and b"Overview" in web.get("/overview")
        assert read_profile(root)["setup_wallets"] == [{"address": "damaged"}]


def test_keys_removed_during_the_fetch_keep_the_result(fetching, checks, monkeypatch):
    from validator_ledger import keys
    web, release = fetching
    web.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=WALLET))

    def refuse():
        raise InputError("Validator Ledger needs both API keys to fetch data.")

    monkeypatch.setattr(keys, "require", refuse)
    release()
    saved = read_profile(web.server.app.root)
    assert saved["job"]["state"] == "Complete" and saved["job"]["kind"] == "revenue" and saved["revenue_digest"]
    assert list(registered(web)) == [WALLET] and checks == []


def test_wallets_saved_with_no_fetch_running_are_checked_at_once(fetched, checks):
    fetched.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=WALLET))
    settle(fetched)
    assert list(registered(fetched)) == [WALLET] and checks == [[WALLET]]


def test_the_stake_step_can_be_skipped(fetched):
    assert location(fetched, STAKE, "p-setup-skip") == "/setup?step=result"
    assert state(fetched)["stake"] == "skipped"


def test_the_suggested_date_covers_the_first_epoch(fetched):
    from datetime import datetime, timezone
    page = unescape(fetched.get(STAKE).decode())
    assert "25 January 2025" in page and "Stake before this date isn’t counted." in page
    assert 'name="start_date" type="date" value=""' in page              # their declaration, so never filled in
    start, end = datetime(2025, 1, 31, tzinfo=timezone.utc), datetime(2025, 2, 2, tzinfo=timezone.utc)
    covered = "operator-declared for the whole epoch"
    assert practical_stake._owner_status(dict(start_date="2025-01-25"), start, end) == covered
    assert practical_stake._owner_status(dict(start_date="2025-02-01"), start, end) != covered


# First result

RESULT = "/setup?step=result"


def cards(page):
    return page.split('<div class="metric-grid overview-metrics">')[1].split("</div></div>")[0]


def test_the_result_waits_with_what_was_entered(fetching):
    web, release = fetching
    page = web.get(RESULT).decode()
    assert "data-retrieval=" in page and "metric-grid" not in page and "p-setup-done" not in page
    assert "Costs not entered yet" in page and "No wallets added yet" in page
    web.post("/setup?step=costs", "p-setup-skip")
    web.post(STAKE, "p-setup-skip")
    page = web.get(RESULT).decode()
    assert "Costs skipped" in page and "Wallets skipped" in page
    web.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="1000"))
    web.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=f"{WALLET}\n{OLD_WALLET}"))
    page = web.get(RESULT).decode()
    assert "Costs entered" in page and "2 wallets added" in page
    web.post("/setup?step=costs", "p-setup-skip")            # skipping again takes nothing away
    assert "Costs entered" in web.get(RESULT).decode()


def test_the_result_matches_overview(fetched):
    # 90 SOL net at 100 USD is 9,000; less 1,000 of costs is 8,000; less 10 hours at 50 is 7,500.
    fetched.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="1000", testnet_usd="0", rpc_software_usd="0",
                 other_usd="0", management_usd="0", monthly_hours="10", compensation_basis="hourly", hourly_usd="50"))
    page = fetched.get(RESULT).decode()
    for figure in ("9,000.00", "+8,000.00", "+7,500.00"):
        assert figure in cards(page)
    assert cards(page) == cards(fetched.get("/overview").decode())
    assert "Profit needs your costs" not in page and "Finish setting up" not in page


def test_skipping_everything_shows_revenue_and_no_profit(fetched):
    fetched.post("/setup?step=costs", "p-setup-skip")
    fetched.post(STAKE, "p-setup-skip")
    page = fetched.get(RESULT).decode()
    assert "9,000.00" in cards(page) and cards(page).count("No complete month yet") == 2 and "0.00 <" not in cards(page).replace("9,000.00", "")
    assert "February 2025 has no costs or time entered." in page and "Profit needs your costs" in page
    assert 'href="/setup?step=costs">Enter costs</a>' in page and 'href="/setup?step=stake">Add wallets</a>' in page
    assert "Finish setting up" not in page


COSTS = dict(mainnet_usd="1000", testnet_usd="0", rpc_software_usd="0", other_usd="0")
NEEDS_COSTS = "Profit needs your costs. Until they are entered, only revenue is shown."
NEEDS_PRICE = "Profit needs a SOL price in USD, which is missing for this period."
NEEDS_BOTH = "Profit needs your costs and a SOL price in USD. Both are missing for this period."


@pytest.mark.parametrize("costs, priced, needs", [
    (dict(COSTS, management_usd="0"), False, NEEDS_PRICE),
    (dict(COSTS, management_estimate_pct="5"), False, NEEDS_PRICE),      # a percentage fee waits for the price alone
    (dict(COSTS, management_usd="0"), True, None),
    (dict(mainnet_usd="1000"), True, NEEDS_COSTS),
    (dict(mainnet_usd="1000"), False, NEEDS_BOTH),
    (None, False, NEEDS_BOTH),
])
def test_the_result_says_what_profit_still_needs(tmp_path, monkeypatch, costs, priced, needs):
    sources = list(synthetic_sources())
    if not priced:
        sources[3] = {}
    monkeypatch.setattr(practical_revenue, "source_data", lambda *a: tuple(sources))
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        if costs:
            web.post("/setup?step=costs", "p-setup-costs", costs)
        page = web.get(RESULT).decode()
    assert "90.00 SOL" in cards(page)
    assert [line for line in (NEEDS_COSTS, NEEDS_PRICE, NEEDS_BOTH) if line in page] == ([needs] if needs else [])
    assert page.count("Profit needs") == (1 if needs else 0)


def test_the_result_shows_while_stake_sources_are_still_read(fetched):
    root = fetched.server.app.root
    profile = read_profile(root)
    profile["job"].update(state="Running")
    write_profile(root, profile)
    page = fetched.get(RESULT).decode()
    assert "9,000.00" in cards(page) and "data-retrieval=" in page


def test_an_empty_period_offers_another(tmp_path, monkeypatch):
    def nothing(*args):
        return ({}, {}, [], {}, *synthetic_sources()[4:])

    monkeypatch.setattr(practical_revenue, "source_data", nothing)
    with local_server(tmp_path / "home", require_login=False) as web:
        add_and_finish(web, dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        page = web.get(RESULT).decode()
        assert "No historical records for this period" in page and "metric-grid" not in page
        assert 'href="/settings#period">Change the period</a>' in page


def test_open_the_dashboard_ends_setup(fetched):
    assert ">Open the dashboard</button>" in fetched.get(RESULT).decode()
    assert location(fetched, RESULT, "p-setup-done") == "/overview"
    assert state(fetched) is None and redirected(fetched, "/") is None


# When the first fetch fails

@pytest.fixture
def failed(tmp_path, monkeypatch, checks):
    """A validator whose first fetch stopped at its source."""
    failing(monkeypatch)
    checked(monkeypatch)
    with local_server(tmp_path / "home", require_login=False) as web:
        web.add_validator(dict(vote=KURASH, name="Harbor", start_month=MONTH, end_month=MONTH))
        settle(web)
        assert read_profile(web.server.app.root)["job"]["state"] == "Failed"
        yield web


def recovered(monkeypatch):
    monkeypatch.setattr(practical_revenue, "capture_history", lambda *a, **k: [])


@pytest.mark.parametrize("path", ["/setup?step=costs", STAKE, RESULT, "/overview"])
def test_a_failed_first_fetch_offers_three_ways_on(failed, path):
    page = failed.get(path).decode()
    assert "Retrieval stopped. Last step:" in page and page.count("Retrieval stopped.") == 1
    assert ">Try again</button>" in page and 'href="/setup?step=replace">Change validator</a>' in page
    assert 'href="/settings#period">Change period</a>' in page


@pytest.mark.parametrize("ended", ["Failed", "Interrupted"])
def test_a_stopped_fetch_is_shown_beside_a_saved_statement(fetched, ended):
    root = fetched.server.app.root
    profile = read_profile(root)
    profile["job"].update(state=ended, message="Retrieval stopped. Last step: Checking wallets.")
    write_profile(root, profile)
    for path in ("/setup?step=costs", STAKE, RESULT):
        page = fetched.get(path).decode()
        assert page.count("Retrieval stopped. Last step: Checking wallets.") == 1 and ">Try again</button>" in page
        assert "Results may be incomplete" in page and 'href="/settings#period">Change period</a>' in page
        assert "Change validator" not in page                    # it has a statement, so it can't be replaced
    assert "9,000.00" in cards(fetched.get(RESULT).decode())
    assert "Retrieval stopped. Last step: Checking wallets." in fetched.get("/overview").decode()


def test_a_period_whose_fetch_failed_does_not_pass_as_the_first_result(fetched, monkeypatch):
    failing(monkeypatch)
    fetched.post("/settings", "p-period", dict(name="Harbor", start_month="2025-03", end_month="2025-03"))
    settle(fetched)
    page = fetched.get(RESULT).decode()
    assert "The fetch stopped" in page and ">Try again</button>" in page


@pytest.mark.parametrize("path, action, fields", [
    ("/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Mine", ownership_declaration="Mine", start_date="2024-01-01")),
    ("/settings", "p-validator-info", {})])
def test_another_job_keeps_the_ways_on_after_a_failed_first_fetch(failed, path, action, fields):
    failed.post(path, action, fields)
    settle(failed)
    assert read_profile(failed.server.app.root)["job"]["kind"] != "revenue"
    for shown in ("/setup?step=costs", STAKE, RESULT, "/overview"):
        page = failed.get(shown).decode()
        assert "History has not been fetched yet" in page and ">Try again</button>" in page
        assert 'href="/setup?step=replace">Change validator</a>' in page


def test_a_failed_name_refresh_is_not_called_a_stopped_fetch(fetched):
    root = fetched.server.app.root
    profile = read_profile(root)
    profile["job"].update(kind="validator-info", state="Failed", message="Validator info could not be read.")
    write_profile(root, profile)
    assert "p-setup-retry" not in Forms(fetched.get(RESULT)).actions


def test_try_again_restarts_the_fetch_and_returns_to_the_open_step(failed, monkeypatch):
    seen = []
    monkeypatch.setattr(practical_revenue, "capture_history", lambda *a, **k: seen.append(k["reingest"]) or [])
    failed.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="1000"))
    assert location(failed, RESULT, "p-setup-retry") == STAKE
    settle(failed)
    saved = read_profile(failed.server.app.root)
    assert saved["job"]["kind"] == "revenue" and saved["job"]["state"] == "Complete" and seen == [False]


def test_change_validator_carries_the_costs_and_drops_the_old_one(failed, monkeypatch):
    home, old = failed.server.app.home, failed.server.app.root
    failed.post("/setup?step=costs", "p-setup-costs", dict(mainnet_usd="1000", monthly_hours="10"))
    before = finance.read_recurring(old)
    page = failed.get("/setup?step=replace").decode()
    for value in ("Harbor", KURASH, MONTH):
        assert f'value="{value}"' in page
    recovered(monkeypatch)
    failed.post("/setup?step=replace", "practical-check", dict(vote=CHORUS))
    assert "Harbor" in failed.get("/setup?step=edit").decode()
    assert Forms(failed.get("/setup?step=edit")).actions["practical-check"]["replaces"] == read_list(home)[0]["id"]
    assert location(failed, "/setup?step=confirm", "practical-create") == STAKE
    settle(failed)
    new = failed.server.app.root
    assert new != old and finance.read_recurring(new) == before and read_profile(new)["vote"] == CHORUS
    assert state(failed) == {"costs": "done", "stake": "open"}
    assert [entry["directory"] for entry in read_list(home)] == [str(new)]
    assert read_profile(old)["vote"] == KURASH and finance.read_recurring(old) == before


def test_change_validator_says_wallets_are_not_kept(failed):
    assert "Wallets you entered are not copied" not in failed.get("/setup?step=replace").decode()
    failed.post(STAKE, "p-setup-wallets", dict(OWNED, addresses=WALLET))
    assert "Wallets you entered are not copied" in failed.get("/setup?step=replace").decode()


def test_replacing_is_refused_once_a_statement_exists(fetched):
    app = fetched.server.app
    listed, saved = read_list(app.home), read_profile(app.root)
    assert "replaces" not in Forms(fetched.get("/setup?step=replace")).actions["practical-check"]
    for ident in (listed[0]["id"], "0" * 32):
        fetched.post("/setup", "practical-check", dict(vote=CHORUS, replaces=ident), expected=400)
        fetched.post("/setup", "practical-check", dict(vote=CHORUS))
        fetched.post("/setup?step=confirm", "practical-create", dict(replaces=ident), expected=400)
    assert read_list(app.home) == listed and read_profile(app.root) == saved


def test_replacing_a_validator_that_is_not_open_is_refused(failed, tmp_path, monkeypatch):
    app = failed.server.app
    first = read_list(app.home)[0]["id"]
    recovered(monkeypatch)
    failed.add_validator(dict(vote=CHORUS, start_month=MONTH, end_month=MONTH))
    settle(failed)
    failed.post("/setup", "practical-check", dict(vote=CHORUS, replaces=first), expected=400)
    assert first in [entry["id"] for entry in read_list(app.home)]


def test_a_failed_replacement_keeps_the_old_validator(failed, tmp_path):
    app, taken = failed.server.app, tmp_path / "taken"
    taken.mkdir(mode=0o700)
    (taken / "notes.txt").write_text("Not empty")
    listed, root = read_list(app.home), app.root
    failed.post("/setup?step=replace", "practical-check", dict(vote=CHORUS, directory=str(taken)))
    page = failed.post("/setup?step=confirm", "practical-create", expected=400)
    assert Forms(page).actions["practical-check"]["replaces"] == listed[0]["id"]
    assert read_list(app.home) == listed and app.root == root
