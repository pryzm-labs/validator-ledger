"""Optional API keys: the .env template, how each key is reported, and what happens without one."""
import html
import re
from pathlib import Path

import pytest

from scripts.check_privacy import inspect_body
from tests import test_monthly_ledger as ledger
from tests.server import local_server
from validator_ledger import keys, practical_market_prices, svt

SVT, BIRDEYE = b"SVT" + b"_API_KEY=", b"BIRDEYE" + b"_API_KEY="     # split so the privacy check never matches this file
TEMPLATE = SVT + b"\n" + BIRDEYE + b"\n"
STAND_IN = "SYNTHETICKEYVALUE123"


def no_key():
    return None


def bad_key():
    raise ValueError("Invalid synthetic key")


def test_the_env_template_lists_both_keys_empty():
    assert Path(__file__).resolve().parents[1].joinpath(".env.example").read_bytes() == TEMPLATE
    inspect_body(".env.example", TEMPLATE)
    for body in (SVT + b"\n", SVT + b"\n" + BIRDEYE + b"abc\n"):
        with pytest.raises(SystemExit):
            inspect_body(".env.example", body)


def test_a_filled_birdeye_key_is_caught_anywhere():
    with pytest.raises(SystemExit):
        inspect_body("notes.md", BIRDEYE + STAND_IN.encode() + b"\n")


@pytest.mark.parametrize("svt_key, birdeye_key, expected", [
    (lambda *a: STAND_IN, lambda: STAND_IN, ["SVT key found.", "Birdeye key found."]),
    (lambda *a: None, no_key, ["No SVT key (SVT_API_KEY).", "No Birdeye key (BIRDEYE_API_KEY)."]),
    (lambda *a: bad_key(), bad_key, ["The SVT key (SVT_API_KEY) is not valid.",
                                     "The Birdeye key (BIRDEYE_API_KEY) is not valid."]),
])
def test_each_key_is_reported_without_its_value(monkeypatch, svt_key, birdeye_key, expected):
    monkeypatch.setattr(svt, "credential", svt_key)
    monkeypatch.setattr(practical_market_prices, "credential", birdeye_key)
    lines = [row["line"] for row in keys.status()]
    assert lines == expected
    assert all(STAND_IN not in line for line in keys.startup_lines())


def test_startup_says_how_to_add_a_missing_key(monkeypatch):
    monkeypatch.setattr(svt, "credential", lambda *a: STAND_IN)
    monkeypatch.setattr(practical_market_prices, "credential", lambda: STAND_IN)
    assert keys.startup_lines() == ["SVT key found.", "Birdeye key found."]
    monkeypatch.setattr(practical_market_prices, "credential", no_key)
    assert keys.startup_lines()[-1] == "Add keys to .env in the project folder. The README explains how to get them."


@pytest.mark.reads_keys
@pytest.mark.parametrize("svt_key, birdeye_key", [(no_key, lambda: STAND_IN), (lambda *a: STAND_IN, no_key),
                                                   (lambda *a: STAND_IN, bad_key)])
def test_the_dashboard_does_not_start_without_both_keys(tmp_path, monkeypatch, capsys, svt_key, birdeye_key):
    from validator_ledger import dashboard, dashboard_http
    started = []
    monkeypatch.setattr(dashboard_http, "serve", lambda *a, **k: started.append(a))
    monkeypatch.setattr(svt, "credential", lambda *a: svt_key())
    monkeypatch.setattr(practical_market_prices, "credential", birdeye_key)
    monkeypatch.setattr("sys.argv", ["validator-ledger-dashboard", "--home", str(tmp_path / "home")])
    with pytest.raises(SystemExit) as stopped:
        dashboard.main()
    assert stopped.value.code == 1 and started == []
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Validator Ledger needs both API keys to run." in text
    assert "Add keys to .env in the project folder. The README explains how to get them." in text
    assert STAND_IN not in text


@pytest.mark.reads_keys
def test_the_dashboard_starts_with_both_keys(tmp_path, monkeypatch):
    from validator_ledger import dashboard, dashboard_http
    started = []
    monkeypatch.setattr(dashboard_http, "serve", lambda *a, **k: started.append(a))
    monkeypatch.setattr(svt, "credential", lambda *a: STAND_IN)
    monkeypatch.setattr(practical_market_prices, "credential", lambda: STAND_IN)
    monkeypatch.setattr("sys.argv", ["validator-ledger-dashboard", "--home", str(tmp_path / "home")])
    dashboard.main()
    assert len(started) == 1


@pytest.mark.reads_keys
def test_a_fetch_is_refused_when_a_key_goes_missing(tmp_path, monkeypatch):
    from urllib.parse import urlencode
    from tests.server import Forms
    from validator_ledger import keys
    from validator_ledger.dashboard_profile import read_profile
    # This test lifts the suite's key stubs, so both keys are set to "not set" here: nothing real is read.
    monkeypatch.setattr(svt, "credential", lambda *a: None)
    monkeypatch.setattr(practical_market_prices, "credential", no_key)
    with local_server(tmp_path / "home") as web:
        with monkeypatch.context() as present:              # build offline with the gate lifted
            present.setattr(keys, "require", lambda: None)
            ledger.build(web, tmp_path / "ledger")
        before = read_profile(tmp_path / "ledger")["job"]
        fields = Forms(web.get("/settings")).actions["p-retrieve"]
        origin = "http://127.0.0.1:" + str(web.server.server_port)
        status, body = web.request("POST", "/action", urlencode(fields),
                                   {"Content-Type": "application/x-www-form-urlencoded", "Origin": origin})
        assert "Validator Ledger needs both API keys to fetch data." in html.unescape(body.decode()), status
        assert read_profile(tmp_path / "ledger")["job"] == before


@pytest.fixture
def workspace(tmp_path):
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        yield web


def test_settings_lists_the_keys_without_values(workspace, monkeypatch):
    monkeypatch.setattr(svt, "credential", lambda *a: STAND_IN)
    settings = html.unescape(workspace.get("/settings").decode())
    assert 'id="keys"' in settings and STAND_IN not in settings
    assert "<td>SVT<br><code>SVT_API_KEY</code></td><td>Found</td>" in settings
    assert "<td>Birdeye<br><code>BIRDEYE_API_KEY</code></td><td>Not set</td>" in settings
    assert "optional" not in settings.lower().split('id="keys"')[1].split("</section>")[0]
