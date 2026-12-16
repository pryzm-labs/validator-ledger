"""The private problem log: redaction, entries, rotation, the Settings summary and where requests are recorded."""
import json
import os
from datetime import datetime, timezone

from validator_ledger import dashboard_problems as problems

ADDRESS = "Fq3t" + "Zk9vRxWm2HbYc7LpQa5NdE8sGjU4KhTo1iPwAyBe"   # made up, 44 base58 characters
SIGNATURE = ADDRESS * 2
DIGEST = "a3f0" * 16


def lines(home, name=problems.FILE):
    path = home / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_redaction_keeps_shape_but_not_values():
    r = problems.redact
    assert r("GET https://x.example/a/b?api-key=SECRET failed") == "GET https://x.example/… failed"
    assert r("No such file: '/Users/someone/validators/north/ledger.json'") == "No such file: '[value]'"
    assert r(f"pin {DIGEST} missing") == "pin [digest] missing"
    assert r(f"wallet {ADDRESS} and {SIGNATURE}") == "wallet [address] and [address]"
    assert r("ask a.b+c@example.io now") == "ask [email] now"
    assert r("123456789 lamports, 12,345.67 USD, 250.5 SOL") == "[number] lamports, [number] USD, [number] SOL"
    kept = "epoch 801 in 2025-02 at line 42 of /overview?month=2025-02"
    assert r(kept) == kept


def test_record_writes_one_sorted_line(tmp_path):
    try:
        raise RuntimeError(f"boom {ADDRESS}")
    except RuntimeError as exc:
        problems.record(tmp_path, "error", method="GET", page="/overview", status=500, error=exc)
    [line] = (tmp_path / problems.FILE).read_text().splitlines()
    entry = json.loads(line)
    assert line == json.dumps(entry, sort_keys=True)
    assert set(entry) == {"time", "kind", "method", "page", "status", "error", "message", "where"}
    assert entry["kind"] == "error" and entry["error"] == "RuntimeError" and entry["message"] == "boom [address]"
    assert datetime.strptime(entry["time"], "%Y-%m-%dT%H:%M:%SZ")
    # Frames from tests/ are left out; this one was raised here, so no package frame remains.
    assert entry["where"] == []


def test_frames_name_package_code_only():
    try:
        problems.frames(None)
    except AttributeError as exc:
        where = problems.frames(exc)
    assert where and all(" " in f and f.split(":")[0].endswith(".py") for f in where)
    assert any(f.startswith("dashboard_problems.py:") for f in where) and not any("test_problems" in f for f in where)
    assert not any("/" in f for f in where)


def test_long_messages_are_cut():
    try:
        raise ValueError("no luck " * 100)
    except ValueError as exc:
        assert len(problems.entry("error", method="GET", error=exc)["message"]) == 300


def test_record_rotates_at_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(problems, "LIMIT", 200)
    (tmp_path / problems.OLDER).write_text("old\n")
    (tmp_path / problems.FILE).write_text("x" * 190 + "\n")
    problems.record(tmp_path, "slow", method="GET", page="/overview", status=200, seconds=1.5)
    assert (tmp_path / problems.OLDER).read_text() == "x" * 190 + "\n"
    assert [e["kind"] for e in lines(tmp_path)] == ["slow"] and lines(tmp_path)[0]["seconds"] == 1.5


def test_record_never_raises(tmp_path):
    (tmp_path / problems.FILE).mkdir()
    assert problems.record(tmp_path, "slow", method="GET", page="/", status=200, seconds=2) is None
    locked = tmp_path / "locked"
    locked.mkdir()
    os.chmod(locked, 0o500)
    try:
        assert problems.record(locked, "slow", method="GET", page="/", status=200, seconds=2) is None
    finally:
        os.chmod(locked, 0o700)
    assert problems.record(tmp_path / "missing", "slow", method="GET") is None


def write(home, name, *entries):
    with open(home / name, "a") as file:
        for kind, time in entries:
            file.write(json.dumps({"kind": kind, "time": time}) + "\n")


def test_summary_counts_both_files(tmp_path):
    write(tmp_path, problems.OLDER, ("error", "2026-12-12T08:00:00Z"))
    write(tmp_path, problems.FILE, ("slow", "2026-12-13T09:00:00Z"), ("fetch", "2026-12-14T10:12:03Z"))
    with open(tmp_path / problems.FILE, "a") as file:
        file.write("{damaged\n")
    found = problems.summary(tmp_path)
    assert (found["errors"], found["slow"]) == (2, 1)
    assert found["first"] == datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)
    assert found["last"] == datetime(2026, 12, 14, 10, 12, 3, tzinfo=timezone.utc)


def test_summary_of_nothing_and_of_unreadable(tmp_path):
    assert problems.summary(tmp_path) == dict(errors=0, slow=0, first=None, last=None)
    (tmp_path / problems.FILE).mkdir()
    assert problems.summary(tmp_path) is None


# Requests: pages, saves and downloads, through the real HTTP handler.
from urllib.parse import urlencode  # noqa: E402

import pytest  # noqa: E402

from tests.server import Forms, local_server  # noqa: E402
from tests.test_forms import blocked_job, end_job, send  # noqa: E402
from tests.test_monthly_ledger import build  # noqa: E402
from validator_ledger import dashboard_http, practical_actions, practical_jobs, practical_overview  # noqa: E402

SENTINEL = "4242.4242"


@pytest.fixture
def workspace(tmp_path):
    # Function scope on purpose: the suite's offline guards are function-scoped.
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        yield web, home


def fail(*args, **kwargs):
    raise RuntimeError(f"boom {ADDRESS}")


def test_a_failing_page_is_logged(workspace, monkeypatch):
    web, home = workspace
    monkeypatch.setattr(practical_overview, "overview", fail)
    status, _ = web.request("GET", "/overview?month=2025-02")
    assert status == 500
    [entry] = lines(home)
    assert entry["kind"] == "error" and entry["method"] == "GET" and entry["status"] == 500
    assert entry["page"] == "/overview?month=2025-02" and entry["error"] == "RuntimeError"
    assert entry["message"] == "boom [address]" and entry["where"]
    assert any(f.startswith("practical_dashboard.py:") for f in entry["where"])


def test_an_unavailable_page_is_logged(workspace):
    web, home = workspace
    assert web.request("GET", "/no-such-page")[0] == 404
    [entry] = lines(home)
    assert (entry["kind"], entry["status"], entry["page"]) == ("unavailable", 404, "/no-such-page")


def test_expected_refusals_are_not_logged(workspace, monkeypatch):
    web, home = workspace
    web.post("/monthly?month=2025-02", "p-month", {"mainnet_usd": "lots"}, expected=400)
    retrieve = Forms(web.get("/settings")).actions["p-retrieve"]
    release = blocked_job(web, monkeypatch)
    send(web, retrieve, 400)
    end_job(web, release)
    assert lines(home) == []


def test_a_failing_save_is_logged_without_its_values(workspace, monkeypatch):
    web, home = workspace
    monkeypatch.setattr(practical_actions, "submit", fail)
    web.post("/monthly?month=2025-02", "p-month", {"mainnet_usd": SENTINEL}, expected=500)
    [entry] = lines(home)
    assert (entry["kind"], entry["method"], entry["action"], entry["status"]) == ("error", "POST", "p-month", 500)
    assert "page" not in entry and SENTINEL not in (home / problems.FILE).read_text()


def test_a_generic_400_is_logged(workspace, monkeypatch):
    web, home = workspace

    def missing(*args, **kwargs):
        raise KeyError("x")
    monkeypatch.setattr(practical_actions, "submit", missing)
    web.post("/monthly?month=2025-02", "p-month", {}, expected=400)
    [entry] = lines(home)
    assert (entry["kind"], entry["status"], entry["error"]) == ("error", 400, "KeyError")


def logged(home, count):
    """The log once it holds count lines. A slow request is logged after its answer is sent, so a test waits for it."""
    import time
    deadline = time.monotonic() + 10
    while len(entries := lines(home)) < count and time.monotonic() < deadline:
        time.sleep(0.02)
    return entries


def clock(monkeypatch, step):
    ticks = iter(range(1000))
    monkeypatch.setattr(dashboard_http, "perf_counter", lambda: next(ticks) * step)


def test_a_slow_page_is_logged(workspace, monkeypatch):
    web, home = workspace
    clock(monkeypatch, 1.5)
    web.get("/monthly")
    [entry] = logged(home, 1)
    assert (entry["kind"], entry["page"], entry["status"], entry["seconds"]) == ("slow", "/monthly", 200, 1.5)
    web.get("/dashboard.css")
    assert web.request("GET", "/retrieval-status?job=x")[0] == 200
    clock(monkeypatch, 0.9)
    web.get("/monthly")
    assert len(lines(home)) == 1


def test_a_slow_save_is_logged(workspace, monkeypatch):
    web, home = workspace
    form = Forms(web.get("/monthly?month=2025-02")).actions["p-month"]
    clock(monkeypatch, 1.2)
    send(web, dict(form, mainnet_usd="10"), 303)
    [entry] = logged(home, 1)
    assert (entry["kind"], entry["action"], entry["status"], entry["seconds"]) == ("slow", "p-month", 303, 1.2)


def test_logging_failure_never_breaks_a_page(workspace, monkeypatch):
    web, home = workspace
    (home / problems.FILE).mkdir()
    monkeypatch.setattr(practical_overview, "overview", fail)
    assert web.request("GET", "/overview")[0] == 500
    assert web.request("GET", "/monthly")[0] == 200


def test_a_slow_failing_page_writes_two_lines_at_most(workspace, monkeypatch):
    web, home = workspace
    monkeypatch.setattr(practical_overview, "overview", fail)
    clock(monkeypatch, 2.0)
    assert web.request("GET", "/overview")[0] == 500
    assert sorted(e["kind"] for e in logged(home, 2)) == ["error", "slow"]


def test_a_failed_fetch_is_logged(workspace, monkeypatch):
    web, home = workspace
    release = blocked_job(web, monkeypatch)
    end_job(web, release)
    assert lines(home) == []
    release = blocked_job(web, monkeypatch, fail=True)
    end_job(web, release)
    [entry] = lines(home)
    assert (entry["kind"], entry["method"], entry["job"]) == ("fetch", "FETCH", "revenue")
    assert entry["step"] and entry["error"] == "OSError" and "page" not in entry


def test_an_unexpected_save_failure_ends_the_fetch(workspace, monkeypatch):
    web, home = workspace
    release = blocked_job(web, monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(practical_jobs, "read_profile", broken)
    end_job(web, release)
    assert web.server.app.retrieval_progress["state"] == "Failed"
    # The fetch's own reads fail too, so the fetch failure and the save failure are both recorded.
    entries = lines(home)
    assert 1 <= len(entries) <= 2 and {e["kind"] for e in entries} == {"fetch"}
    assert (entries[-1]["error"], entries[-1]["message"]) == ("RuntimeError", "disk gone")


def test_settings_shows_no_problems(workspace):
    web, home = workspace
    page = web.get("/settings").decode()
    assert '<a href="#problems">Problems</a>' in page
    assert page.index('id="appearance"') < page.index('id="problems"') < page.index('id="workspace"')
    assert "No problems recorded." in page


def test_settings_counts_problems(workspace):
    web, home = workspace
    write(home, problems.OLDER, ("unavailable", "2026-12-12T08:00:00Z"))
    write(home, problems.FILE, ("slow", "2026-12-13T09:00:00Z"), ("error", "2026-12-14T10:12:03Z"))
    page = web.get("/settings").decode()
    assert ("2 errors and 1 slow page recorded since 12 December 2026. "
            "The latest was on 14 December 2026 at 10:12 UTC.") in page
    assert f"<code>{home / problems.FILE}</code>" in page and "entries can be shared" in page
    (home / problems.OLDER).unlink()
    assert "1 error and 1 slow page recorded since 13 December 2026." in web.get("/settings").decode()


def test_settings_when_the_log_is_unreadable(workspace):
    web, home = workspace
    (home / problems.FILE).mkdir()
    assert "The problem log could not be read." in web.get("/settings").decode()


def test_other_pages_do_not_read_the_log(workspace, monkeypatch):
    web, home = workspace

    def forbidden(*args):
        raise AssertionError("read the log")
    monkeypatch.setattr(problems, "summary", forbidden)
    for path in ("/overview", "/monthly", "/stake", "/reports"):
        assert web.request("GET", path)[0] == 200
    assert lines(home) == []


def test_the_browser_icon_request_is_not_a_problem(workspace):
    web, home = workspace
    assert web.request("GET", "/favicon.ico")[0] == 404
    assert lines(home) == []


def test_redaction_covers_spaces_quotes_and_file_addresses():
    r = problems.redact
    # Folder names with spaces must go whole, quoted or not.
    assert r("[Errno 2] No such file or directory: '/Users/someone/Library/Application Support/Validator Ledger/north/p.json'") \
        == "[Errno 2] No such file or directory: '[value]'"
    assert r("cannot open /Volumes/Some Drive/cases/North Star/raw") == "cannot open [path]"
    # Python quotes the value it could not read; that value was typed by the operator.
    assert r("invalid literal for int() with base 10: 'twelve hundred'") == "invalid literal for int() with base 10: '[value]'"
    assert r('bad "1500"') == 'bad "[value]"'
    assert r("see file:///Users/someone/north/p.json now") == "see file://… now"
    assert r("GET http://user:secret@x.example:8080/a failed") == "GET http://x.example:8080/… failed"


def test_a_failed_save_whose_form_cannot_be_redrawn_is_logged_once(workspace, monkeypatch):
    web, home = workspace
    form = Forms(web.get("/monthly?month=2025-02")).actions["p-month"]

    def missing(*args, **kwargs):
        raise KeyError("x")
    monkeypatch.setattr(practical_actions, "submit", missing)
    monkeypatch.setattr(web.server.app, "render", fail)
    send(web, dict(form, mainnet_usd="10"), 400)
    [entry] = lines(home)
    assert (entry["kind"], entry["status"], entry["action"], entry["error"]) == ("error", 400, "p-month", "KeyError")


def test_the_posted_action_name_is_redacted_and_cut(workspace, monkeypatch):
    web, home = workspace
    form = Forms(web.get("/monthly?month=2025-02")).actions["p-month"]
    monkeypatch.setattr(web.server.app, "apply", fail)
    send(web, dict(form, action=f"p-{ADDRESS}" + "-" * 200), 500)
    [entry] = lines(home)
    assert ADDRESS not in (home / problems.FILE).read_text()
    assert entry["action"] == ("p-[address]" + "-" * 200)[:64] and len(entry["action"]) == 64
