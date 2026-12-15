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
    # A file import still loads a page.
    assert 'data-swap' not in tags["p-inputs"]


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
    assert re.search(r"if \(busy\) \{\s*event\.preventDefault\(\);\s*return;\s*\}", swap)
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
