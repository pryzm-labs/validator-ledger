"""Guards for the one visual system: every colour, size and font comes from a named value defined once."""
import re
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "validator_ledger"
COLOUR = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b|\b(?:rgb|hsl)a?\(")
NAMED = re.compile(r"(?<![-\w])(?:white|black|red|green|blue|gray|grey|silver|orange|yellow)(?![-\w(])")
TEXT_PAIRS = (
    [(fg, bg) for fg in ("text", "text-muted") for bg in ("page", "surface", "surface-sunk")]
    + [("accent", "surface"), ("accent", "page"), ("on-accent", "accent"), ("on-accent", "accent-strong"),
       ("gain", "surface"), ("gain", "gain-bg"), ("loss", "surface"), ("loss", "loss-bg"),
       ("warn-text", "warn-bg"), ("info-text", "info-bg"),
       ("rail-text", "rail"), ("rail-text", "rail-hover"), ("rail-text", "rail-current"),
       ("rail-text-muted", "rail"), ("rail-text-muted", "rail-current"), ("tag-text", "tag-bg")]
    + [("text-muted", bg) for bg in ("gain-bg", "loss-bg", "warn-bg", "info-bg")])
MODES = ("light", "dark")


def css():
    return re.sub(r"/\*.*?\*/", "", (PACKAGE / "dashboard.css").read_text(), flags=re.S)


def token_block(text):
    """The one :root block that defines the named values."""
    return re.search(r":root\s*\{(.*?)\}", text, re.S).group(0)


def tokens(text):
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", token_block(text)))


def palette(mode, text=None):
    """Each colour token's value in one mode. A colour token written as one bare colour fails."""
    out = {}
    for name, value in tokens(css() if text is None else text).items():
        value = value.strip()
        assert not COLOUR.match(value), name + " has one value; give it a light and a dark one"
        pair = re.fullmatch(r"light-dark\(\s*([^,]+?)\s*,\s*([^)]+?)\s*\)", value)
        assert pair or not value.startswith("light-dark"), name + " has a light-dark() value that does not parse"
        if pair:
            out[name] = pair.group(1 if mode == "light" else 2)
    return out


def rules(text):
    """The stylesheet without the token block and without @font-face blocks."""
    return re.sub(r"@font-face\s*\{.*?\}", "", text.replace(token_block(text), "", 1), flags=re.S)


def luminance(colour):
    channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(first, second):
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def expanded(colour):
    return "#" + "".join(c * 2 for c in colour[1:]) if len(colour) == 4 else colour[:7]


def test_colours_are_defined_once():
    body = rules(css())
    assert COLOUR.findall(body) == []
    assert NAMED.findall(body) == []


def test_a_malformed_light_dark_token_fails_loudly():
    for value in ("light-dark(#fff)", "light-dark(#fff, #000", "light-dark (#fff, #000)"):
        with pytest.raises(AssertionError, match="--broken"):
            palette("light", ":root { --fine: light-dark(#fff, #000); --broken: %s; }" % value)
    assert palette("dark", ":root { --fine: light-dark(#fff, #000); --size-1: 1rem; }") == {"--fine": "#000"}


def test_at_most_forty_colour_tokens():
    assert 20 <= len(palette("light")) <= 40


def test_every_colour_token_has_a_light_and_a_dark_value():
    light, dark = palette("light"), palette("dark")
    assert light.keys() == dark.keys()
    assert all(COLOUR.match(v) for v in [*light.values(), *dark.values()])
    assert (light["--page"], dark["--page"]) == ("#f6f7f4", "#0d1716")
    assert (light["--accent"], dark["--accent"]) == ("#0c625a", "#4fc7a8")
    assert (light["--rail"], dark["--rail"]) == ("#0f3531", "#0a1211")


@pytest.mark.parametrize("mode", MODES)
def test_gain_and_loss_differ_in_both_modes(mode):
    values = palette(mode)
    assert values["--gain"] != values["--loss"]
    assert values["--series-a"] != values["--series-b"]


def test_the_mode_follows_the_system_unless_chosen():
    text = css()
    assert re.search(r"color-scheme:\s*light dark", token_block(text))
    assert re.search(r':root\[data-theme="light"\]\s*\{\s*color-scheme:\s*light\s*;?\s*\}', text)
    assert re.search(r':root\[data-theme="dark"\]\s*\{\s*color-scheme:\s*dark\s*;?\s*\}', text)


def test_printing_is_always_light():
    assert re.search(r'@media print\s*\{\s*:root,\s*:root\[data-theme\]\s*\{\s*color-scheme:\s*light', css())


def test_page_code_has_no_inline_styles_or_colours():
    literal = re.compile(r"""["'\s:(]#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b""")
    for path in sorted(PACKAGE.glob("*.py")):
        source = path.read_text()
        assert 'style="' not in source and "style='" not in source, path.name
        if not path.name.startswith(("practical_", "dashboard")):
            continue
        # Standalone downloads carry their own inline <style>; those are exempt.
        page_code = re.sub(r"<style>.*?</style>", "", source, flags=re.S)
        assert literal.findall(page_code) == [], path.name


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("foreground,background", TEXT_PAIRS)
def test_text_pairs_are_readable(foreground, background, mode):
    values = palette(mode)
    ratio = contrast(expanded(values["--" + foreground]), expanded(values["--" + background]))
    assert ratio >= 4.5, f"{foreground} on {background} in {mode}: {ratio:.2f}"


FONT_NAMES = ("inter-latin", "ibm-plex-mono-latin")


def font_bytes(name):
    import base64
    return base64.b64decode((PACKAGE / "fonts" / (name + ".woff2.b64")).read_text())


@pytest.mark.parametrize("name", FONT_NAMES)
def test_font_files_match_their_recorded_hashes(name):
    import hashlib
    data = font_bytes(name)
    assert data[:4] == b"wOF2"
    assert hashlib.sha256(data).hexdigest() in (PACKAGE / "fonts" / "SOURCES.md").read_text()


def fetch(web, path, *, signed_in=True):
    """Status, headers and body of a GET, with the browser's sign-in unless told otherwise."""
    from http.client import HTTPConnection
    conn = HTTPConnection("127.0.0.1", web.server.server_port, timeout=30)
    try:
        conn.request("GET", path, headers={"Authorization": web.authorization} if signed_in and web.authorization else {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def test_fonts_are_served(tmp_path):
    from tests.server import local_server
    with local_server(tmp_path / "home") as web:
        for name in FONT_NAMES:
            status, headers, body = fetch(web, f"/fonts/{name}.woff2")
            assert status == 200 and headers["Content-Type"] == "font/woff2" and body == font_bytes(name)
            # The bundled fonts never change, so the browser keeps them instead of fetching them for every page.
            assert headers["Cache-Control"] == "private, max-age=31536000, immutable"
        for missing in ("/fonts/other.woff2", "/fonts/../dashboard.css", "/fonts/inter-latin.woff2.b64", "/fonts/"):
            assert fetch(web, missing)[0] == 404, missing
        status, headers, page = fetch(web, "/")
        assert "font-src 'self'" in headers["Content-Security-Policy"] and headers["Cache-Control"] == "no-store"
        # Every page asks for the text font before the stylesheet, so text is drawn in it from the first frame.
        head = page.decode().split("</head>")[0]
        preload = '<link rel="preload" href="/fonts/inter-latin.woff2" as="font" type="font/woff2" crossorigin>'
        assert preload in head and head.index(preload) < head.index('rel="stylesheet"')
        # Fonts sit behind the same sign-in as every page.
        assert web.authorization and fetch(web, "/fonts/inter-latin.woff2", signed_in=False)[0] == 401


def test_the_stylesheet_declares_the_two_fonts():
    faces = re.findall(r"@font-face\s*\{(.*?)\}", css(), re.S)
    assert len(faces) == 2
    for face, name in zip(faces, FONT_NAMES):
        assert f'url("/fonts/{name}.woff2") format("woff2")' in face and "font-display: block" in face
    assert re.findall(r"url\(", css()) == ["url("] * 2
    # Page titles use Inter like every other heading; the narrow display serif is gone.
    assert "serif" not in css().replace("sans-serif", "")


def declarations(prop):
    """Every (selector, value) for a property in the stylesheet's rules."""
    found = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", rules(css())):
        for name, value in re.findall(r"(?:^|;)\s*([\w-]+)\s*:\s*([^;]+)", body):
            if name == prop:
                found.append((" ".join(selector.split()), value.strip()))
    return found


def test_font_sizes_come_from_the_scale():
    values = tokens(css())
    assert [values[f"--size-{n}"].strip() for n in range(1, 7)] == ["12px", "13px", "15px", "17px", "21px", "34px"]
    for selector, value in declarations("font-size"):
        # A size relative to its parent is floored at the smallest step, so no text falls under 12px.
        relative = re.fullmatch(r"max\(\.\d+em, var\(--size-1\)\)", value) and re.search(r"small|code|pre|\.digest", selector)
        fluid = selector == ".metric-value" and value == "clamp(20px,2.1vw,30px)"
        assert re.fullmatch(r"var\(--size-[1-6]\)", value) or value == "inherit" or relative or fluid, (selector, value)
    assert [value for _, value in declarations("font")] in ([], ["inherit"] * len(declarations("font")))
    assert 'font: var(--size-3)/' in token_block(css())


def test_radii_come_from_the_scale():
    values = tokens(css())
    assert (values["--radius"].strip(), values["--radius-card"].strip()) == ("6px", "10px")
    allowed = {"var(--radius)", "var(--radius-card)", "999px", "50%", "0"}
    for selector, value in declarations("border-radius"):
        assert set(value.split()) <= allowed, (selector, value)


def test_three_font_weights():
    for selector, value in declarations("font-weight"):
        assert value in {"400", "500", "600"}, (selector, value)
    assert "font-weight: 600" in next(body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", rules(css())) if sel.strip() == "h1")


def test_sol_shows_two_decimals_and_never_hides_dust():
    from decimal import Decimal as D
    from validator_ledger.dashboard_html import sol_amount, sol_text
    assert sol_text(D("46244.38")) == "46,244.38"
    assert sol_text(D(270)) == "270.00"
    assert sol_text(D(0)) == "0.00"
    assert sol_text(D("0.0017")) == "<0.01"
    assert sol_text(D("-0.0017")) == "-<0.01"
    assert sol_text(D("0.0017"), signed=True) == "+<0.01"
    assert sol_text(D("12.5"), signed=True) == "+12.50" and sol_text(D("-12.5"), signed=True) == "-12.50"
    assert sol_text(D(0), signed=True) == "0.00"
    assert sol_text(D("0.005")) == "0.01" and sol_text(D("-0.006")) == "-0.01"
    # The exact amount is one hover away, only when something was rounded off.
    assert sol_amount(D("0.0017")) == '<span class="amount" title="0.0017">&lt;0.01</span>'
    assert sol_amount(D("515.823456789")) == '<span class="amount" title="515.823456789">515.82</span>'
    assert sol_amount(D("1234567.891"), signed=True) == '<span class="amount" title="+1,234,567.891">+1,234,567.89</span>'
    assert sol_amount(D(270)) == "270.00" and sol_amount(D("46244.38")) == "46,244.38"


def test_an_amount_below_one_lamport_never_hovers_as_zero():
    # Kamino figures come from USD, so they can carry a fraction of a lamport: 0.0000000004 SOL is 0.4 lamports.
    from decimal import Decimal as D
    from validator_ledger.dashboard_html import sol_amount
    assert sol_amount(D("0.0000000004"), signed=True) == '<span class="amount" title="+&lt;0.000000001">+&lt;0.01</span>'
    assert sol_amount(D("-0.0000000004")) == '<span class="amount" title="-&lt;0.000000001">-&lt;0.01</span>'
    assert sol_amount(D("0.0000000004")) == '<span class="amount" title="&lt;0.000000001">&lt;0.01</span>'
    # One lamport and more keep their exact digits.
    assert sol_amount(D("0.000000001"), signed=True) == '<span class="amount" title="+0.000000001">+&lt;0.01</span>'


def test_fmt_rounds_on_screen_and_stays_exact_for_print():
    from validator_ledger.practical_dashboard import fmt
    assert fmt(515823456789, "net") == '<span class="amount" title="515.823456789">515.82</span>'
    assert fmt(270 * 10**9, "net") == "270.00"
    assert fmt(515823456789, "net", exact=True) == "515.823456789" and fmt(270 * 10**9, "net", exact=True) == "270"
    assert "Unavailable" in fmt(None, "net") and fmt("1234.5", "net_usd") == "1,234.50"


def test_signed_sol_rounds_on_screen_and_stays_exact_for_print():
    from decimal import Decimal as D
    from validator_ledger.practical_capital_dashboard import signed_sol
    assert signed_sol(D("-2.123456789")) == '<span class="pnl-loss"><span class="amount" title="-2.123456789">-2.12</span></span>'
    assert signed_sol(D("3")) == '<span class="pnl-gain">+3.00</span>'
    assert signed_sol(D("0.001")) == '<span class="pnl-gain"><span class="amount" title="+0.001">+&lt;0.01</span></span>'
    assert signed_sol(D(0)) == "0.00"
    assert signed_sol(D("-2.123456789"), exact=True) == '<span class="pnl-loss">-2.123456789</span>'
    assert signed_sol(D(0), exact=True) == "0"


def test_the_printed_amount_below_one_lamport_never_reads_as_zero():
    # 0.0000000004 SOL is 0.4 lamports: real, but too small for nine decimals. Print agrees with the screen's hover.
    from decimal import Decimal as D
    from validator_ledger.practical_capital_dashboard import signed_sol
    assert signed_sol(D("0.0000000004"), exact=True) == '<span class="pnl-gain">+&lt;0.000000001</span>'
    assert signed_sol(D("-0.0000000004"), exact=True) == '<span class="pnl-loss">-&lt;0.000000001</span>'
    assert signed_sol(D("1234.5"), exact=True) == '<span class="pnl-gain">+1,234.5</span>'
    assert signed_sol(None, exact=True) == '<span class="muted" aria-label="Unavailable">—</span>'


def test_the_printable_statement_keeps_full_precision(tmp_path):
    from tests.server import local_server
    from tests.test_multi_stake import combined_example
    with local_server(tmp_path / "home") as web:
        combined_example(web, tmp_path / "synthetic")
        statement = web.get("/download?kind=print").decode()
        page = web.get("/overview").decode()
    # The download keeps the exact, trimmed SOL figures; only the screen rounds.
    assert "<td>200</td><td>20</td><td>0</td><td>180</td>" in statement and 'class="amount"' not in statement
    assert "<td>200.00</td>" in page and "<td>180.00</td>" in page


def test_status_label_renders_each_kind_and_escapes_its_text():
    from validator_ledger.dashboard_html import status_label
    assert status_label("estimated") == '<span class="status status-estimated">Estimated</span>'
    assert status_label("partial", "2 of 3 months") == '<span class="status status-partial">Partial</span> 2 of 3 months'
    assert status_label("absent", "<b>") == '<span class="status status-absent">Missing</span> &lt;b&gt;'
    assert status_label("uncounted") == '<span class="status status-uncounted">Not counted</span>'
    with pytest.raises(ValueError):
        status_label("recorded")


def test_the_ledger_labels_missing_months_and_keeps_its_status_words_as_data(tmp_path):
    from tests.server import local_server
    from tests import test_monthly_ledger as ledger
    from tests.test_overview import ENTERED
    from validator_ledger import practical_monthly
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        web.post("/monthly?month=2025-02", "p-month", ENTERED)
        web.post("/monthly?month=2025-03", "p-month", dict(ENTERED, monthly_hours=""))
        page = web.get("/monthly").decode()
    assert '<span class="status status-absent">Missing</span> not started' in page
    assert '<span class="status status-partial">Partial</span> 1 missing' in page and 'aria-label="Operator time"' in page
    assert "Missing:" not in page
    assert ">Complete<" in page and "status-complete" not in page and "status-missing" not in page
    assert ".status-missing" not in css() and ".status-complete" not in css()
    # The words code compares are unchanged.
    blank = dict(recurring_inputs=[], entered_inputs=[], operating_surplus_usd=None, economic_profit_usd=None,
                 missing_expenses=[], labor_value_usd=None, net_usd=1)
    assert practical_monthly.month_status(blank)[0] == "Not started"


def test_a_partial_card_carries_the_partial_label():
    from decimal import Decimal as D
    from validator_ledger import practical_overview
    rows = [dict(month=m, net=90 * 10**9, net_usd=D(9000), operating_surplus_usd=pnl, economic_profit_usd=pnl)
            for m, pnl in (("2025-02", D(7500)), ("2025-03", None))]
    cards = practical_overview.period_cards(rows)
    assert cards.count('<span class="status status-partial">Partial</span> 1 of 2 months') == 2


def test_by_epoch_labels_estimates_and_what_is_not_counted(tmp_path):
    from tests.server import local_server
    from tests.test_multi_stake import combined_example
    with local_server(tmp_path / "home") as web:
        combined_example(web, tmp_path / "synthetic")
        page = web.get("/stake?view=epochs").decode()
    assert "Not selected" not in page and "Not included" not in page and "Left out because" not in page
    assert '<span class="status status-uncounted">Not counted</span>' in page


def shown_text(page):
    """What a reader meets: the page's text plus its tooltips and accessible labels, without markup, scripts or styles."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    spoken = " ".join(re.findall(r'(?:aria-label|title|data-note|placeholder)="([^"]*)"', page))
    return re.sub(r"<[^>]+>", " ", page) + " " + spoken


def test_one_name_per_thing(tmp_path):
    from tests.server import local_server
    from tests.test_multi_stake import combined_example
    with local_server(tmp_path / "home") as web:
        combined_example(web, tmp_path / "synthetic")
        pages = {path: shown_text(web.get(path).decode()) for path in (
            "/overview", "/monthly", "/stake", "/stake?view=epochs", "/stake?view=wallets", "/stake?view=scenarios",
            "/stake?view=capital", "/settings", "/reports")}
    for path, text in pages.items():
        # Scenario A keeps its exported name; nothing else on screen uses the old words.
        text = text.replace("With personal stake", "")
        for old in ("Personal stake", "personal stake and matching", "Personal direct", "Personal active", "Personal directed",
                    "Personal direction", "Personal share", "Rank without personal", "retriev", "Retriev"):
            assert old not in text, (path, old, text[max(0, text.find(old) - 60):text.find(old) + 60])
        assert "&lt;span" not in text and "<span" not in text, path
    assert "Kamino" in pages["/stake?view=capital"] and pages["/stake?view=capital"] != pages["/stake"]
    assert "without my stake and matching" in pages["/stake?view=scenarios"]
    assert "Fetch data" in pages["/settings"] and "Your direct stake" in pages["/stake"]


def test_the_sfdp_note_never_shows_a_real_amount_as_zero():
    from validator_ledger.practical_provider_forms import sfdp_card_note
    sol = 10**9
    lines = sfdp_card_note(dict(foundation_active_lamports=40_000 * sol + 1, activation_target_lamports=40_000 * sol,
                                activation_marginal_lamports=10_000 * sol, active_target_epoch=800, estimated=True))
    assert "Residual, kept either way: <0.01 SOL" in lines and "Target without your stake: 30,000.00 SOL" in lines


def test_gap_notes_say_your_stake():
    from validator_ledger.practical_dashboard import stake_gap
    assert stake_gap(dict(stake_gap_epochs=[801])) == "an estimate of your stake earnings for epoch 801"
    assert stake_gap(dict(stake_gap_epochs=[801, 802], bonus_gap_epochs=[801])).startswith("your stake or pool matching earnings")


def test_fractional_sol_stays_exact_in_print_tables():
    from validator_ledger.practical_dashboard import summary_table
    rows = [dict(month="2025-02", net=515823456789)]
    assert "<td>515.823456789</td>" in summary_table(rows, ("month", "net"), exact=True)
    assert 'title="515.823456789">515.82</span>' in summary_table(rows, ("month", "net"))


def test_choice_controls_use_the_accent():
    assert re.search(r"input\[type=radio\][^{]*\{[^}]*accent-color:\s*var\(--accent\)", css())


def test_svg_text_always_has_a_class():
    """An SVG <text> with no class draws in the default black, which vanishes in dark mode."""
    for path in sorted(PACKAGE.glob("*.py")):
        if not path.name.startswith(("practical_", "dashboard")):
            continue
        for tag in re.findall(r"<text(?=[\s>])[^>]*>", path.read_text()):
            assert ' class="' in tag, (path.name, tag)


def test_page_modules_stay_small():
    for path in sorted(PACKAGE.glob("practical_*.py")):
        assert len(path.read_text().splitlines()) <= 600, path.name


def test_a_targeted_section_is_not_outlined():
    assert ":target" not in css()


def test_success_messages_are_toasts_and_errors_stay_inline():
    from validator_ledger.dashboard import shell
    saved = shell("settings", None, "<p>body</p>", "Appearance saved.")
    assert '<div class="toast" role="status">Appearance saved.</div>' in saved
    failed = shell("settings", None, "<p>body</p>", "Check the value.", error=True)
    assert '<div class="notice" role="alert">Check the value.</div>' in failed and "toast" not in failed
    assert re.search(r"\.toast\s*\{[^}]*position:\s*fixed", css())


def test_the_info_icon_sits_inside_the_usd_line():
    from validator_ledger.practical_provider_forms import comparison
    from decimal import Decimal
    row = dict(month="2025-02", net=Decimal("1.5"), net_usd=Decimal("150"), operating_surplus_usd=None, economic_profit_usd=None,
               attributable_net=None, stake_gap_estimates=["Vault uses epoch 700"])
    html = comparison([dict(row, stake_gap_estimates=[])], [row])
    lines = re.findall(r'<small class="cell-note">150\.00 USD(.*?)</small>', html, re.S)
    assert any("data-table-note" in line for line in lines)


def test_the_monthly_estimate_notes_share_one_calm_box():
    from decimal import Decimal
    from validator_ledger.practical_dashboard import financial_display
    recorded = [dict(month="2025-02", net=Decimal(1), net_usd=Decimal(100)), dict(month="2025-03", net=Decimal(1), net_usd=Decimal(100))]
    rows = [dict(recorded[0], partial_stake_adjustment=True, stake_gap_sources=["Native", "SolBlaze"],
                 stake_gap_estimates=["Vault uses epoch 700"]),
            dict(recorded[1], net=None, net_usd=None, stake_gap_sources=[])]
    _, note = financial_display(rows, recorded)
    assert note.count('class="view-status"') == 1 and 'class="notice"' not in note
    assert "Missing coverage includes Native, SolBlaze." in note and "Some stake values use earlier epochs." in note
    assert "available for 1 of 2 months" in note
    nothing = [dict(row, net=None, net_usd=None, stake_gap_sources=["Native"]) for row in recorded]
    # With no month covered, recorded results are shown; the page's one view line says so.
    assert financial_display(nothing, recorded) == (recorded, "")


def test_buttons_repaint_at_once_when_the_theme_changes():
    # A transitioned light-dark() colour keeps the old theme's value in Chromium until something else repaints it.
    rule = re.search(r"button,\.button \{[^}]*\}", css()).group(0)
    assert "transition" in rule and "background-color" not in rule and "border-color" not in rule


def test_money_columns_line_up_on_the_right():
    # The Months, Monthly PnL and Calendar years tables hold amounts after their first columns.
    rule = re.search(r"([^}]*)\{ text-align: end \}", css().split(".months-table :is(thead th, tbody td):nth-child(n+4)", 1)[1])
    assert rule and ".profit-table :is(thead th, tbody td):not(:first-child)" in rule.group(1)
    assert "#calendar-years :is(thead th, tbody td):nth-child(n+4)" in rule.group(1)


@pytest.mark.parametrize("path", ["/overview", "/monthly?month=2025-02", "/stake?view=wallets", "/settings", "/reports?view=prices",
                                  "/setup"])
def test_pages_speak_to_operators_not_developers(tmp_path, path):
    from tests.server import local_server
    from tests import test_monthly_ledger as ledger
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        page = web.get(path).decode()
    for phrase in (".env", "Re-ingest", "this Mac", "Ownership end (exclusive)", "Local supporting reference", "rpc and software"):
        assert phrase not in page, phrase


def test_folding_sections_use_one_chevron_and_reach_a_tap_size():
    style = css()
    assert re.search(r"details:not\(\.switcher\) > summary \{[^}]*list-style: none[^}]*min-height: 24px", style)
    assert "details:not(.switcher) > summary::before" in style and "details:not(.switcher)[open] > summary::before" in style
    # Small controls and links that stand alone are at least 24 px tall on a phone.
    assert re.search(r"a\.secondary-action[^{]*\{[^}]*min-height: 24px", style)
    assert re.search(r"\.attention-list a, \.months-table th\[scope=row\] a, \.ledger-sections details > a \{[^}]*min-height: 24px", style)
    # Small text inside a choice label meets the 11 px floor.
    assert re.search(r"label small \{ font-size: var\(--size-1\)", style)
    assert re.search(r'label:has\(> input\[name="address"\]\) \{ grid-column: 1 / -1', style)


def test_editor_footer_and_page_context(tmp_path):
    from tests.server import local_server
    from tests import test_monthly_ledger as ledger
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        editor = web.get("/monthly?month=2025-02").decode().split('class="month-editor"')[1]
        overview = web.get("/overview").decode()
        setup = web.get("/setup").decode()
    # The foreign-currency invoice comes before the month's Save, which still submits the month form.
    month_form = re.search(r'<form [^>]*id="(month-form-2025-02)"', editor).group(1)
    assert editor.index("Enter a foreign-currency invoice") < editor.index("Save month")
    assert f'<button type="submit" form="{month_form}">Save month</button>' in editor
    # The chart's month links stay reachable by screen readers.
    assert 'class="monthly-chart" role="group"' in overview and 'role="img" aria-label="Net protocol' not in overview
    # Adding a validator does not show the current validator's period.
    assert "period-link" not in setup and "period-link" in overview


def test_remaining_minor_fixes(tmp_path):
    from tests.server import local_server
    from tests import test_monthly_ledger as ledger
    from validator_ledger.dashboard_html import form_waiting, submit_for
    with local_server(tmp_path / "home") as web:
        ledger.build(web, tmp_path / "ledger")
        editor = web.get("/monthly?month=2025-02").decode().split('class="month-editor"')[1]
        overview = web.get("/overview").decode()
        # A pasted amount with spaces around it is accepted by the browser and the server alike.
        assert r'pattern="\s*[0-9]*[.]?[0-9]*\s*"' in editor
        web.post("/monthly?month=2025-02", "p-month", dict(mainnet_usd=" 1200 "))
        assert 'name="mainnet_usd" type="text" value="1200"' in web.get("/monthly?month=2025-02").decode()
    # The month's fee field shows its unit like the recurring one.
    fee = re.search(r'<label>[^<]*<span[^>]*>[^<]*</span>?[^<]*<span class="field-unit"><input [^>]*name="management_estimate_pct"[^>]*>'
                    r'<span aria-hidden="true">([^<]*)</span>', editor)
    assert fee and fee.group(1) == "%"
    # Chart text is drawing, not content: the month links carry their names.
    chart = overview.split('class="monthly-chart"')[1].split("</svg>")[0]
    assert chart.count("<text") == chart.count('<text aria-hidden="true"') > 0
    # A Save button outside its form waits with it during a fetch.
    token = form_waiting.set(set())
    try:
        assert submit_for("p-month", "f", "Save") == '<button type="submit" form="f" class="waiting" disabled>Save</button>'
    finally:
        form_waiting.reset(token)
    assert submit_for("p-month", "f", "Save") == '<button type="submit" form="f">Save</button>'


def media_block(query):
    """The rules inside one @media block, found by matching its braces."""
    text = css()
    start = text.index("{", text.index("@media " + query)) + 1
    depth, at = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(text[at], 0)
        at += 1
    return text[start:at - 1]


def rule(text, selector):
    """The declarations of the rule whose selector list is exactly this one."""
    for found_selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
        if " ".join(found_selector.split()) == selector:
            return body
    raise AssertionError(selector + " has no rule")


def test_a_toast_never_blocks_a_click():
    # The toast floats over the page for about four seconds; clicks pass through it to what lies beneath.
    toast = rule(rules(css()), ".toast")
    assert re.search(r"pointer-events:\s*none", toast) and "toast-out .4s ease-in 4s forwards" in toast


def test_validator_switcher_links_reach_a_tap_size_on_a_phone():
    assert re.search(r"min-height:\s*44px", rule(media_block("(max-width:560px)"), ".switcher-links a"))


def test_only_buttons_in_a_row_lose_the_gap_above_them():
    style = rules(css())
    # Buttons that stand alone keep their gap; buttons side by side in a row or toolbar line up with no gap above.
    assert re.search(r"margin-top:\s*12px", rule(style, "button,.button"))
    in_row = rule(style, ".actions button,.actions .button,.report-toolbar button")
    assert re.search(r"margin-top:\s*0\b", in_row)
