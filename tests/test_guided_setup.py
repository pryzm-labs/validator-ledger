"""Guided setup: from a vote account to the first result, through the local dashboard."""
from html import unescape
from threading import Event, Thread

import pytest

from tests.server import Forms, local_server
from tests.test_dashboard import MONTH, add_and_finish, finish_job, synthetic_sources
from validator_ledger import practical_finance as finance
from validator_ledger import practical_revenue, practical_setup, validator_info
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
    assert f"Sign in as ledger with the password in {home.resolve()}/dashboard-access.txt" in printed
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
