"""Months and tabs open in place: the pages carry swap targets, the pinned script and a policy that lets it work."""
import re
from pathlib import Path

import pytest

from tests.server import local_server
from tests.test_monthly_ledger import build
from tests.test_visual_system import fetch
from validator_ledger.dashboard_html import DASHBOARD_SCRIPTS


@pytest.fixture
def web(tmp_path):
    # Function scope on purpose: the suite's offline guards are function-scoped.
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        yield web


def page(web, path):
    status, headers, body = fetch(web, path)
    assert status == 200, path
    return headers["Content-Security-Policy"], body.decode()


def test_the_swap_script_is_pinned_and_served(web):
    source, integrity, markup = DASHBOARD_SCRIPTS["/page-swap.js"]
    status, headers, body = fetch(web, "/page-swap.js")
    assert status == 200 and body == source and headers["Content-Type"].startswith("text/javascript")


def test_months_open_and_close_in_place(web):
    policy, html = page(web, "/monthly")
    links = re.findall(r'<a href="/monthly\?month=[^"]+"[^>]*>', html)
    assert links and all('data-swap="#months,#monthly-options"' in link for link in links)
    assert '<section class="panel" id="months">' in html and DASHBOARD_SCRIPTS["/page-swap.js"][2] in html
    # Swapped content may bring any pinned script, and the script fetches pages from this server.
    assert "connect-src 'self'" in policy
    assert all(f"'{pin}'" in policy for _, pin, _ in DASHBOARD_SCRIPTS.values())
    month = re.search(r'href="/monthly\?month=([\d-]+)', html).group(1)
    _, opened = page(web, f"/monthly?month={month}")
    assert re.search(rf'<a class="secondary-action" href="/monthly#month-{month}" data-swap="#months,#monthly-options">Close</a>', opened)


@pytest.mark.parametrize("path", ["/stake", "/reports"])
def test_tabs_switch_in_place(web, path):
    policy, html = page(web, path)
    nav = re.search(r'<nav class="view-nav"[^>]*>(.*?)</nav>', html, re.S).group(1)
    tabs = re.findall(r"<a [^>]*>", nav)
    assert len(tabs) > 1 and all('data-swap=".page"' in tab for tab in tabs)
    assert DASHBOARD_SCRIPTS["/page-swap.js"][2] in html and "connect-src 'self'" in policy


def test_other_pages_load_normally(web):
    policy, html = page(web, "/overview")
    assert "page-swap.js" not in html and "data-swap" not in html and "connect-src" not in policy


def test_only_success_notices_become_toasts(web):
    assert '<div class="toast" role="status">Changes saved.</div>' in page(web, "/monthly?done=saved")[1]
    # A failure or an instruction to act on stays on the page.
    for key in ("unusable",):
        html = page(web, f"/monthly?done={key}")[1]
        assert '<div class="retrieval-result" role="status">' in html and 'class="toast"' not in html, key


def test_opening_a_month_leaves_everything_above_the_table_unchanged(web):
    # Nothing above the Months table may change height when a month opens, or the table jumps while it slides.
    closed, opened = page(web, "/monthly")[1], page(web, "/monthly?month=2025-02")[1]
    above = lambda html: re.search(r'<section class="panel" id="recurring">.*?</section>', html, re.S).group(0)
    assert above(opened) == above(closed) and '"p-recurring"' in above(opened)


def test_month_and_recurring_saves_happen_in_place(web):
    _, html = page(web, "/monthly?month=2025-02")
    tags = {action: tag for tag, action in re.findall(r'(<form [^>]*>)\s*<input type="hidden" name="action" value="(p-[\w-]+)"', html)}
    for action in ("p-month", "p-fx", "p-recurring"):
        assert 'data-swap=".page"' in tags[action], action


def test_recurring_edit_and_cancel_swap_in_place(tmp_path):
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        web.post("/monthly", "p-recurring", dict(mainnet_usd="10"))
        html = page(web, "/monthly")[1]
        assert '<a class="secondary-action" href="/monthly?edit=recurring#recurring" data-swap="#recurring">Edit</a>' in html
        editing = page(web, "/monthly?edit=recurring")[1]
        assert '<a class="secondary-action" href="/monthly#recurring" data-swap="#recurring">Cancel</a>' in editing


def test_a_page_load_never_scrolls_smoothly():
    css = (Path(__file__).parents[1] / "validator_ledger" / "dashboard.css").read_text()
    assert not re.search(r"(^|[\s}])html\s*\{[^}]*scroll-behavior", css)
    assert re.search(r"html:focus-within\s*\{\s*scroll-behavior:\s*smooth", css)


SCRIPTS = Path(__file__).parents[1] / "validator_ledger"


def test_a_save_in_place_never_loses_typed_or_refused_values():
    swap = (SCRIPTS / "page-swap.js").read_text()
    picker = (SCRIPTS / "month-picker.js").read_text()
    progress = (SCRIPTS / "retrieval-progress.js").read_text()
    # A second press while a save runs is ignored, not sent as an ordinary post.
    assert re.search(r"if \(busy\) \{\s*event\.preventDefault\(\);\s*window\.ledgerNotSending\?\.\(\);\s*return;\s*\}", swap)
    # Only an answer holding the submitted form replaces it, and only a save that stayed on this page lands here.
    assert 'input[name=action][value="${action}"]' in swap and "pathname === location.pathname" in swap
    # Values the server refused are unsaved until saved again.
    assert 'refused(form) ? "" : values(form)' in picker
    # A fetch that ends after an in-place save asks the live forms, and finds its panel again, before reloading.
    assert "window.ledgerUnsaved?.()" in progress and 'document.querySelector("[data-retrieval]")' in progress.split("async function poll")[1]


def test_saves_in_place_are_announced_and_failures_stay_on_the_page(tmp_path):
    swap = (SCRIPTS / "page-swap.js").read_text()
    progress = (SCRIPTS / "retrieval-progress.js").read_text()
    with local_server(tmp_path / "home") as web:
        build(web, tmp_path / "ledger")
        html = page(web, "/monthly")[1]
    # One status region outside the swapped page carries the confirmation, so screen readers hear it.
    assert '<div id="ledger-announce" class="sr-only" role="status" aria-live="polite"></div><aside>' in html
    assert 'document.getElementById("ledger-announce")' in swap and 'there.querySelector(".toast")' in swap
    # A server failure keeps the page and says so beside the form, instead of replacing the whole document.
    assert "document.write" not in swap and "could not finish this save" in swap
    # Buttons outside a waiting form are enabled again with it when the fetch ends.
    assert 'document.querySelectorAll("fieldset.waiting, button.waiting")' in progress


def test_a_post_answer_never_becomes_an_address_to_return_to():
    swap = (SCRIPTS / "page-swap.js").read_text()
    # A refused ordinary post is shown at /action, which only answers a post: Back to it must not ask the server
    # for /action. That page keeps its own history entry, and its links load the ordinary way.
    assert 'const answer = () => location.pathname === "/action";' in swap
    assert re.search(r'if \(!answer\(\)\) history\.replaceState\(', swap)
    click = swap.split('document.addEventListener("click"')[1].split("});")[0]
    assert "answer()" in click
    assert "pushState" not in swap.split("async function save")[1].split("\n  }\n")[0]


def test_a_chosen_file_counts_as_an_edit_and_the_reload_keeps_the_section():
    progress = (SCRIPTS / "retrieval-progress.js").read_text()
    # FormData turns every file into "[object File]", so the file's name is compared instead.
    assert "new URLSearchParams(new FormData(form))" not in progress
    assert re.search(r"typeof value === \"string\" \? value : value\.name", progress)
    # The reload at the end of a fetch returns to the section the operator was reading.
    assert "url.hash = location.hash;" in progress.split("async function poll")[1].split("location.reload()")[0]


def test_leaving_a_page_with_unsaved_edits_asks_first():
    picker = (SCRIPTS / "month-picker.js").read_text()
    swap = (SCRIPTS / "page-swap.js").read_text()
    # Every post form is watched, files by name and fields that wait during a fetch too.
    assert 'const selector = "form[method=post]";' in picker and "[...form.elements]" in picker
    assert "file.name" in picker
    # Only a placed rejection starts a form out changed; other notices inside a form do not.
    assert "form.querySelector(\"[data-rejection]\")" in picker
    # The browser's own prompt, except for the form being sent, or after the operator already agreed to discard.
    unload = picker.split('window.addEventListener("beforeunload"')[1].split("});")[0]
    assert "discarded" in unload and "changed(sending)" in unload and "event.preventDefault()" in unload
    assert re.search(r'document\.addEventListener\("submit", event => \{\s*sending = event\.target;\s*\}, true\)', picker)
    # In-place swaps ask through the same tracking, so an agreed discard is not asked about twice.
    assert "window.ledgerDiscard = " in picker and "window.ledgerUnsaved = changed" in picker
    assert "window.confirm" not in swap and swap.count("discard(") >= 2


def test_every_page_with_a_post_form_loads_the_unsaved_edits_script(web):
    script = DASHBOARD_SCRIPTS["/month-picker.js"][2]
    pages = ("/settings", "/stake?view=wallets", "/validators", "/monthly", "/overview", "/reports", "/stake")
    with_forms = 0
    for path in pages:
        policy, html = page(web, path)
        if '<form method="post"' in html:
            with_forms += 1
            assert html.count(script) == 1, path
            assert f"'{DASHBOARD_SCRIPTS['/month-picker.js'][1]}'" in policy, path
        else:
            assert script not in html, path
    assert with_forms >= 4
    _, setup = page(web, "/setup")
    assert '<form method="post"' in setup and setup.count(script) == 1


def test_a_tab_switch_asks_before_it_starts_and_a_refused_save_is_not_left_marked_as_sent():
    picker = (SCRIPTS / "month-picker.js").read_text()
    swap = (SCRIPTS / "page-swap.js").read_text()
    # The in-place link handler asks first, so Cancel keeps the page and its edits: nothing is fetched or swapped.
    click = swap.split('document.addEventListener("click"')[1].split("});")[0]
    assert click.index("discard(") < click.index("event.preventDefault();\n    go(")
    # With page-swap loaded it alone asks about in-place links, so the question is never asked twice or too late.
    assert "window.ledgerSwaps = true" in swap
    assert "window.ledgerSwaps" in picker.split('document.addEventListener("click"')[1]
    # A save page-swap refuses to send (another form's edits kept, or one already under way) no longer counts as sent.
    submit = swap.split('document.addEventListener("submit"')[1].split("\n  });")[0]
    assert submit.count("window.ledgerNotSending?.()") == 2
    assert "window.ledgerNotSending = () => { sending = null; };" in picker


def test_a_slow_post_says_what_it_is_doing_until_the_next_page_arrives():
    forms = (SCRIPTS / "month-picker.js").read_text()
    # A button with data-busy shows those words and is marked busy; a second press is held back.
    assert "event.submitter" in forms and "dataset.busy" in forms and 'setAttribute("aria-disabled", "true")' in forms
    assert re.search(r'getAttribute\("aria-disabled"\) === "true"\) \{\s*event\.preventDefault\(\)', forms)
    # Coming back to the page from the browser's memory shows the button as it was.
    assert 'removeAttribute("aria-disabled")' in forms.split('addEventListener("pageshow"')[1]
