"""Validator names and icons on the dashboard pages. Lookups are stubbed; addresses are public examples."""
import re

import pytest

from tests.server import local_server
from tests.test_dashboard import post_and_finish
from tests.test_validators import CHORUS, KURASH, add, offline  # noqa: F401  (autouse fixture)
from validator_ledger import validator_info as info
from validator_ledger.dashboard_profile import read_profile
from validator_ledger.dashboard_validators import short_vote

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
IDENTITY = "244pbYAnCETRe2koFVUFiGCjXteBqzVb7ryPNcnMsgGZ"


def chain(monkeypatch, *, name="Example validator", website="https://example.org", icon=PNG, failed=False):
    calls = []

    def lookup(vote):
        calls.append(vote)
        if failed:
            return dict(account=None, identity=None, name=None, website=None, details=None, icon_url=None,
                        problem="Solana RPC could not be reached.", failed=True, responses=[])
        return dict(account="vote", identity=IDENTITY, name=name, website=website, details="Runs nodes.",
                    icon_url="https://images.example.org/v.png" if icon is not None else None,
                    problem=None, failed=False, responses=[])
    monkeypatch.setattr(info, "lookup", lookup)
    monkeypatch.setattr(info, "fetch_icon", lambda url: (icon, "image/png") if icon else (None, "The icon is larger than 512 KB."))
    return calls


def rail(page):
    return page.split("<aside>", 1)[1].split("</aside>", 1)[0]


def test_adding_a_validator_reads_its_name_and_icon(tmp_path, monkeypatch):
    calls = chain(monkeypatch)
    with local_server(tmp_path / "home") as web:
        root = add(web, KURASH)
        assert calls == [KURASH, KURASH] and info.read(root, vote=KURASH)["name"] == "Example validator"
        assert info.icon_file(root, vote=KURASH) == (PNG, "image/png")


def test_a_failed_lookup_never_changes_a_fetch(tmp_path, monkeypatch):
    chain(monkeypatch)
    with local_server(tmp_path / "home") as web:
        root = add(web, KURASH)
        chain(monkeypatch, failed=True)
        post_and_finish(web, "/settings", "p-retrieve")
        assert read_profile(root)["job"]["state"] == "Complete"
        assert info.read(root, vote=KURASH)["name"] == "Example validator"


def test_settings_refreshes_the_validator_info(tmp_path, monkeypatch):
    chain(monkeypatch, name="Old name")
    with local_server(tmp_path / "home") as web:
        root = add(web, KURASH)
        chain(monkeypatch, name="New name")
        post_and_finish(web, "/settings", "p-validator-info")
        assert info.read(root, vote=KURASH)["name"] == "New name"
        assert read_profile(root)["job"]["state"] == "Complete"


def test_the_on_chain_name_is_used_only_for_an_unnamed_validator(tmp_path, monkeypatch):
    chain(monkeypatch)
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        add(web, CHORUS, name="My own name")
        main = web.get("/validators").decode().split("<main", 1)[1]
        assert "Example validator" in main and "My own name" in main
        assert main.count("Example validator") == 1            # the named one keeps its name
        assert "My own name" in rail(web.get("/overview").decode())      # the open one is the last added


def test_the_icon_replaces_the_initials_and_is_served_by_the_app(tmp_path, monkeypatch):
    chain(monkeypatch)
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        main = web.get("/validators").decode().split("<main", 1)[1]
        ids = re.findall(r'<img class="initials" src="/validator-icon\?id=([0-9a-f]+)" alt="">', main)
        assert len(ids) == 1 and f'src="/validator-icon?id={ids[0]}"' in rail(web.get("/overview").decode())
        assert web.request("GET", f"/validator-icon?id={ids[0]}") == (200, PNG)
        assert web.request("GET", "/validator-icon?id=unknown")[0] == 404


def test_without_an_icon_the_initials_stay(tmp_path, monkeypatch):
    chain(monkeypatch, icon=None)
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        page = web.get("/validators").decode()
        assert '<span class="initials" aria-hidden="true">EV</span>' in page and "/validator-icon" not in page


def test_names_from_the_chain_are_escaped(tmp_path, monkeypatch):
    chain(monkeypatch, name='<b onclick="x">Bold</b>')
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        for path in ("/validators", "/settings"):
            page = web.get(path).decode()
            assert "<b onclick" not in page and "&lt;b onclick=&quot;x&quot;&gt;Bold&lt;/b&gt;" in page


@pytest.mark.parametrize("website, linked", [("https://example.org", True), ("http://example.org", False)])
def test_settings_shows_the_info_and_links_only_https(tmp_path, monkeypatch, website, linked):
    chain(monkeypatch, website=website, icon=b"")
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        panel = web.get("/settings").decode().split('id="validator-info"', 1)[1].split("</section>", 1)[0]
        assert "Example validator" in panel and "Runs nodes." in panel and short_vote(IDENTITY) in panel
        assert "Refresh validator info" in panel and 'value="p-validator-info"' in panel
        assert (f'<a href="{website}" rel="noopener noreferrer">' in panel) is linked and website in panel
        assert "The icon is larger than 512 KB." in panel


def test_credential_like_on_chain_text_never_breaks_a_page(tmp_path, monkeypatch):
    chain(monkeypatch, name="Bearer Validators")
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        add(web, CHORUS, name="My own name")
        for path in ("/overview", "/validators", "/settings", "/setup"):
            status, body = web.request("GET", path)
            assert status == 200 and b"Bearer Validators" not in body, path


def test_the_printable_statement_is_titled_with_the_validator_name(tmp_path, monkeypatch):
    chain(monkeypatch)
    with local_server(tmp_path / "home") as web:
        add(web, KURASH)
        printed = web.get("/download?kind=print").decode()
    assert "<h1>Example validator</h1>" in printed and "<title>Example validator · financial statement</title>" in printed
