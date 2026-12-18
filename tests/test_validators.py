"""Validators list, switcher and guided setup through the local dashboard."""
import json
import os
from threading import Event

import pytest

from tests.server import local_server
from tests.test_dashboard import MONTH, finish_job, post_and_finish, synthetic_sources
from validator_ledger import practical_revenue
from validator_ledger.dashboard_profile import InputError, read_profile, write_profile
from validator_ledger.dashboard_validators import (LIST_FILE, directory_for, display_name, forget, read_list,
                                                   remember, short_vote)
from validator_ledger.dashboard_profile import VOTES

KURASH, CHORUS = VOTES["public-kurash"], VOTES["public-chorus"]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    from validator_ledger import svt
    monkeypatch.setattr(svt, "credential", lambda *a: None)      # never look for a key file
    monkeypatch.setattr(practical_revenue, "capture_history", lambda *a, **k: [])
    monkeypatch.setattr(practical_revenue, "source_data", synthetic_sources)


def add(web, vote, name="", directory=""):
    post_and_finish(web, "/setup", "practical-create",
                    dict(name=name, vote=vote, directory=directory, start_month=MONTH, end_month=MONTH))
    return web.server.app.root


def test_list_file_remembers_each_folder_once(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    root = tmp_path / "one"
    first = remember(home, root)
    assert remember(home, str(root) + "/") == first == remember(home, root / ".")
    second = remember(home, tmp_path / "two")
    assert [e["id"] for e in read_list(home)] == [first, second]
    assert directory_for(home, second) == (tmp_path / "two").resolve()
    forget(home, first)
    assert [e["id"] for e in read_list(home)] == [second]
    with pytest.raises(InputError):
        directory_for(home, first)


@pytest.mark.parametrize("body", ["{", "[]", '{"version": 1}', '{"validators": [3, {"id": 1}]}'])
def test_damaged_list_file_reads_as_empty_and_the_app_starts(tmp_path, body):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / LIST_FILE).write_text(body)
    assert read_list(home) == []
    with local_server(home, require_login=False) as web:
        assert web.request("GET", "/setup")[0] == 200


def test_one_damaged_row_keeps_the_others_and_survives_the_next_save(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    good = dict(id="a" * 32, directory=str(tmp_path / "one"))
    damaged = {"id": 7, "directory": str(tmp_path / "odd")}
    (home / LIST_FILE).write_text(json.dumps(dict(version=1, validators=[good, damaged, "loose"])))
    assert read_list(home) == [good]
    added = remember(home, tmp_path / "two")
    assert [e["id"] for e in read_list(home)] == [good["id"], added]
    saved = json.loads((home / LIST_FILE).read_text())["validators"]
    assert damaged in saved and "loose" in saved          # an unreadable row is kept for the operator to see
    forget(home, added)
    assert read_list(home) == [good]
    assert damaged in json.loads((home / LIST_FILE).read_text())["validators"]


def test_names_fall_back_to_the_shortened_vote():
    assert short_vote(KURASH) == KURASH[:4] + "…" + KURASH[-4:]
    assert short_vote("short") == "short"
    assert display_name(dict(name="Validator workspace", vote=KURASH)) == short_vote(KURASH)
    assert display_name(dict(name="Northwind", vote=KURASH)) == "Northwind"


def test_existing_home_is_seeded_and_new_validators_are_listed(tmp_path):
    home, root = tmp_path / "home", tmp_path / "existing"
    with local_server(home, require_login=False) as web:
        add(web, KURASH, "Existing", str(root))
    (home / LIST_FILE).unlink()                       # a home from before this phase
    with local_server(home, require_login=False) as web:
        assert [e["directory"] for e in read_list(home)] == [str(root.resolve())]
        second = add(web, CHORUS, "Second", str(tmp_path / "second"))
        assert [e["directory"] for e in read_list(home)] == [str(root.resolve()), str(second)]


@pytest.mark.unix_modes
def test_unusable_remembered_folder_does_not_stop_startup(tmp_path):
    home, root = tmp_path / "home", tmp_path / "existing"
    with local_server(home, require_login=False) as web:
        add(web, KURASH, "Existing", str(root))
    os.chmod(root, 0o755)
    with local_server(home, require_login=False) as web:
        assert web.server.app.root is None
        assert web.request("GET", "/overview")[0] == 200


def two_validators(web, tmp_path):
    first = add(web, KURASH, "Northwind", str(tmp_path / "north"))
    second = add(web, CHORUS, "Harbor", str(tmp_path / "harbor"))
    ids = {e["directory"]: e["id"] for e in read_list(web.server.app.home)}
    return first, second, ids[str(first)], ids[str(second)]


def test_validators_page_lists_and_switches(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        page = web.get("/validators").decode()
        assert "Northwind" in page and "Harbor" in page and "Feb 2025" in page
        assert short_vote(KURASH) in page and page.count("Open now") == 1
        assert "Data fetched" in page
        web.post("/monthly?month=" + MONTH, "p-month", dict(mainnet_usd="987654"))
        assert b"987654" in web.get("/monthly?month=" + MONTH)
        assert (second / "monthly-finance.json").is_file() and not (first / "monthly-finance.json").exists()
        web.post("/validators", "switch", dict(id=first_id, return_to="monthly"))
        assert web.server.app.root == first
        assert json.loads((tmp_path / "home/active-workspace.json").read_text())["directory"] == str(first)
        assert b"987654" not in web.get("/monthly?month=" + MONTH)
        web.post("/validators", "switch", dict(id=second_id))
        assert web.server.app.root == second and not (first / "monthly-finance.json").exists()


def test_switch_redirects(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        fields = dict(action="switch", id=first_id, return_to="//example.invalid",
                      token=web.server.app.token, revision=read_profile(second)["revision"])
        app = web.server.app
        assert app.apply(fields, {}) == "/overview"
        fields.update(id=second_id, return_to="monthly", revision=read_profile(first)["revision"])
        assert app.apply(fields, {}) == "/monthly"
        fields.update(id="0" * 32, revision=read_profile(second)["revision"])
        # An entry no longer in the list has no row, so the notice must not point at a reason below.
        assert app.apply(fields, {}) == "/validators?done=unlisted" and app.root == second
        page = web.get("/validators?done=unlisted").decode()
        assert "no longer in the list" in page and "reason is shown below" not in page


@pytest.mark.unix_modes
def test_unusable_folders_are_listed_with_a_reason_and_can_be_removed(tmp_path):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        before = sorted(p.name for p in first.iterdir())
        os.chmod(first, 0o755)
        page = web.get("/validators").decode()
        assert "Folder is not owner-only" in page and str(first) in page
        app = web.server.app
        fields = dict(action="switch", id=first_id, token=app.token, revision=read_profile(second)["revision"])
        assert app.apply(fields, {}) == "/validators?done=unusable" and app.root == second
        assert b"Its data stays at" in web.get("/validators?forget=" + first_id)
        web.post("/validators?forget=" + first_id, "forget")
        assert [e["id"] for e in read_list(home)] == [second_id]
        assert sorted(p.name for p in first.iterdir()) == before
        vanished = remember(home, tmp_path / "vanished")
        assert b"Folder not found" in web.get("/validators")
        web.post("/validators?forget=" + vanished, "forget", dict(id=second_id), expected=400)   # the open one stays
        assert len(read_list(home)) == 2
    os.chmod(second, 0o755)
    with local_server(home, require_login=False) as web:           # the remembered folder is now unusable
        assert web.server.app.root is None
        assert b"Folder is not owner-only" in web.get("/")


def test_no_controls_are_offered_during_a_fetch(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        profile = read_profile(second)
        profile["job"] = dict(profile["job"], state="Running", kind="wallets")
        write_profile(second, profile)
        page = web.get("/validators").decode()
        assert "available when the current fetch finishes" in page
        assert 'value="switch"' not in page and "forget=" not in page


def test_sidebar_switcher_on_every_page(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        for path in ("/overview", "/monthly", "/stake", "/reports", "/settings", "/stake?view=scenarios", "/validators"):
            page = web.get(path).decode()
            aside = page[page.index("<aside"):page.index("</aside>")]
            assert '<details class="switcher"' in aside and "Harbor" in aside and "Northwind" in aside
            assert 'href="/validators"' in aside and 'href="/setup"' in aside
        web.post("/stake", "switch", dict(id=first_id, return_to="stake"))
        assert web.server.app.root == first
        assert b"All validators" in web.get("/settings") and b"Open another workspace" not in web.get("/settings")


def test_switcher_escapes_names_and_hides_controls_during_a_fetch(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        add(web, KURASH, "A <b>& Co", str(tmp_path / "markup"))
        second = add(web, CHORUS, "Harbor", str(tmp_path / "harbor"))
        page = web.get("/overview").decode()
        assert "A &lt;b&gt;&amp; Co" in page and "<b>&" not in page
        markup_id = read_list(web.server.app.home)[0]["id"]
        for path in ("/validators", "/validators?forget=" + markup_id):
            listing = web.get(path).decode()
            assert "A &lt;b&gt;&amp; Co" in listing and "<b>&" not in listing
        profile = read_profile(second)
        profile["job"] = dict(profile["job"], state="Running", kind="wallets")
        write_profile(second, profile)
        aside = web.get("/overview").decode()
        aside = aside[aside.index("<aside"):aside.index("</aside>")]
        assert "<form" not in aside and 'href="/setup"' not in aside
        assert "available when the current fetch finishes" in aside


def test_old_default_name_is_shown_as_the_vote(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        root = add(web, KURASH, "Validator workspace", str(tmp_path / "old"))
        page = web.get("/overview").decode()
        assert short_vote(KURASH) in page and "Validator workspace" not in page
        assert read_profile(root)["name"] == "Validator workspace"


def test_first_run_page_and_defaults(tmp_path, monkeypatch):
    from validator_ledger import practical_market_prices, svt
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        with monkeypatch.context() as keys:                 # never let the stand-in key reach a fetch
            keys.setattr(svt, "credential", lambda *a: "SYNTHETICKEYVALUE123")
            page = web.get("/").decode()
            assert "SVT key found." in page and "SYNTHETICKEYVALUE123" not in page
            assert "No Birdeye key (BIRDEYE_API_KEY)." in page and "Both keys are required." in page
            keys.setattr(svt, "credential", lambda *a: None)
            keys.setattr(practical_market_prices, "credential", lambda: (_ for _ in ()).throw(ValueError("x")))
            invalid = web.get("/setup").decode()
            assert "No SVT key (SVT_API_KEY)." in invalid
            assert "The Birdeye key (BIRDEYE_API_KEY) is not valid." in invalid
        assert "Add a validator" in page and "works out what a Solana validator earned" in page
        assert "Leave blank to keep data in the app" in page
        assert "Advanced historical workspace" not in web.get("/setup?advanced=1").decode()
        root = add(web, KURASH)
        assert root == (home / "validators" / KURASH[:8]).resolve()
        assert read_profile(root)["name"] == short_vote(KURASH)
        again = add(web, KURASH, "Second period")
        assert again == (home / "validators" / (KURASH[:8] + "-2")).resolve()
        listing = web.get("/validators").decode()
        assert "Second period" in listing and listing.count('class="validator-row') == 2
        assert listing.count(short_vote(KURASH)) >= 3            # both rows and the switcher
        assert "works out what a Solana validator earned" not in web.get("/setup").decode()


def test_rejected_add_returns_to_the_form_with_entered_values(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        page = web.post("/setup", "practical-create", dict(name="Northwind", vote="not-a-vote",
                        start_month=MONTH, end_month=MONTH), expected=400).decode()
        assert 'role="alert"' in page and "32-byte" in page
        assert 'value="Northwind"' in page and 'value="not-a-vote"' in page
        assert "Back button" not in page
        assert read_list(tmp_path / "home") == []
        assert not (tmp_path / "home" / "validators").exists()


def test_a_rejected_add_leaves_no_folder_it_created_behind(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        made = tmp_path / "new" / "data"
        kept = tmp_path / "kept"
        kept.mkdir(mode=0o700)
        for folder in (made, kept):
            web.post("/setup", "practical-create", dict(name="N" * 121, vote=KURASH, directory=str(folder),
                     start_month=MONTH, end_month=MONTH), expected=400)
        assert not (tmp_path / "new").exists()          # created by the refused request, so removed
        assert kept.is_dir()                            # there before, so left alone
        assert read_list(tmp_path / "home") == []


def test_add_page_offers_nothing_during_a_fetch(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        root = add(web, KURASH, "Northwind", str(tmp_path / "north"))
        profile = read_profile(root)
        profile["job"] = dict(profile["job"], state="Running", kind="wallets")
        write_profile(root, profile)
        page = web.get("/setup").decode()
        assert "available when the current fetch finishes" in page and 'value="practical-create"' not in page


def test_steps_and_finish_setting_up(tmp_path, monkeypatch):
    started, finish = Event(), Event()

    def capture(*args, on_progress, **kwargs):
        on_progress("Looking up the first epoch in the reporting period")
        started.set()
        assert finish.wait(20)
        return []

    monkeypatch.setattr(practical_revenue, "capture_history", capture)
    with local_server(tmp_path / "home", require_login=False) as web:
        setup = web.get("/setup").decode()
        assert '<ol class="steps"' in setup and setup.count('aria-current="step"') == 1
        web.post("/setup", "practical-create", dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        try:
            assert started.wait(5)
            busy = web.get("/overview").decode()
            assert '<ol class="steps"' in busy and "<form" not in busy
        finally:
            finish.set()
        finish_job(web, web.server.app.root)
        page = web.get("/overview").decode()
        assert "Add your wallets to see what your own stake earns" in page and 'href="/stake?view=wallets"' in page
        assert 'href="/monthly#recurring"' in page and "Finish setting up" not in page
        assert '<ol class="steps"' not in page
        web.post("/overview", "p-setup-done")
        assert "Add your wallets to see what your own stake earns" not in web.get("/overview").decode()
        assert "setup_pending" not in read_profile(web.server.app.root)


def test_workspaces_without_the_flag_show_no_setup_panel(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        root = add(web, KURASH, "Northwind", str(tmp_path / "north"))
        profile = read_profile(root)
        profile.pop("setup_pending")
        write_profile(root, profile)
        assert b"Add your wallets to see what your own stake earns" not in web.get("/overview")


def start(tmp_path, monkeypatch, capsys, home, *extra):
    """Run the dashboard command as an operator would; return what it printed when it stopped."""
    from validator_ledger import dashboard, dashboard_http, keys

    def never(*args):
        raise AssertionError("the dashboard started")
    monkeypatch.setattr(keys, "startup_refusal", lambda: None)       # this test is about the folder and the port
    monkeypatch.setattr(dashboard_http.Server, "serve_forever", never)
    monkeypatch.setattr("sys.argv", ["validator-ledger-dashboard", "--home", str(home), "--no-login", *extra])
    with pytest.raises(SystemExit) as stopped:
        dashboard.main()
    assert stopped.value.code == 1
    out = capsys.readouterr()
    return (out.out + out.err).strip()


def test_startup_messages_name_the_folder_and_the_fix(tmp_path, monkeypatch, capsys):
    import socket
    from validator_ledger.dashboard import locked_directory
    if os.name != "nt":   # Windows keeps folders private with its own permissions, not mode bits
        shared = tmp_path / "shared"
        shared.mkdir(mode=0o755)
        shared.chmod(0o755)
        assert start(tmp_path, monkeypatch, capsys, shared) == (
            f'The dashboard folder must be private to you. Run: chmod 700 "{shared}"')
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    assert start(tmp_path, monkeypatch, capsys, checkout / "home") == (
        f"The dashboard folder is inside a Git checkout: {checkout / 'home'}. Choose a folder outside it with --home.")
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    with locked_directory(home):
        assert start(tmp_path, monkeypatch, capsys, home) == (
            f"Another dashboard is already using this folder: {home}. Close it, or choose another folder with --home.")
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert start(tmp_path, monkeypatch, capsys, home, "--port", str(port)) == (
            f"Port {port} is already in use. Choose another with --port.")
    (tmp_path / "a-file").write_text("")
    assert start(tmp_path, monkeypatch, capsys, tmp_path / "a-file" / "home") == (
        "Could not open the local workspace. Check the directory permissions and loopback port.")


@pytest.mark.parametrize("body", ["[]", "null", '"x"', "3"])
def test_a_profile_that_is_not_an_object_never_breaks_a_page_or_startup(tmp_path, body):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        (first / "dashboard-profile.json").write_text(body)
        page = web.get("/validators").decode()
        assert "Not a compatible workspace" in page and "Harbor" in page
        assert web.request("GET", "/overview")[0] == 200
        app = web.server.app
        fields = dict(action="switch", id=first_id, token=app.token, revision=read_profile(second)["revision"])
        assert app.apply(fields, {}) == "/validators?done=unusable" and app.root == second
    (home / "active-workspace.json").write_text(json.dumps({"directory": str(first)}))
    with local_server(home, require_login=False) as web:            # the remembered folder is the damaged one
        assert web.server.app.root is None
        assert b"Not a compatible workspace" in web.get("/")


def test_odd_job_values_do_not_break_the_list(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        profile = read_profile(first)
        profile["job"] = dict(profile["job"], started=10**20)
        write_profile(first, profile)
        assert web.request("GET", "/validators")[0] == 200
        profile["job"] = None
        write_profile(first, profile)
        assert web.request("GET", "/validators")[0] == 200
        app = web.server.app
        fields = dict(action="switch", id=first_id, token=app.token, revision=read_profile(second)["revision"])
        assert app.apply(fields, {}) in {"/overview", "/validators?done=unusable"}


@pytest.mark.unix_modes
def test_a_folder_that_is_not_private_returns_to_the_form(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    with local_server(tmp_path / "home", require_login=False) as web:
        page = web.post("/setup", "practical-create", dict(name="Northwind", vote=KURASH, directory=str(shared),
                        start_month=MONTH, end_month=MONTH), expected=400).decode()
        assert "owner-only" in page and "Back button" not in page
        assert 'value="Northwind"' in page and f'value="{shared}"' in page
        page = web.post("/setup", "open", dict(directory=str(shared)), expected=400).decode()
        assert "owner-only" in page and "Back button" not in page and f'value="{shared}"' in page


def test_a_folder_from_the_retired_advanced_workspace_is_refused(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, _ = two_validators(web, tmp_path)
        stored = first / "dashboard-profile.json"
        old = json.loads(stored.read_text())
        del old["workflow"]
        stored.write_text(json.dumps(old))
        assert "Not a compatible workspace" in web.get("/validators").decode()
        page = web.post("/setup", "open", dict(directory=str(first)), expected=400).decode()
        assert "made by an older version of Validator Ledger" in page
        assert web.server.app.root == second


def test_opening_a_mistyped_folder_creates_nothing(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        missing = tmp_path / "typo" / "nested"
        page = web.post("/setup", "open", dict(directory=str(missing)), expected=400).decode()
        assert "Folder not found" in page and not (tmp_path / "typo").exists()


@pytest.mark.unix_modes
def test_a_removed_validator_does_not_come_back(tmp_path):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
    os.chmod(second, 0o755)                                       # the remembered folder becomes unusable
    with local_server(home, require_login=False) as web:
        assert web.server.app.root is None
        web.post("/validators?forget=" + second_id, "forget")
    os.chmod(second, 0o700)
    with local_server(home, require_login=False) as web:
        assert web.server.app.root is None
        assert [e["id"] for e in read_list(home)] == [first_id]


def test_a_folder_is_listed_once_whatever_its_spelling(tmp_path, monkeypatch):
    home, root = tmp_path / "home", tmp_path / "North"
    home.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    first = remember(home, root)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))      # what Windows reads for ~
    assert remember(home, "~/North") == first
    link = tmp_path / "alias"
    link.symlink_to(root)
    assert remember(home, link) == first
    if (tmp_path / "north").exists():                              # a case-insensitive volume
        assert remember(home, tmp_path / "north") == first
    assert len(read_list(home)) == 1


def test_a_link_cannot_prefill_the_add_form(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        page = web.get("/setup?vote=PLANTEDVOTE&directory=/planted/path&existing=/planted/other&name=Planted").decode()
        assert "PLANTEDVOTE" not in page and "/planted/" not in page and "Planted" not in page


@pytest.mark.unix_modes
def test_add_page_links_back_to_the_list_when_no_validator_is_open(tmp_path):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        root = add(web, KURASH, "Northwind", str(tmp_path / "north"))
        assert 'aria-label="Switch validator"' not in web.get("/overview").decode()
    os.chmod(root, 0o755)
    with local_server(home, require_login=False) as web:
        assert 'href="/validators"' in web.get("/setup").decode()


def test_switch_is_refused_during_a_fetch(tmp_path):
    with local_server(tmp_path / "home", require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        profile = read_profile(second)
        profile["job"] = dict(profile["job"], state="Running", kind="wallets")
        write_profile(second, profile)
        app = web.server.app
        fields = dict(action="switch", id=first_id, token=app.token, revision=read_profile(second)["revision"])
        with pytest.raises(InputError):
            app.apply(fields, {})
        assert app.root == second


def test_the_public_example_is_offered_only_when_its_archive_is_present(tmp_path, monkeypatch):
    from urllib.parse import urlencode
    from tests.server import Forms
    from validator_ledger import evidence
    archive = tmp_path / "public-archive"
    monkeypatch.setattr(evidence, "PUBLIC_ARCHIVE", archive)
    with local_server(tmp_path / "home", require_login=False) as web:
        assert "practical-demo" not in web.get("/setup").decode()
        archive.mkdir()
        page = web.get("/setup").decode()
        assert "Open the public example" in page
        fields = Forms(page.encode()).actions["practical-demo"]
        archive.rmdir()                                      # removed after the page was shown
        origin = "http://127.0.0.1:" + str(web.server.server_port)
        status, body = web.request("POST", "/action", urlencode(fields),
                                   {"Content-Type": "application/x-www-form-urlencoded", "Origin": origin})
        assert "The public example is not installed on this computer." in body.decode(), status
        assert not (tmp_path / "home" / "validators" / "public-example").exists()
