"""Guided setup: from a vote account to the first result, through the local dashboard."""
from html import unescape

import pytest

from tests.server import local_server
from tests.test_dashboard import MONTH, finish_job, post_and_finish, synthetic_sources
from validator_ledger import practical_revenue
from validator_ledger.dashboard_profile import VOTES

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
        post_and_finish(web, "/setup", "practical-create", dict(vote=KURASH, start_month=MONTH, end_month=MONTH))
        page = unescape(web.get("/stake?view=wallets").decode())
    assert "How you know this wallet is yours, for example “my staking wallet”." in page
    assert "Stake isn’t counted without an Owned from date." in page
    for name, hint in (("ownership_declaration", "declaration-hint"), ("start_date", "owned-from-hint")):
        control = page.split(f'name="{name}"')[1].split(">")[0]
        assert f'aria-describedby="{hint}"' in control and f'id="{hint}"' in page
