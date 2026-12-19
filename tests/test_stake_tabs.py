"""Your stake: one page with five tabs, each with its own address and only its own work."""
import html
import re

import pytest

from tests.public_accounts import WALLET
from tests.server import local_server
from tests.test_dashboard import synthetic_example
from tests.test_multi_stake import combined_example
from validator_ledger import practical_stake_tabs as tabs


@pytest.fixture
def stake(tmp_path):
    # Function scope on purpose: the suite's offline guards are function-scoped, and a wider fixture would run the real fetch.
    with local_server(tmp_path / "home") as web:
        root = tmp_path / "synthetic"
        combined_example(web, root)
        yield web, root


def redirect(web, path):
    code, _ = web.request("GET", path)
    assert code == 303, (path, code)
    from http.client import HTTPConnection
    conn = HTTPConnection("127.0.0.1", web.server.server_port, timeout=30)
    try:
        conn.request("GET", path, headers={"Authorization": web.authorization} if web.authorization else {})
        return conn.getresponse().getheader("Location")
    finally:
        conn.close()


def count(monkeypatch, module, name):
    """Record each call of module.name: its mode argument where it has one."""
    calls, original = [], getattr(module, name)

    def wrapper(*args, **kwargs):
        calls.append(args[3] if len(args) > 3 else kwargs.get("mode", "A"))
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, wrapper)
    return calls


@pytest.mark.parametrize("query, tab", [
    ({}, "summary"), ({"view": "epochs"}, "epochs"), ({"view": "capital"}, "capital"), ({"view": "nope"}, "summary"),
    ({"view": "stake"}, "summary"), ({"wallets": "edit"}, "wallets"), ({"wallet": "abc"}, "wallets"),
    ({"epoch": "801"}, "epochs"), ({"holdings": "1"}, "epochs"), ({"view": "scenarios", "epoch": "801"}, "scenarios")])
def test_the_tab_comes_from_view_then_legacy_parameters(query, tab):
    assert tabs.current_tab(query) == tab


def test_every_tab_has_an_address_and_marks_itself_current(stake):
    web, _ = stake
    assert [name for _, name in tabs.TABS.values()] == ["Summary", "By epoch", "Wallets", "Scenarios", "Kamino"]
    for address, name in tabs.TABS.values():
        page = web.get(address).decode()
        assert "<h1>Your stake</h1>" in page, address
        nav = page.split('aria-label="Your stake views"')[1].split("</nav>")[0]
        assert f'<a href="{html.escape(address)}" aria-current="page" data-swap=".page">{name}</a>' in nav
        assert re.findall(r'<a href="/stake[^"]*"(?: aria-current="page")? data-swap="\.page">([^<]+)</a>', nav) == [
            n for _, n in tabs.TABS.values()]


def test_the_sidebar_lists_your_stake_after_the_ledger_and_no_scenarios(stake):
    web, _ = stake
    side = web.get("/overview").decode().split("<main")[0]
    assert side.index("Monthly ledger") < side.index("Your stake") < side.index("Reports &amp; evidence")
    assert "Scenarios" not in side and "Personal stake" not in side


def test_compare_redirects_to_the_scenarios_tab_and_keeps_its_query(stake):
    web, _ = stake
    assert redirect(web, "/compare") == "/stake?view=scenarios"
    assert redirect(web, "/compare?retrieval=abc") == "/stake?view=scenarios&retrieval=abc"
    assert redirect(web, "/compare?view=wallets&retrieval=abc") == "/stake?view=scenarios&retrieval=abc"
    assert redirect(web, "/compare?view=epochs") == "/stake?view=scenarios"
    assert b"Revenue scenarios" in web.get("/stake?view=scenarios")


def test_the_wallets_tab_holds_the_form_and_the_coverage(stake):
    web, _ = stake
    page = web.get("/stake?view=wallets").decode()
    assert '"p-wallet"' in page and "Monthly directed stake coverage" in page and "Synthetic wallet A" in page
    assert '<section class="panel" id="wallets"><h2>Wallets and ownership dates</h2>' in page
    for gone in ("Attribution by epoch", "Revenue scenarios", "Manage wallets"):
        assert gone not in page
    assert '"p-wallet"' in web.get("/stake?wallets=edit").decode()
    assert f'value="{WALLET}"' in web.get("/stake?wallet=" + WALLET).decode()


def test_the_wallets_tab_builds_no_statement(stake, monkeypatch):
    from validator_ledger import practical_statement as model
    web, _ = stake
    calls = count(monkeypatch, model, "statement")
    web.get("/stake?view=wallets")
    assert calls == []


def test_the_wallets_tab_without_a_wallet_shows_only_the_form(tmp_path):
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic")
        page = web.get("/stake?view=wallets").decode()
        assert '"p-wallet"' in page and "Monthly directed stake coverage" not in page


def cards(page):
    return dict(re.findall(r'<span class="metric-label">([^<]+)(?:<button.*?</noscript>)?</span><strong>(.*?)</strong>', page, re.S))


def test_by_epoch_holds_the_panel_inputs_and_vault_records(stake):
    web, _ = stake
    page = web.get("/stake?view=epochs&epoch=800").decode()
    for present in ("Attribution by epoch", "Historical wallet observations", "Historical SFDP inputs",
                    '<details id="vault-records"', 'name="view" value="epochs"', '<option value="800" selected',
                    'href="/stake#providers"', "Download private personal contribution report"):
        assert present in page, present
    for gone in ('"p-provider-selection"', "Monthly effect of selected stake", "Revenue scenarios", '"p-wallet"',
                 "Revenue with and without your stake"):
        assert gone not in page, gone
    assert '<option value="800" selected' in web.get("/stake?epoch=800").decode()
    # Epoch 801 of the hand-worked example: 10,000 + 4,000 direct, 2,000 JPool matching, 12,800 dependent SFDP matching.
    latest = cards(web.get("/stake?view=epochs").decode())
    assert latest["Validator active stake"] == "100,000.00 SOL" and latest["Your direct stake"] == "14,000.00 SOL"
    assert latest["Your pool matching"] == "2,000.00 SOL" and latest["Your SFDP matching"] == "12,800.00 SOL"


def test_by_epoch_builds_no_statement(stake, monkeypatch):
    from validator_ledger import practical_statement as model
    web, _ = stake
    calls = count(monkeypatch, model, "statement")
    web.get("/stake?view=epochs")
    assert calls == []


def plain(page):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", page)))


def test_the_summary_answers_for_the_period(stake):
    web, _ = stake
    page = web.get("/stake").decode()
    # Two epochs each earn 100 SOL less 10 SOL of fixed voting fees: 180 SOL recorded. The selection removes
    # 16 SOL in the first epoch and 28.8 SOL in the second: 44.8 SOL, and 44.8 / 180 = 24.9%.
    assert ("Over February 2025, the stake you selected accounts for 44.80 SOL of 180.00 SOL net protocol revenue (24.9%)."
            in plain(page))
    top = cards(page)
    assert top["Your direct stake"] == "14,000.00 SOL" and top["Your SFDP matching"] == "12,800.00 SOL"
    for present in ('Epoch 801 · <a href="/stake?view=epochs&amp;epoch=801">see every epoch</a>', '"p-provider-selection"',
                    '<section class="panel" id="providers"><h2>Providers and matching</h2>',
                    "Monthly effect of selected stake", "135.2"):
        assert present in page, present
    for gone in ('"p-vault-estimate"', "Attribution by epoch", "Revenue scenarios", '"p-wallet"', "<details><summary>Providers and matching",
                 "Revenue with and without your stake", "Pool matching and bonuses"):
        assert gone not in page, gone


def test_the_summary_builds_only_the_recorded_and_selected_statements(stake, monkeypatch):
    from validator_ledger import practical_directed_history, practical_statement as model
    web, _ = stake
    calls = count(monkeypatch, model, "statement")
    scans = count(monkeypatch, practical_directed_history, "saved_wallet_history")
    web.get("/stake")
    assert sorted(calls) == ["A", "E"] and scans == []


SOL = 1_000_000_000
PROFILE = dict(start_month="2025-02", end_month="2025-03")


def month(name, net, **extra):
    return dict(month=name, net=None if net is None else net * SOL, **extra)


def test_the_period_sentence_states_a_complete_period():
    recorded = [month("2025-02", 100), month("2025-03", 80)]
    adjusted = [month("2025-02", 70), month("2025-03", 65.2)]
    assert plain(tabs.period_sentence(PROFILE, recorded, adjusted)) == (
        "Over February–March 2025, the stake you selected accounts for 44.80 SOL of 180.00 SOL net protocol revenue (24.9%).")


def test_the_period_sentence_gives_a_minimum_when_a_month_is_blank_or_partial():
    recorded = [month("2025-02", 100), month("2025-03", 80)]
    blank = [month("2025-02", 70), month("2025-03", None, stake_gap_sources=["JPool"])]
    text = plain(tabs.period_sentence(PROFILE, recorded, blank))
    # Only February is comparable: 100 - 70 = 30 of 100 SOL.
    assert "accounts for at least 30.00 SOL of 100.00 SOL net protocol revenue, complete in 1 of 2 months." in text
    assert "%" not in text and "JPool" in text
    partial = [month("2025-02", 70), month("2025-03", 65.2, partial_stake_adjustment=True, stake_gap_sources=["Definity"])]
    text = plain(tabs.period_sentence(PROFILE, recorded, partial))
    # March is summed but only partly covered, so only February counts as complete.
    assert "accounts for at least 44.80 SOL of 180.00 SOL net protocol revenue, complete in 1 of 2 months." in text
    assert "%" not in text and "Definity" in text


def test_the_period_sentence_says_when_nothing_is_known():
    recorded = [month("2025-02", 100), month("2025-03", 80)]
    unknown = [month("2025-02", None), month("2025-03", None)]
    assert plain(tabs.period_sentence(PROFILE, recorded, unknown)) == "Not enough stake data yet for a period figure."
    assert plain(tabs.period_sentence(PROFILE, [], [])) == "Not enough stake data yet for a period figure."


def test_the_summary_prompts_for_a_wallet(tmp_path):
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic")
        page = web.get("/stake").decode()
        assert '<a href="/stake?view=wallets">Add a wallet</a>' in page and '"p-provider-selection"' in page


def test_scenarios_keeps_every_comparison_and_drops_the_selected_table(stake, monkeypatch):
    from validator_ledger import practical_directed_history, practical_statement as model
    web, _ = stake
    calls = count(monkeypatch, model, "statement")
    scans = count(monkeypatch, practical_directed_history, "saved_wallet_history")
    page = web.get("/stake?view=scenarios").decode()
    for present in ('id="revenue-scenarios"><h2>Revenue scenarios</h2>', '"p-pools"',
                    'id="stake-earnings"><h2>Your direct stake</h2>', "Est. difference · USD", "Estimated difference",
                    "Pool matching and bonuses", "Estimated earnings from pool matching", 'href="/stake#monthly-effect"'):
        assert present in page, present
    for gone in ("Selected providers and matching", "Break-even workload", "Workload and compensation sensitivity",
                 '"p-provider-selection"'):
        assert gone not in page, gone
    assert sorted(calls) == ["A", "B", "C", "D"] and scans == []
    # B removes the 14,000 SOL of direct stake in both epochs: 180 - 28 = 152 SOL. C also removes 2,000 SOL of matching: 148.
    assert "<td>Estimated without personal stake</td><td>152.00</td>" in page
    assert "<td>Estimated without your stake and matching</td><td>148.00</td>" in page


def test_the_ledger_shows_the_recorded_workload_sections(stake):
    web, _ = stake
    page = web.get("/monthly").decode()
    assert ('<details id="labor-scenarios"><summary>Break-even workload and annual compensation · recorded</summary>'
            in page)
    assert "Workload and compensation sensitivity" not in page and 'id="labor-sensitivity"' not in page
    assert page.index('id="earned-revenue"') < page.index('id="expenses"') < page.index('id="labor-scenarios"')
    section = page.split('id="labor-scenarios"')[1].split("</details>")[0]
    assert "<table" in section and "2025-02" in section
    # The panel says what it is for, ahead of its table.
    hint = ('<p class="hint">What each month’s operating profit would pay for your time: the hours it covers at your '
            'rate, or the yearly full-time salary your recorded hours earned. A dash means the month made a loss or its result is unknown.</p>')
    assert hint in section and section.index(hint) < section.index("<table")


def test_no_link_points_at_a_removed_address(stake):
    from tests.test_dashboard import HISTORICAL_REVIEW
    web, _ = stake
    for address in [a for a, _ in tabs.TABS.values()] + ["/overview", "/monthly", "/settings", HISTORICAL_REVIEW]:
        page = web.get(address).decode()
        for stale in ('href="/compare', "wallets=edit", 'href="/stake#provider-coverage"', 'href="/stake#observation"',
                      "Personal stake", 'href="/stake?epoch='):
            assert stale not in page, (address, stale)


@pytest.mark.parametrize("action, tab", [("p-wallet", "wallets"), ("p-provider-observation", "epochs"), ("p-sfdp", "epochs"),
                                         ("p-provider-selection", "summary"), ("p-vault-estimate", "summary"),
                                         ("p-pools", "scenarios"), ("p-capital-settings", "capital"),
                                         ("p-lst-pool", "wallets")])
def test_a_form_lives_on_its_tab(action, tab):
    from validator_ledger import practical_forms
    section, query = practical_forms.home(action, {"epoch": "801"})
    assert section == "stake" and tabs.current_tab(query) == tab


def saved_at(web, page, action, changes):
    """Post a form and return where the dashboard sends the browser."""
    from http.client import HTTPConnection
    from urllib.parse import urlencode
    from tests.server import Forms
    fields = {**Forms(web.get(page)).actions[action], **changes}
    conn = HTTPConnection("127.0.0.1", web.server.server_port, timeout=30)
    try:
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://127.0.0.1:{web.server.server_port}"}
        if web.authorization:
            headers["Authorization"] = web.authorization
        conn.request("POST", "/action", urlencode(fields), headers)
        response = conn.getresponse()
        assert response.status == 303, response.read().decode()
        return response.getheader("Location")
    finally:
        conn.close()


def test_a_save_returns_to_its_tab(stake):
    web, _ = stake
    assert saved_at(web, "/stake", "p-provider-selection", dict(Native="yes", direct="yes")).startswith("/stake?done=")
    assert saved_at(web, "/stake?view=scenarios", "p-pools", dict(pools="JPool")).startswith("/stake?view=scenarios&")
    observation = dict(epoch="801", provider="Native", wallet=WALLET, coverage="confirmed absent",
                       evidence="Synthetic absence")
    assert saved_at(web, "/stake?view=epochs", "p-provider-observation", observation).startswith(
        "/stake?view=epochs&epoch=801&")


def test_the_bookmark_script_maps_old_stake_fragments():
    from validator_ledger.dashboard_html import DASHBOARD_SCRIPTS
    script = DASHBOARD_SCRIPTS["/tab-bookmarks.js"][0].decode()
    for mapping in ('"#provider-coverage": "epochs"', '"#observation": "epochs"', '"#directed-history": "wallets"',
                    '"#wallets": "wallets"', '"#stake-earnings": "scenarios"'):
        assert mapping in script, mapping
    assert 'searchParams.get("view") === view' in script and "keepHash" in script
    # The script loads only on Stake and Reports, so it maps no other page.
    assert '"/monthly"' not in script


def test_an_old_bookmark_whose_tab_the_server_opened_loads_once(stake):
    from validator_ledger.dashboard_html import DASHBOARD_SCRIPTS
    web, _ = stake
    # /stake?epoch=N#provider-coverage already opens By epoch, marked as the current tab.
    page = web.get("/stake?epoch=801").decode()
    nav = re.search(r'<nav class="view-nav"[^>]*>(.*?)</nav>', page, re.S).group(1)
    assert re.search(r'<a href="/stake\?view=epochs" aria-current="page"', nav)
    # The script reads that mark and leaves the page alone instead of loading it again.
    script = DASHBOARD_SCRIPTS["/tab-bookmarks.js"][0].decode()
    assert '.view-nav a[aria-current="page"]' in script


def test_every_stake_tab_loads_the_bookmark_script(stake):
    web, _ = stake
    for address, _ in tabs.TABS.values():
        assert b"/tab-bookmarks.js" in web.get(address), address


def test_every_tab_renders_in_each_workspace_state(stake, tmp_path):
    from validator_ledger.dashboard_profile import read_profile, write_profile
    web, root = stake
    addresses = [a for a, _ in tabs.TABS.values()]
    profile = read_profile(root)
    write_profile(root, dict(profile, job=dict(profile["job"], state="Running", kind="wallets")))
    for address in addresses:
        assert b"data-retrieval=" in web.get(address), address
    failed = read_profile(root)
    failed.pop("revenue_digest", None)
    write_profile(root, dict(failed, job=dict(failed["job"], state="Failed", kind="revenue", message="Synthetic failure")))
    # Each tab names the failure once, with a way to retry, and keeps the tab bar and its own records.
    alert = '<p class="notice" role="alert">Synthetic failure <a href="/settings">Retry from Settings</a></p>'
    shows = {"summary": "to see what your stake earns.", "epochs": "to see each epoch.", "wallets": "Synthetic wallet A",
             "scenarios": None, "capital": 'id="kamino-positions"'}
    for key, (address, label) in tabs.TABS.items():
        page = web.get(address).decode()
        body = page[page.index('<div class="page">'):]
        assert body.count('role="alert"') == 1 and alert in body and "data-retrieval=" not in body, address
        assert re.search(r'<a href="%s" aria-current="page"[^>]*>%s</a>' % (re.escape(address), label), body), address
        if shows[key]:
            assert shows[key] in body, address
        # With no revenue statement, no tab offers revenue figures it cannot have.
        assert "Revenue scenarios" not in body and "Net protocol" not in body, address
    # Scenarios compares revenue only, so it holds nothing but the failure.
    scenarios = web.get("/stake?view=scenarios").decode()
    assert "<form" not in scenarios[scenarios.index('<div class="page">'):].split("</main>")[0]


def test_every_tab_renders_without_a_wallet(tmp_path):
    with local_server(tmp_path / "home") as web:
        synthetic_example(web, tmp_path / "synthetic")
        for address, _ in tabs.TABS.values():
            web.get(address)


def test_the_period_sentence_names_the_months_it_sums():
    # The period was extended to May but the saved statement still ends in February.
    extended = dict(start_month="2025-02", end_month="2025-05")
    text = plain(tabs.period_sentence(extended, [month("2025-02", 100)], [month("2025-02", 70)]))
    assert text == "Over February 2025, the stake you selected accounts for 30.00 SOL of 100.00 SOL net protocol revenue (30.0%)."


def test_by_epoch_links_estimate_status_to_the_wallets_tab(stake):
    web, _ = stake
    page = web.get("/stake?view=epochs").decode()
    assert 'href="#directed-history"' not in page
    for target in re.findall(r'href="#([\w-]+)"', page):
        assert f'id="{target}"' in page, target


def test_the_period_sentence_says_when_no_month_is_fully_covered():
    recorded = [month("2025-02", 100)]
    partial = [month("2025-02", 70, partial_stake_adjustment=True, stake_gap_sources=["Definity"])]
    text = plain(tabs.period_sentence(PROFILE, recorded, partial))
    assert "at least 30.00 SOL of 100.00 SOL net protocol revenue, with no month fully covered." in text
    assert "complete in 0" not in text


def test_the_period_sentence_gives_no_share_of_a_loss():
    # Recorded -5 and -3 SOL: -8 in all. The selection's months are -6 and -4, so it accounts for 1 + 1 = 2 SOL.
    recorded = [month("2025-02", -5), month("2025-03", -3)]
    adjusted = [month("2025-02", -6), month("2025-03", -4)]
    text = plain(tabs.period_sentence(PROFILE, recorded, adjusted))
    assert text == "Over February–March 2025, the stake you selected accounts for 2.00 SOL of -8.00 SOL net protocol revenue."
    zero = plain(tabs.period_sentence(PROFILE, [month("2025-02", 0)], [month("2025-02", -1)]))
    assert "%" not in zero


def test_the_period_sentence_names_a_month_without_recorded_revenue():
    recorded = [month("2025-02", 100), month("2025-03", None)]
    adjusted = [month("2025-02", 70), month("2025-03", 60)]
    text = plain(tabs.period_sentence(PROFILE, recorded, adjusted))
    assert "at least 30.00 SOL of 100.00 SOL net protocol revenue, complete in 1 of 2 months." in text
    assert "Missing recorded net protocol revenue for March 2025." in text


def test_scenarios_links_to_the_monthly_effect_only_when_summary_has_it(stake, monkeypatch):
    from validator_ledger import practical_statement as model
    web, _ = stake
    # A history with no epochs has no stake attribution, so Summary has no monthly effect panel to land on.
    original = model.revenue
    monkeypatch.setattr(model, "revenue", lambda *args, **kwargs: dict(original(*args, **kwargs), epochs=[]))
    summary = web.get("/stake").decode()
    assert "Fetch historical revenue" in summary and 'id="monthly-effect"' not in summary
    page = web.get("/stake?view=scenarios").decode()
    assert 'id="revenue-scenarios"' in page and "#monthly-effect" not in page


# Marinade bond, validator LSTs and Marinade matching on the pages, through the real forms.
BOND, LST = "Marinade bond", "Validator LST"
REFUSAL = "Only a pool that stakes with this validator alone can be added."
HINT = ("Add a liquid staking token whose pool stakes only with this validator. Tokens in your registered wallets "
        "count as your stake when Estimate historical stake gaps is on.")


def vote_of(root):
    from validator_ledger.dashboard_profile import read_profile
    return read_profile(root)["vote"]


def pool_address():
    from validator_ledger.stake_pools import POOL_PROGRAMS, find_program_address
    return find_program_address([b"synthetic pool"], POOL_PROGRAMS[1])[0]


def chain(monkeypatch, vote, validators=1, *, fail=False):
    """A pool account read from a synthetic chain: the Task 1 builder puts the validator list at WALLET."""
    from tests.test_stake_pools import synthetic_list_bytes, synthetic_pool_bytes
    from validator_ledger import practical_lst
    from validator_ledger.stake_pools import POOL_PROGRAMS
    entries = [{"vote": vote}] + [{"vote": WALLET}] * (validators - 1)
    accounts = {pool_address(): synthetic_pool_bytes(), WALLET: synthetic_list_bytes(entries)}
    reads = []

    def read(address):
        reads.append(address)
        if fail:
            raise OSError("synthetic RPC failure")
        return POOL_PROGRAMS[1], accounts[address]
    monkeypatch.setattr(practical_lst, "account_reader", lambda root, vote, **kwargs: read)
    return reads


def save_list(root, vote):
    """Save a synthetic Sanctum list that names the pool for this validator."""
    from validator_ledger import practical_lst
    text = (f'[[sanctum_lst_list]]\nname = "Synthetic Staked SOL"\nsymbol = "synSOL"\nmint = "{WALLET}"\n'
            f'pool = {{ program = "SanctumSpl", pool = "{pool_address()}", vote_account = "{vote}" }}\n')
    practical_lst.refresh_list(root, vote, read=lambda url: (200, text.encode()))


def lst_panel(page):
    return page.split('<section class="panel" id="liquid-staking">')[1].split("</section>")[0]


def test_adding_a_listed_pool_shows_it_in_the_panel(stake, monkeypatch):
    from validator_ledger import practical_lst
    web, root = stake
    vote = vote_of(root)
    save_list(root, vote)
    reads = chain(monkeypatch, vote)
    panel = lst_panel(web.get("/stake?view=wallets").decode())
    assert "<h2>Liquid staking tokens</h2>" in panel and HINT in plain(panel)
    assert f'<option value="{pool_address()}">Synthetic Staked SOL</option>' in panel and 'name="pool"' in panel
    web.post("/stake?view=wallets", "p-lst-pool", {"listed": pool_address()})
    # The listed choice still goes through the on-chain check.
    assert reads == [pool_address(), WALLET]
    assert [row["pool"] for row in practical_lst.pools(root, vote)] == [pool_address()]
    panel = lst_panel(web.get("/stake?view=wallets").decode())
    assert "Synthetic Staked SOL" in panel and pool_address() in panel and "<option" not in panel
    web.post("/stake?view=wallets", "p-lst-pool", {"remove": pool_address()})
    assert practical_lst.pools(root, vote) == []
    assert "Synthetic Staked SOL</td>" not in lst_panel(web.get("/stake?view=wallets").decode())


def test_adding_a_pool_says_it_takes_a_while(stake):
    web, root = stake
    panel = lst_panel(web.get("/stake?view=wallets").decode())
    # Said on the page, so it shows without scripts; with them the button says it is reading while it waits.
    assert "Adding a pool reads it on chain, which can take up to half a minute." in plain(panel)
    assert '<button type="submit" data-busy="Reading the pool…">Add pool</button>' in panel


def test_without_a_saved_list_only_the_address_field_shows(stake, monkeypatch):
    from validator_ledger import practical_lst
    web, root = stake
    panel = lst_panel(web.get("/stake?view=wallets").decode())
    assert "<select" not in panel and 'name="pool"' in panel
    assert "Pools listed for this validator appear here after the first fetch." in panel
    chain(monkeypatch, vote_of(root))
    web.post("/stake?view=wallets", "p-lst-pool", {"pool": pool_address()})
    assert [row["pool"] for row in practical_lst.pools(root, vote_of(root))] == [pool_address()]


def test_a_pasted_multi_validator_pool_is_refused_in_place(stake, monkeypatch):
    from validator_ledger import practical_lst
    web, root = stake
    chain(monkeypatch, vote_of(root), validators=2)
    page = web.post("/stake?view=wallets", "p-lst-pool", {"pool": pool_address()}, expected=400).decode()
    panel = lst_panel(page)
    assert re.search(r'name="pool"[^>]*aria-invalid="true"', panel) or re.search(r'aria-invalid="true"[^>]*name="pool"', panel)
    assert f'<span class="field-error" role="alert" id="error-pool" data-rejection>{html.escape(REFUSAL)}</span>' in panel
    assert practical_lst.pools(root, vote_of(root)) == []


def test_a_pool_that_cannot_be_read_saves_nothing(stake, monkeypatch):
    from validator_ledger import practical_lst
    web, root = stake
    chain(monkeypatch, vote_of(root), fail=True)
    page = web.post("/stake?view=wallets", "p-lst-pool", {"pool": pool_address()}, expected=400).decode()
    assert "The pool couldn’t be read. Try again later." in plain(lst_panel(page))
    assert practical_lst.pools(root, vote_of(root)) == []
    empty = web.post("/stake?view=wallets", "p-lst-pool", {}, expected=400).decode()
    assert "Choose a listed pool or enter a pool address." in plain(lst_panel(empty))


@pytest.mark.parametrize("reply, message", [
    (b"<html>Service busy</html>", "The pool couldn’t be read. Try again later."),
    (b'{"jsonrpc":"2.0","id":7,"result":null}', "The pool couldn’t be read. Try again later."),
    # An answer that reads cleanly but holds no account says the address isn't a pool.
    (b'{"jsonrpc":"2.0","id":1,"result":{"value":null}}', "This address isn’t a supported stake pool."),
])
def test_a_garbled_chain_reply_is_unread_not_unsupported(stake, monkeypatch, reply, message):
    from validator_ledger import practical_directed_history, practical_lst
    web, root = stake
    monkeypatch.setattr(practical_directed_history, "_read", lambda body: (200, reply))
    page = web.post("/stake?view=wallets", "p-lst-pool", {"pool": pool_address()}, expected=400).decode()
    assert f'id="error-pool" data-rejection>{html.escape(message)}</span>' in lst_panel(page)
    assert practical_lst.pools(root, vote_of(root)) == []


def selection(web, **extra):
    web.post("/stake", "p-provider-selection", dict(Native="yes", JPool="yes", direct="yes", pool_matching="yes",
                                                    sfdp="yes", **extra))


def test_marinade_matching_is_a_choice_that_survives_saving_and_shows_a_card(stake):
    from validator_ledger.dashboard_profile import read_profile
    web, root = stake
    assert "Your Marinade matching" not in web.get("/stake").decode()
    selection(web, marinade="yes")
    assert read_profile(root)["stake_selection"]["marinade"] is True
    page = web.get("/stake").decode()
    assert '<input type="checkbox" name="marinade" value="yes" checked>Marinade matching</label>' in page
    # No auction was ever fetched, so the card shows no figure and says why.
    assert cards(page)["Your Marinade matching"] == '<span class="muted">Not checked</span>'
    assert "0.00 SOL" not in cards(page)["Your Marinade matching"]
    assert "Marinade matching not checked yet: fetch historical data to check it." in page
    assert "Marinade matching" in page.split('class="report-meta">')[2].split("</p>")[0]
    # Saving the form again keeps the choice; leaving the box empty turns it off.
    selection(web, marinade="yes")
    assert read_profile(root)["stake_selection"]["marinade"] is True
    assert "Your Marinade matching" in web.get("/stake?view=epochs").decode()
    selection(web)
    assert read_profile(root)["stake_selection"]["marinade"] is False
    assert "Your Marinade matching" not in web.get("/stake").decode()


def auctions(root, **validator):
    """Synthetic auction results for the workspace's epochs 800 and 801, with the validator listed."""
    from tests.test_marinade import entry, publish, results
    from validator_ledger import practical_marinade
    vote = vote_of(root)
    files = {f"{e}.10": results(e, entry(vote, **validator)) for e in (799, 800, 801)}
    practical_marinade.capture_auctions(root, vote, [800, 801], read=publish(files))


def test_the_summary_notes_auction_stake_that_is_not_removed(stake):
    web, root = stake
    auctions(root, sam_target="2000")
    assert ("Marinade auction stake you won by bidding is not removed: up to 2,000.00 SOL in epochs 800 to 801."
            in plain(web.get("/stake").decode()))


def provider_row(page, name):
    table = page.split('id="provider-coverage"')[1]
    return next(row for row in table.split("<tr>") if row.startswith(f"<td>{name}</td>"))


def test_by_epoch_lists_the_bond_and_lst_rows(stake):
    web, root = stake
    selection(web, **{BOND: "yes", LST: "yes"})
    page = web.get("/stake?view=epochs").decode()
    # Before any auction was fetched, the bond is not checked and says so where provider notes show.
    note = "Marinade bond not checked yet: fetch historical data to check it."
    row = provider_row(page, BOND)
    assert '<span class="status status-uncounted">Not counted</span> not checked' in row and note in row
    # No amount was read, so the stake cell shows none rather than a zero beside "Not counted".
    assert row.split("</td>")[1] == "<td>—", row
    assert "Marinade auction results" not in row       # nothing came from Marinade yet
    assert note in plain(web.get("/stake").decode())
    # Without a saved pool the LST row says so, not that wallets are missing.
    assert "No pool added" in provider_row(page, LST)
    auctions(root, bond="408.545")
    row = provider_row(web.get("/stake?view=epochs").decode(), BOND)
    assert 'title="408.545"' in row and "Historical record" in row and "Marinade auction results" in row
    assert note not in row and note not in web.get("/stake").decode()


def test_a_failed_auction_read_names_the_bond_for_the_partial_month(stake):
    from tests.test_marinade import INDEX, Reader, index
    from validator_ledger import practical_marinade
    web, root = stake
    selection(web, **{BOND: "yes"})
    # The index lists the auctions, but their results can't be read.
    listed = Reader({INDEX: (200, index("799.10", "800.10", "801.10"))})
    practical_marinade.capture_auctions(root, vote_of(root), [800, 801], read=listed)
    summary = plain(web.get("/stake").decode())
    # The existing missing-source wording already names the bond (SFDP follows from the lagged epoch).
    assert "Missing historical stake or matching evidence for Marinade bond, SFDP matching." in summary
    row = provider_row(web.get("/stake?view=epochs").decode(), BOND)
    assert "Fetch failed" in row and "The bond comes from Marinade’s published auction results" in row


def test_lst_estimates_name_how_the_token_rate_was_found(stake, monkeypatch):
    from validator_ledger import practical_lst
    web, root = stake
    monkeypatch.setattr(practical_lst, "pools", lambda r, v: [dict(pool=pool_address(), name="Synthetic Staked SOL")])
    from tests.public_accounts import OLD_WALLET
    estimate = dict(pool_total=20_000 * SOL, pool_coverage="historical record", wallets={WALLET: 1_000 * SOL, OLD_WALLET: 0},
                    rate_basis="extended from the nearest point")
    monkeypatch.setattr(practical_lst, "lst_estimates", lambda r, profile, history: {800: estimate, 801: estimate})
    selection(web, **{LST: "yes", "estimate_stake_gaps": "yes"})
    row = provider_row(web.get("/stake?view=epochs").decode(), LST)
    assert "Estimated" in row and "from your wallet history · rate: extended from the nearest point" in row
    assert "1,000.00" in row


def test_the_marinade_card_says_its_rules_differ_from_the_documentation_whenever_it_shows_a_figure(stake, monkeypatch):
    from validator_ledger import practical_marinade
    web, root = stake
    note = html.escape(practical_marinade.MATCHING_NOTE)
    selection(web, marinade="yes", estimate_stake_gaps="yes")
    card = web.get("/stake").decode().split("Your Marinade matching")[1].split("</strong>")[0]
    assert "Marinade matching not checked yet" in card and note not in card      # not checked: no figure yet
    monkeypatch.setattr(practical_marinade, "FIRST_MATCHING_AUCTION", 700)
    auctions(root, allocation="2000", active="1500")
    card = web.get("/stake").decode().split("Your Marinade matching")[1].split("</strong>")[0]
    assert "status-estimated" in card and note in card                           # an estimated figure
    selection(web, marinade="yes")
    card = web.get("/stake").decode().split("Your Marinade matching")[1].split("</strong>")[0]
    assert "status-estimated" in card and note in card                           # the same without gap estimates


def test_without_gap_estimates_the_marinade_card_still_shows_its_estimate(stake, monkeypatch):
    from validator_ledger import practical_marinade
    web, root = stake
    # The synthetic epochs 800 and 801 predate Marinade Stake Matching; move its start so they count.
    monkeypatch.setattr(practical_marinade, "FIRST_MATCHING_AUCTION", 700)
    # Marinade allocated 2,000 SOL and 1,500 SOL is active in each epoch.
    auctions(root, allocation="2000", active="1500")
    selection(web, marinade="yes")
    page = web.get("/stake").decode()
    card = page.split("Your Marinade matching")[1].split("</strong>")[0]
    assert "status-estimated" in card and "turn on Estimate historical stake gaps" not in card
    missing = plain(page).split("Missing historical stake or matching evidence for")
    assert len(missing) == 1 or "Marinade matching" not in missing[1].split(".")[0]


def test_the_vault_target_switch_shows_only_where_it_applies(stake):
    from validator_ledger.practical_dashboard import VAULT_SWITCH_HINT
    web, _ = stake
    page = web.get("/stake").decode()                       # the example selects Native and JPool only
    assert '"p-vault-estimate"' not in page and VAULT_SWITCH_HINT not in page
    selection(web, Vault="yes")
    page = web.get("/stake").decode()
    assert '"p-vault-estimate"' in page and VAULT_SWITCH_HINT in page
    # Turned on while Vault was selected, it stays visible so it can be turned off.
    selection(web, Vault="yes")
    web.post("/stake", "p-vault-estimate", {"enabled": "yes"})
    selection(web)
    assert '"p-vault-estimate"' in web.get("/stake").decode()
