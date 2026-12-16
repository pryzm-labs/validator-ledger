"""The dashboard's light and dark modes: the saved choice, the page shell and the Settings control."""
import json

import pytest

from tests.server import Forms, local_server
from tests.test_forms import blocked_job, end_job, send
from tests.test_monthly_ledger import build
from tests.test_validators import offline, two_validators  # noqa: F401 (offline is a fixture)
from validator_ledger.dashboard_profile import read_profile
from validator_ledger.dashboard_appearance import THEMES, read_theme, save_theme, theme_attribute
from validator_ledger.dashboard_profile import InputError

META = b'<meta name="color-scheme" content="light dark">'
DARK_META = b'<meta name="color-scheme" content="dark">'


def test_read_theme_defaults_to_system(tmp_path):
    assert read_theme(tmp_path) == "system"
    for broken in ("{", '{"version": 1, "theme": "blue"}', '["dark"]', '{"version": 1}'):
        (tmp_path / "appearance.json").write_text(broken)
        assert read_theme(tmp_path) == "system", broken
    (tmp_path / "appearance.json").unlink()
    (tmp_path / "appearance.json").mkdir()
    assert read_theme(tmp_path) == "system"


def test_save_theme_round_trips(tmp_path):
    assert THEMES == ("system", "light", "dark")
    for theme in ("dark", "light", "system"):
        save_theme(tmp_path, theme)
        assert read_theme(tmp_path) == theme
    with pytest.raises(InputError, match="Choose System, Light or Dark."):
        save_theme(tmp_path, "blue")
    assert read_theme(tmp_path) == "system"


def test_theme_attribute():
    assert theme_attribute("system") == ""
    assert theme_attribute("dark") == ' data-theme="dark"'
    assert theme_attribute("light") == ' data-theme="light"'


def test_pages_carry_the_saved_mode(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        page = web.get("/setup")
        assert META in page and b"data-theme" not in page
        save_theme(home, "dark")
        assert b'<html lang="en" data-theme="dark">' in web.get("/setup")
        build(web, tmp_path / "ledger")
        for path in ("/overview", "/validators", "/settings", "/monthly"):
            page = web.get(path)
            assert b'<html lang="en" data-theme="dark">' in page and DARK_META in page, path
        save_theme(home, "system")
        assert b"data-theme" not in web.get("/overview")


def test_the_error_page_carries_the_mode(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        save_theme(home, "dark")
        status, page = web.request("GET", "/no-such-page")
        assert status == 404
        assert b'<html lang="en" data-theme="dark">' in page and DARK_META in page


def test_settings_offers_the_three_modes(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        page = web.get("/settings").decode()
        assert '<a href="#appearance">Appearance</a>' in page and 'id="appearance"' in page
        assert page.index('id="retrieval"') < page.index('id="appearance"') < page.index('id="workspace"')
        assert "<legend>Theme</legend>" in page and "Follows this computer&#x27;s light or dark setting" in page
        assert page.count('type="radio" name="theme"') == 3 and "Save appearance" in page
        assert 'name="theme" value="system" checked' in page


def test_saving_a_mode(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        before = read_profile(tmp_path / "ledger")
        fields = dict(Forms(web.get("/settings")).actions["appearance"], theme="dark")
        assert web.server.app.apply(fields, {}) == "/settings?done=appearance#appearance"
        page = web.get("/settings?done=appearance").decode()
        assert "Appearance saved." in page and '<html lang="en" data-theme="dark">' in page
        assert 'name="theme" value="dark" checked' in page
        assert json.loads((home / "appearance.json").read_text()) == {"version": 1, "theme": "dark"}
        assert read_profile(tmp_path / "ledger")["revision"] == before["revision"]
    with local_server(home) as web:
        assert b'data-theme="dark"' in web.get("/overview")


def test_an_unknown_mode_is_refused_on_its_form(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        page = web.post("/settings", "appearance", {"theme": "blue"}, expected=400).decode()
        assert "Choose System, Light or Dark." in page and 'id="appearance"' in page
        assert not (home / "appearance.json").exists()
        assert 'name="theme" value="system" checked' in page          # the saved choice stays chosen
        save_theme(home, "dark")
        page = web.post("/settings", "appearance", {"theme": "blue"}, expected=400).decode()
        chosen = page.split('id="appearance"')[1].split("</form>")[0]
        assert 'name="theme" value="dark" checked' in chosen and chosen.count(" checked") == 1


def test_the_mode_saves_during_a_fetch(tmp_path, monkeypatch):
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        form = Forms(web.get("/settings")).actions["appearance"]
        release = blocked_job(web, monkeypatch)
        job = read_profile(tmp_path / "ledger")["job"]
        assert 'name="theme"' in web.get("/settings").decode().split('id="appearance"')[1].split("</form>")[0]
        assert "disabled" not in web.get("/settings").decode().split('id="appearance"')[1].split("</form>")[0]
        send(web, dict(form, theme="light"), 303)
        assert read_theme(home) == "light" and read_profile(tmp_path / "ledger")["job"] == job
        end_job(web, release)


def test_the_mode_saves_from_another_validators_page(tmp_path, offline):
    home = tmp_path / "home"
    with local_server(home, require_login=False) as web:
        first, second, first_id, second_id = two_validators(web, tmp_path)
        stale = Forms(web.get("/settings")).actions["appearance"]
        web.post("/validators", "switch", dict(id=first_id))
        send(web, dict(stale, theme="dark"), 303)
        assert read_theme(home) == "dark"
        assert b'data-theme="dark"' in web.get("/overview")
        web.post("/validators", "switch", dict(id=second_id))
        assert b'data-theme="dark"' in web.get("/monthly")


def test_a_pathological_file_never_stops_a_page(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        (home / "appearance.json").write_text("[" * 100000)
        assert read_theme(home) == "system"
        assert b"data-theme" not in web.get("/overview")
        status, page = web.request("GET", "/no-such-page")
        assert status == 404 and b"<html" in page


def test_the_color_scheme_hint_follows_the_saved_mode(tmp_path):
    # The browser's own controls and scrollbars match a forced mode; System lets the browser choose.
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        for theme, content in (("light", b"light"), ("dark", b"dark"), ("system", b"light dark")):
            save_theme(home, theme)
            for path in ("/overview", "/settings", "/no-such-page"):
                page = web.request("GET", path)[1]
                assert page.count(b'<meta name="color-scheme"') == 1, (theme, path)
                assert b'<meta name="color-scheme" content="' + content + b'">' in page, (theme, path)


def test_saving_a_mode_leaves_the_printable_statement_unchanged(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        build(web, tmp_path / "ledger")
        before = web.get("/download?kind=print")
        assert b"<table" in before
        for theme in ("dark", "light"):
            send(web, dict(Forms(web.get("/settings")).actions["appearance"], theme=theme), 303)
            assert read_theme(home) == theme and web.get("/download?kind=print") == before, theme


def test_a_mode_saves_with_no_validator_open(tmp_path):
    home = tmp_path / "home"
    with local_server(home) as web:
        token = Forms(web.get("/setup")).actions["open"]["token"]
        send(web, dict(action="appearance", theme="dark", token=token), 303)
        assert read_theme(home) == "dark"
        page = web.get("/setup")
        assert b'<html lang="en" data-theme="dark">' in page and b'value="practical-create"' in page   # still nothing open
