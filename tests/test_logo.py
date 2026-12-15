"""The ledger-page mark: one drawing for the sidebar, the browser tab and the README."""
from pathlib import Path

from tests.server import local_server

ROOT = Path(__file__).resolve().parents[1]
# The drawing as approved: a page with three ruled lines that get shorter.
PAGE = '<rect x="3" y="3" width="18" height="18" rx="3"/>'
LINES = '<path d="M7.5 9H16.5M7.5 12.5H14M7.5 16H11"/>'


def test_the_sidebar_and_tab_use_the_ledger_page_mark(tmp_path):
    with local_server(tmp_path / "home") as web:
        page = web.get("/setup").decode()
        icon = web.get("/logo.svg").decode()
    assert '<link rel="icon" href="/logo.svg" type="image/svg+xml">' in page
    rail = page.split('<div class="brand">', 1)[1].split("</div>", 1)[0]
    assert '<svg class="brandmark"' in rail and 'aria-hidden="true"' in rail
    assert PAGE in rail and LINES in rail and 'stroke="currentColor"' in rail
    # The tab icon has no page colour to follow, so it carries the light and dark accents itself.
    assert icon.startswith("<svg") and PAGE in icon and LINES in icon
    assert "#0c625a" in icon and "#4fc7a8" in icon and "prefers-color-scheme:dark" in icon


def test_the_readme_shows_the_same_mark():
    logo = (ROOT / "docs/logo.svg").read_text()
    assert PAGE in logo and LINES in logo
    assert "docs/logo.svg" in (ROOT / "README.md").read_text().split("\n\n", 1)[0]
