import re
from threading import Event

import pytest

from tests.public_accounts import WALLET
from tests.server import Forms, local_server
from tests.test_dashboard import HISTORICAL_REVIEW, post_and_finish
from tests.test_monthly_ledger import build, cells, filled, sources
from validator_ledger.dashboard_profile import VOTES
from urllib.parse import urlencode

from validator_ledger import dashboard_html as html, practical_finance as finance, practical_revenue
from validator_ledger.dashboard_profile import InputError, read_profile

FORM = ('<label>Name<input name="label" type="text" value="old"></label>'
        '<label>Kind<select name="kind"><option value="a" selected>A</option><option value="b">B</option></select></label>'
        '<label><input type="checkbox" name="keep" value="yes" checked> Keep</label>'
        '<textarea name="notes">before</textarea><input type="hidden" name="month" value="2025-02">'
        '<input type="file" name="csv">')


def test_input_error_carries_an_optional_field():
    assert InputError("Bad").field == "" and InputError("Bad", field="label").field == "label"
    assert str(InputError("Bad", field="label")) == "Bad"


def test_refill_restores_typed_values_and_nothing_else():
    out = html.refill(FORM, {"label": '"><script>x</script>', "kind": "b", "notes": "a <b> c", "month": "1999-01",
                             "csv": "x", "other": "leak"})
    assert 'value="&quot;&gt;&lt;script&gt;x&lt;/script&gt;"' in out and "<script>" not in out
    assert '<option value="b" selected>' in out and '<option value="a">' in out
    assert 'name="keep" value="yes">' in out            # absent from the submission: unchecked
    assert ">a &lt;b&gt; c</textarea>" in out
    assert 'name="month" value="2025-02"' in out and "leak" not in out and "1999-01" not in out


def test_refill_leaves_untouched_markup_byte_for_byte():
    assert html.refill(FORM, {}) == FORM.replace(' value="yes" checked>', ' value="yes">')
    plain = '<p class="a">x &amp; y</p><input name="q" type="number" value="1" step="any"><br>'
    assert html.refill(plain, {"z": "1"}) == plain


def test_message_sits_beside_its_field_or_at_the_top():
    beside = html.place_message(FORM, "Use a date.", "label")
    assert beside.index('name="label"') < beside.index('id="error-label"') < beside.index("Kind")
    assert 'aria-invalid="true"' in beside and 'aria-describedby="error-label"' in beside
    assert beside.count("autofocus") == 1 and beside.count('role="alert"') == 1
    top = html.place_message(FORM, "Check the <values>.", "missing")
    assert top.startswith('<p class="notice" role="alert" data-rejection>Check the &lt;values&gt;.</p>')
    assert top.count("autofocus") == 1
    assert html.place_message(FORM, "", "label") == FORM


def test_reveal_opens_only_the_section_that_holds_the_placed_rejection():
    placed = html.place_message(FORM, "Use a date.", "label")
    other = '<p class="notice" role="alert">A fetch stopped.</p>'
    body = (f'<details><summary>A</summary>{placed}</details><details><summary>B</summary>{other}</details>'
            '<details><summary>C</summary></details>')
    # Another alert on the page (a stopped fetch, a period notice) leaves its section folded.
    assert html.reveal(body) == body.replace("<details><summary>A", "<details open><summary>A", 1)
    top = html.place_message(FORM, "Check the values.", "missing")
    assert html.reveal(f"<details>{top}</details>") == f"<details open>{top}</details>"
    assert html.reveal(f"<details open>{placed}</details>") == f"<details open>{placed}</details>"


def test_a_field_message_is_read_once_and_stays_tied_to_its_field():
    for inner in (FORM, html.input_field("Fee", "label", "1", "decimal", unit="%")):
        beside = html.place_message(inner, "Use a date.", "label")
        label = re.search(r"<label>.*?</label>", beside[beside.index("<label"):], re.S).group(0)
        # The label names the field only; the message follows it and is announced as its description.
        assert 'name="label"' in label and "Use a date." not in label
        control = re.search(r'<input[^>]* name="label"[^>]*>', beside).group(0)
        assert 'aria-describedby="error-label"' in control
        assert beside.index(label) + len(label) <= beside.index('id="error-label"')
        # Field and message stay together in one place of the layout.
        assert re.search(r'<div class="field-rejected"><label>.*?</label><span class="field-error"[^>]*>Use a date\.</span></div>',
                         beside, re.S)


def rejected_form(action, inner, **options):
    token = html.form_rejected.set(dict(action="p-x", fields={"label": "typed", "month": "2025-02"}, message="No.",
                                        field="label"))
    try:
        return html.form(action, inner, **options), html.form(action, inner, **options)
    finally:
        html.form_rejected.reset(token)


def test_form_refills_only_the_rejected_action_once():
    first, second = rejected_form("p-x", FORM)
    assert 'value="typed"' in first and 'id="error-label"' in first
    assert 'value="old"' in second and "alert" not in second        # one message per page
    other, _ = rejected_form("p-y", FORM)
    assert 'value="old"' in other and "alert" not in other
    kept, _ = rejected_form("p-x", FORM, refill_values=False)
    assert 'value="old"' in kept and 'id="error-label"' in kept


def test_form_skips_another_instance_of_the_same_action():
    march = FORM.replace('value="2025-02"', 'value="2025-03"')
    first, _ = rejected_form("p-x", march)
    assert 'value="old"' in first and "alert" not in first


GENERIC = "The engine could not verify these inputs."
# page, rejected changes, text that must be back inside the form, message, the field the message names
REJECTED = {
    "p-period": ("/settings", dict(name="Kept name", start_month="2025-04", end_month="2025-02"),
                 ('value="Kept name"', 'value="2025-04"'), "Select valid calendar months", "end_month"),
    "p-thresholds": (HISTORICAL_REVIEW, dict(threshold_pct="-1", threshold_usd="321"),
                     ('value="321"', 'value="-1"'), "Enter a nonnegative review threshold.", "threshold_pct"),
    "p-payer": (HISTORICAL_REVIEW, dict(epoch="801", stream="vat", payer="operator", evidence=""),
                ('<option value="801" selected>', '<option value="vat" selected>', '<option value="operator" selected>'),
                "Supply the required text fields", "evidence"),
    "p-wallet": ("/stake?view=wallets", dict(address="not-a-wallet", label="Kept label", ownership_declaration="Mine"),
                 ('value="Kept label"', 'value="not-a-wallet"'), GENERIC, ""),
    "p-pools": ("/stake?view=scenarios", dict(pools="JPool, JPool"), ('value="JPool, JPool"',), "Choose each pool once.", "pools"),
    "p-provider-observation": ("/stake?view=epochs", dict(epoch="801", provider="JPool", wallet=WALLET, coverage="historical record",
                                              direct_active="-5", evidence="Kept evidence"),
                               ('value="Kept evidence"', '<option value="801" selected>', '<option value="JPool" selected>'),
                               "Use nonnegative SOL amounts", "direct_active"),
    "p-sfdp": ("/stake?epoch=801", dict(eligibility="eligible", foundation_active_lamports="x", evidence="Kept basis"),
               ('value="Kept basis"', '<option value="eligible" selected>', 'name="epoch" value="801"'), "Use nonnegative SOL amounts",
               "foundation_active_lamports"),
    "p-stake": (HISTORICAL_REVIEW, dict(period="2025-02", validator_active="-1", notes="Kept note"),
                ('value="Kept note"', 'value="2025-02"'), "Use nonnegative SOL amounts", "validator_active"),
    "p-capital-settings": ("/stake?view=capital", dict(valuation="neither"), (), "Choose a Kamino valuation", "valuation"),
    "p-map": (HISTORICAL_REVIEW, dict(role="Reward recipient", account=WALLET, start_date="2025-03-01", end_date="2025-02-01",
                                      source="Kept mapping evidence"),
              ('value="Kept mapping evidence"', '<option value="Reward recipient" selected>', 'value="2025-03-01"'),
              "Enter an effective end date after the start.", ""),
}


def form_markup(page, action):
    """The one form on the page that posts this action."""
    found = [f for f in re.findall(r"<form .*?</form>", page, re.S) if f'name="action" value="{action}"' in f]
    assert found, action
    return found[0]


def stored(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.fixture
def ledger(tmp_path):
    # Function scope on purpose: the suite's offline guards are function-scoped, and a wider fixture would run before them.
    root = tmp_path / "ledger"
    with local_server(tmp_path / "home") as web:
        build(web, root)
        post_and_finish(web, "/stake?view=wallets", "p-wallet", dict(address=WALLET, label="Synthetic wallet",
                        start_date="2025-01-01", ownership_declaration="Synthetic inclusion for arithmetic only"))
        yield web, root


@pytest.mark.parametrize("action", sorted(REJECTED))
def test_a_rejected_save_returns_to_its_form(ledger, action):
    web, root = ledger
    page, changes, back, message, field = REJECTED[action]
    web.get(page)
    before = stored(root)
    body = web.post(page, action, changes, expected=400).decode()
    assert "Back button" not in body
    again = form_markup(body, action)
    assert again.count('role="alert"') == 1 and message in again, again
    for text in back:
        assert text in again, (text, again)
    if field:       # the message sits beside the field it names
        control = re.search(r'<(?:input|select|textarea)[^>]* name="%s"[^>]*>' % field, again).group(0)
        assert 'aria-invalid="true"' in control and f'aria-describedby="' in control and "autofocus" in control
        assert f'class="field-error" role="alert" id="error-{field}"' in again
        assert again.index(control) < again.index(f'id="error-{field}"')
    else:
        assert again.index('role="alert"') < again.index("<label")
    assert stored(root) == before
    web.get(page)           # the page still opens, and a correct save still goes through
    assert "p-month" in Forms(web.get("/monthly?month=2025-02")).actions


@pytest.mark.parametrize("page, action, changes, field", [
    ("/settings", "p-period", dict(name="Kept", start_month="2025-13", end_month="2025-04"), "start_month"),
    ("/settings", "p-period", dict(name="Kept", start_month="2025-04", end_month="2025-02"), "end_month"),
    (HISTORICAL_REVIEW, "p-payer", dict(epoch="801", stream="vat", payer="nobody", evidence="Kept"), "payer"),
    (HISTORICAL_REVIEW, "p-payer", dict(epoch="801", stream="other", payer="operator", evidence="Kept"), "stream"),
])
def test_a_rejection_names_the_field_that_is_wrong(ledger, page, action, changes, field):
    web, _ = ledger
    body = web.post(page, action, changes, expected=400).decode()
    again = form_markup(body, action)
    control = re.search(r'<(?:input|select)[^>]* name="%s"[^>]*>' % field, again).group(0)
    assert 'aria-invalid="true"' in control and f'id="error-{field}"' in again


@pytest.mark.parametrize("action, changes", [("p-provider-selection", {"Vault": "yes", "direct": "yes"}),
                                             ("p-vault-estimate", {"enabled": "yes"})])
def test_stake_summary_saves_land_at_their_form(ledger, action, changes):
    web, _ = ledger
    fields = dict(Forms(web.get("/stake")).actions[action], **changes)
    assert web.server.app.apply(fields, {}) == "/stake?done=saved#providers"
    assert 'id="providers"' in web.get("/stake?done=saved").decode()


def test_a_generic_rejection_returns_to_the_form_without_echoing_input(ledger):
    web, _ = ledger
    page, changes = REJECTED["p-wallet"][:2]
    body = web.post(page, "p-wallet", changes, expected=400).decode()
    assert body.count("not-a-wallet") == 1 and 'value="not-a-wallet"' in body


def test_actions_without_a_form_keep_the_problem_page(ledger):
    web, _ = ledger
    # Commission checks have no form page to return to, so a refusal keeps the problem page.
    body = web.post(HISTORICAL_REVIEW, "p-verify", dict(epoch="not-an-epoch"), expected=400).decode()
    assert "Back button" in body and "Choose an epoch in the current statement." in body


def test_a_stale_mapping_removal_returns_to_the_historical_review(ledger):
    web, root = ledger
    mapping = dict(role="Reward recipient", account=WALLET, start_date="2025-02-01", end_date="2025-03-01",
                   source="Synthetic mapping evidence")
    web.post(HISTORICAL_REVIEW, "p-map", mapping)
    remove = Forms(web.get(HISTORICAL_REVIEW)).actions["p-unmap"]
    web.post(HISTORICAL_REVIEW, "p-map", dict(mapping, start_date="2025-03-01", end_date=""))     # the mappings change elsewhere
    before = stored(root)
    body = send(web, remove, 400)
    assert "Back button" not in body and "changed elsewhere" in body
    assert 'name="action" value="p-map"' in body           # the historical review, where the mappings are listed
    assert stored(root) == before


def test_a_rejected_form_escapes_what_was_typed_and_drops_foreign_fields(ledger):
    web, _ = ledger
    body = web.post(HISTORICAL_REVIEW, "p-thresholds", dict(threshold_pct='"><script>x</script>', evil="<i>leak</i>"),
                    expected=400).decode()
    assert 'value="&quot;&gt;&lt;script&gt;x&lt;/script&gt;"' in form_markup(body, "p-thresholds")
    assert "<script>x" not in body and "leak" not in body


def test_a_rejected_form_inside_a_collapsed_section_is_shown_open(ledger):
    web, _ = ledger
    page, changes = REJECTED["p-stake"][:2]
    body = web.post(page, "p-stake", changes, expected=400).decode()
    opened = [m.end() for m in re.finditer(r"<details[^>]*\bopen\b[^>]*>", body)]
    at = body.index('name="action" value="p-stake"')
    assert any(start < at for start in opened) and '<details open class="input-disclosure">' in body or "<details open" in body


def send(web, fields, expected):
    """Post a form exactly as it was read earlier, however stale."""
    status, body = web.request("POST", "/action", urlencode(fields), {
        "Content-Type": "application/x-www-form-urlencoded", "Origin": "http://127.0.0.1:" + str(web.server.server_port)})
    assert status == expected, body.decode()
    return body.decode()


def test_saving_one_record_leaves_another_form_usable(ledger):
    web, root = ledger
    february = Forms(web.get("/monthly?month=2025-02")).actions["p-month"]
    wallet = Forms(web.get("/stake?view=wallets")).actions["p-wallet"]
    pools = Forms(web.get("/stake?view=scenarios")).actions["p-pools"]
    web.post("/monthly?month=2025-03", "p-month", dict(mainnet_usd="300"))
    web.post("/monthly?edit=recurring", "p-recurring", dict(testnet_usd="20"))
    send(web, dict(february, mainnet_usd="200"), 303)
    send(web, dict(pools, pools="JPool"), 303)
    send(web, dict(wallet, address=WALLET, label="Renamed elsewhere", ownership_declaration="Synthetic"), 303)
    months = finance.read_months(root)
    assert (months["2025-02"]["mainnet_usd"], months["2025-03"]["mainnet_usd"]) == ("200", "300")
    assert read_profile(root)["selected_pools"] == ["JPool"]


def test_the_same_record_changed_elsewhere_is_refused_once(ledger):
    web, root = ledger
    first = Forms(web.get("/monthly?month=2025-02")).actions["p-month"]
    second = dict(first)
    send(web, dict(first, mainnet_usd="5"), 303)
    body = send(web, dict(second, mainnet_usd="7"), 400)
    again = form_markup(body, "p-month")
    assert "changed elsewhere since the page was opened" in again and 'name="mainnet_usd" type="text" value="7"' in again
    assert "Back button" not in body and finance.read_months(root)["2025-02"]["mainnet_usd"] == "5"
    send(web, filled(body.encode(), "p-month"), 303)      # the returned form saves as shown
    assert finance.read_months(root)["2025-02"]["mainnet_usd"] == "7"

    pools = Forms(web.get("/stake?view=scenarios")).actions["p-pools"]
    send(web, dict(pools, pools="JPool"), 303)
    body = send(web, dict(pools, pools="Vault"), 400)
    assert "changed elsewhere" in form_markup(body, "p-pools") and read_profile(root)["selected_pools"] == ["JPool"]


def test_a_form_from_another_validator_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(practical_revenue, "capture_history", lambda *a, **k: [])
    monkeypatch.setattr(practical_revenue, "source_data", sources)
    with local_server(tmp_path / "home") as web:
        north, harbor = tmp_path / "north", tmp_path / "harbor"
        build(web, north)
        month = Forms(web.get("/monthly?month=2025-02")).actions["p-month"]
        fetch = Forms(web.get("/settings")).actions["p-retrieve"]
        post_and_finish(web, "/setup", "practical-create", dict(name="Harbor", vote=VOTES["public-chorus"],
                        directory=str(harbor), start_month="2025-02", end_month="2025-04"))
        app = web.server.app
        assert app.root == harbor
        before, worker = stored(harbor), app.worker
        for stale in (dict(month, mainnet_usd="999"), fetch):
            body = send(web, stale, 400)
            assert "belongs to another validator" in body and "Back button" in body and "999" not in body
        assert stored(harbor) == before and app.worker is worker
        assert finance.read_months(north) == {} and finance.read_months(harbor) == {}


def test_every_practical_form_carries_its_validator_and_record(ledger):
    web, _ = ledger
    seen = {}
    for page in ("/monthly?month=2025-02", "/settings", "/stake", "/stake?view=scenarios", HISTORICAL_REVIEW,
                 "/stake?view=epochs&epoch=801", "/stake?view=wallets", "/stake?view=capital"):
        for action, fields in Forms(web.get(page)).actions.items():
            if action.startswith("p-"):
                assert len(fields["workspace"]) == 64 and "stamp" in fields, (page, action)
                seen.setdefault(page, set()).add(action)
    # By epoch, Wallets and Kamino each hold forms of their own, so the check reaches them.
    assert {"p-provider-observation", "p-sfdp"} <= seen["/stake?view=epochs&epoch=801"]
    assert "p-wallet" in seen["/stake?view=wallets"]
    assert "p-capital-settings" in seen["/stake?view=capital"]


def test_a_rejected_vault_estimate_returns_to_the_stake_summary(ledger):
    web, root = ledger
    switch = Forms(web.get("/stake")).actions["p-vault-estimate"]
    assert switch["enabled"] == "yes"
    send(web, dict(switch), 303)            # turned on in another tab
    before = stored(root)
    # The switch now offers the other value, so the refusal sits at the top of the page above the switch as it is now.
    for stale in (switch, dict(Forms(web.get("/stake")).actions["p-vault-estimate"], enabled="maybe")):
        body = send(web, stale, 400)
        assert "Back button" not in body and body.count('<div class="notice" role="alert">') == 1
        assert ("changed elsewhere" if stale is switch else "Choose whether to use the Vault target estimate.") in body
        assert 'role="alert"' not in form_markup(body, "p-vault-estimate")
        assert body.index('role="alert"') < body.index('role="switch" aria-checked="true"')
        assert stored(root) == before
    send(web, Forms(body.encode()).actions["p-vault-estimate"], 303)       # the switch on the returned page still works
    assert "vault_estimate_period" not in read_profile(root)


def blocked_job(web, monkeypatch, fail=False, start=None):
    """Start a fetch that waits inside its first source until the test releases it."""
    started, release = Event(), Event()

    def capture(*args, **kwargs):
        started.set()
        assert release.wait(30)
        if fail:
            raise OSError("Synthetic source failure")
        return ["synthetic-pin"]

    fetch = Forms(web.get("/settings")).actions["p-retrieve"]
    monkeypatch.setattr(practical_revenue, "capture_history", capture)
    monkeypatch.setattr(practical_revenue, "source_data", sources)
    send(web, start or fetch, 303)
    assert started.wait(10)
    return release


def end_job(web, release):
    release.set()
    worker = web.server.app.worker
    worker.join(60)
    assert not worker.is_alive()


def test_inputs_saved_during_a_job_survive_it(ledger, monkeypatch):
    web, root = ledger
    month = filled(web.get("/monthly?month=2025-02"), "p-month")
    recurring = filled(web.get("/monthly?edit=recurring"), "p-recurring")
    selection = Forms(web.get("/stake")).actions["p-provider-selection"]
    pools = Forms(web.get("/stake?view=scenarios")).actions["p-pools"]
    before = read_profile(root)
    release = blocked_job(web, monkeypatch)
    send(web, dict(month, mainnet_usd="700"), 303)
    send(web, dict(recurring, testnet_usd="20"), 303)
    send(web, dict(selection, Native="yes", direct="yes"), 303)
    send(web, dict(pools, pools="JPool"), 303)
    assert read_profile(root)["job"]["state"] == "Running"
    end_job(web, release)
    after = read_profile(root)
    assert after["job"]["state"] == "Complete"
    assert after["captures"] == before.get("captures", []) + ["synthetic-pin"] and after["revenue_digest"]
    assert after["stake_selection"]["providers"] == ["Native"] and after["selected_pools"] == ["JPool"]
    assert finance.read_months(root)["2025-02"]["mainnet_usd"] == "700"
    assert finance.read_recurring(root)["testnet_usd"] == "20"
    # Net 9,000 less the Mainnet 700 entered for the month and the recurring Testnet 20.
    assert "8,280.00 USD" in " ".join(cells(web.get("/monthly").decode(), "2025-02"))


def test_a_failed_job_keeps_inputs_saved_during_it(ledger, monkeypatch):
    web, root = ledger
    month = filled(web.get("/monthly?month=2025-03"), "p-month")
    selection = Forms(web.get("/stake")).actions["p-provider-selection"]
    release = blocked_job(web, monkeypatch, fail=True)
    send(web, dict(month, mainnet_usd="650"), 303)
    send(web, dict(selection, JPool="yes", direct="yes"), 303)
    end_job(web, release)
    after = read_profile(root)
    assert after["job"]["state"] == "Failed" and after["stake_selection"]["providers"] == ["JPool"]
    assert finance.read_months(root)["2025-03"]["mainnet_usd"] == "650"


def test_waiting_actions_are_refused_during_a_job(ledger, monkeypatch):
    web, root = ledger
    waiting = {action: dict(filled(web.get(REJECTED[action][0]), action), **changes) for action, changes in {
        "p-period": dict(name="Renamed"), "p-wallet": dict(address=WALLET, label="Renamed", ownership_declaration="Mine"),
        "p-payer": dict(evidence="Synthetic payer"), "p-thresholds": dict(threshold_usd="99"),
        "p-capital-settings": dict(valuation="stake")}.items()}
    fetch = Forms(web.get("/settings")).actions["p-retrieve"]
    release = blocked_job(web, monkeypatch)
    worker, before = web.server.app.worker, stored(root)
    for action, fields in waiting.items():
        body = send(web, fields, 400)
        assert "A fetch is running. This can be saved when it finishes." in body, action
    assert "Back button" in send(web, fetch, 400)
    assert stored(root) == before and web.server.app.worker is worker
    end_job(web, release)
    assert read_profile(root)["job"]["state"] == "Complete" and read_profile(root)["name"] == "Synthetic ledger"


PAGES = ("/overview", "/monthly", "/stake?view=scenarios", "/reports", HISTORICAL_REVIEW, "/stake", "/stake?wallets=edit",
         "/stake?view=capital", "/settings")


def test_pages_render_during_a_job_once_a_statement_exists(ledger, monkeypatch):
    web, root = ledger
    period = filled(web.get("/settings"), "p-period")
    thresholds = filled(web.get(HISTORICAL_REVIEW), "p-thresholds")
    # Extending the period starts a fetch; the saved statement still ends in April.
    release = blocked_job(web, monkeypatch, start=dict(period, end_month="2025-05"))
    try:
        for path in PAGES:
            page = web.get(path).decode()
            assert "data-retrieval=" in page and "Your first statement will appear" not in page, path
        ledger_page = web.get("/monthly").decode()
        assert 'id="month-2025-05"' in ledger_page and 'id="month-2025-04"' in ledger_page
        assert "<fieldset disabled" not in form_markup(web.get("/monthly?month=2025-02").decode(), "p-month")
        assert "<fieldset disabled" not in form_markup(web.get("/stake").decode(), "p-provider-selection")
        settings = web.get("/settings").decode()
        waiting = form_markup(settings, "p-period")
        assert '<fieldset disabled class="waiting"' in waiting and "Available when the current fetch finishes." in waiting
        assert '<fieldset disabled class="waiting"' in form_markup(settings, "p-retrieve")
        # A waiting form that is submitted anyway returns to its own page with what was typed.
        body = send(web, dict(thresholds, threshold_usd="99"), 400)
        again = form_markup(body, "p-thresholds")
        assert "A fetch is running. This can be saved when it finishes." in again and 'value="99"' in again
        web.post("/monthly?month=2025-05", "p-month", dict(mainnet_usd="410"))
    finally:
        end_job(web, release)
    assert read_profile(root)["job"]["state"] == "Complete"
    assert finance.read_months(root)["2025-05"]["mainnet_usd"] == "410"
    assert "<fieldset disabled" not in web.get("/settings").decode()


def test_during_a_fetch_the_months_table_lists_the_new_period_in_order(ledger, monkeypatch):
    web, _ = ledger
    period = filled(web.get("/settings"), "p-period")
    # The saved statement covers February to April; the new period runs January to March.
    release = blocked_job(web, monkeypatch, start=dict(period, start_month="2025-01", end_month="2025-03"))
    try:
        page = web.get("/monthly").decode()
        assert re.findall(r'<tr[^>]* id="month-(\d{4}-\d{2})"', page) == ["2025-01", "2025-02", "2025-03"]
    finally:
        end_job(web, release)


def test_the_first_fetch_keeps_the_loading_screen(tmp_path, monkeypatch):
    started, release = Event(), Event()

    def capture(*args, **kwargs):
        started.set()
        assert release.wait(30)
        return []

    monkeypatch.setattr(practical_revenue, "capture_history", capture)
    monkeypatch.setattr(practical_revenue, "source_data", sources)
    with local_server(tmp_path / "home") as web:
        web.post("/setup", "practical-create", dict(name="First fetch", directory=str(tmp_path / "ledger"),
                 vote=VOTES["public-kurash"], start_month="2025-02", end_month="2025-04"))
        try:
            assert started.wait(10)
            page = web.get("/monthly").decode()
            assert "Your first statement will appear" in page and '"p-month"' not in page and '"p-recurring"' not in page
        finally:
            end_job(web, release)


def test_the_progress_script_does_not_reload_over_unsaved_edits(ledger):
    web, _ = ledger
    script = web.get("/retrieval-progress.js").decode()
    assert "Reload to see the results" in script and "FormData" in script and "fieldset.waiting" in script


def test_a_rejected_allocation_edit_keeps_its_values_and_stays_an_edit(ledger):
    web, root = ledger
    fields = dict(filled(web.get("/stake?view=capital"), "p-capital-position"), edit_start="2025-01-01",
                  market="not a market", obligation="not an obligation", evidence="Kept allocation note")
    before = stored(root)
    again = form_markup(send(web, fields, 400), "p-capital-position")
    assert 'value="Kept allocation note"' in again and 'value="not a market"' in again and 'role="alert"' in again
    assert 'name="edit_start" value="2025-01-01"' in again
    assert stored(root) == before


def test_a_monthly_import_and_finishing_setup_go_through_during_a_job(ledger, monkeypatch):
    from validator_ledger.dashboard_profile import write_profile
    web, root = ledger
    write_profile(root, dict(read_profile(root), setup_pending=True))
    upload = b"month,mainnet_usd\n2025-02,777\n"
    finish = Forms(web.get("/overview")).actions["p-setup-done"]     # a tab opened before the fetch
    release = blocked_job(web, monkeypatch)
    try:
        web.post("/monthly", "p-inputs", uploads=[("csv", "monthly.csv", upload)])
        send(web, finish, 303)
    except BaseException:
        release.set()
        raise
    # Both are saved while the fetch still runs, and the fetch's own save keeps them.
    assert read_profile(root)["job"]["state"] == "Running"
    assert finance.read_months(root)["2025-02"]["mainnet_usd"] == "777"
    assert "setup_pending" not in read_profile(root)
    end_job(web, release)
    after = read_profile(root)
    assert after["job"]["state"] == "Complete" and "setup_pending" not in after
    assert finance.read_months(root)["2025-02"]["mainnet_usd"] == "777"
