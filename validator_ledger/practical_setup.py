"""Guided setup for a new validator: the steps, key presence and creating the workspace."""
import os
from pathlib import Path

from . import evidence, keys, practical_finance as finance
from .allocation import last_completed_utc_month
from .dashboard_html import button, esc, form, input_field as field, page_destination
from .dashboard_profile import VOTES, InputError, case_for_vote, read_profile, reporting, workspace
from .dashboard_validators import BUSY_LINE, default_directory, short_vote
from .evidence import child
from .practical_dashboard import check_completed_month, dates, panel
from .practical_jobs import retrieve


SETUP_STEPS = ("Validator", "Fetch history", "Costs and time", "Your stake (optional)")


def steps(current):
    items = ''.join(('<li aria-current="step">' if number == current else '<li>') + esc(label) + '</li>'
                    for number, label in enumerate(SETUP_STEPS, 1))
    return f'<ol class="steps" aria-label="Setup steps">{items}</ol>'


def onboarding(home, query=None, *, first_run=False, busy=False):
    if busy:
        return (f'<p class="busy-line">{esc(BUSY_LINE)}</p><div class="page-destinations">'
                + page_destination("/validators", "All validators") + '</div>')
    entered = query or {}
    latest = last_completed_utc_month()
    intro = ''
    if first_run:
        intro = ('<div class="setup-intro">'
                 '<p>Validator Ledger works out what a Solana validator earned: protocol revenue per epoch, '
                 'your costs, and profit by month and year.</p>'
                 '<p>Your data is kept on this computer, in the app’s folder.</p>'
                 '<p>An SVT key and a Birdeye key are optional. Without them the app uses public data and '
                 'skips market prices.</p></div>')
    folder = entered.get("directory", "")
    period = dict(start_month=entered.get("start_month") or latest, end_month=entered.get("end_month") or latest)
    create_form = form("practical-create",
        f'<label>Name (optional)<input name="name" type="text" value="{esc(entered.get("name", ""))}" '
        'placeholder="Northwind" maxlength="120"></label>'
        + field("Validator vote account", "vote", entered.get("vote", ""), required=True)
        + dates(period, latest)
        + f'<details class="folder-choice"{" open" if folder else ""}><summary>Data folder</summary>'
        + field("Folder path", "directory", folder)
        + '<p class="hint">Leave blank to keep data in the app’s folder.</p></details>'
        + '<ul class="readiness">' + ''.join(f'<li>{esc(line)}</li>' for line in keys.startup_lines(keys.PAGE_HOW_TO)) + '</ul>'
        + button("Fetch history"))
    existing = entered.get("existing", "")
    return (intro + steps(1) + '<div class="setup-layout">' + panel("Validator", create_form)
            + f'<div><details{" open" if existing else ""}><summary>Open an existing folder</summary>'
            + form("open", field("Folder path", "directory", existing, required=True) + button("Open folder"))
            + '</details>' + example_panel() + '</div></div>')


def example_panel():
    if not evidence.PUBLIC_ARCHIVE.is_dir():
        return ""
    return panel("February 2025 public example",
                 '<p>Chorus One’s historical statement with illustrative expenses and labor. '
                 'Uses the local public research archive.</p>'
                 + form("practical-demo", button("Open the public example")))


def create(app, fields, demo):
    vote = fields.get("vote", "").strip()
    prepared = dict(fields, basis="earned", currency="USD", period_name="Selected period", timezone="UTC",
                    public_example=demo, name=fields.get("name", "").strip() or short_vote(vote))
    directory = fields.get("directory", "").strip()
    if demo and not evidence.PUBLIC_ARCHIVE.is_dir():
        raise InputError("The public example is not installed on this computer.")
    if not demo:
        check_completed_month(reporting(prepared)["end_month"])
        try:
            case_for_vote(vote)
        except ValueError:
            raise InputError("Enter a valid 32-byte Solana vote account in base58.") from None
    if not directory:
        child(app.home, "validators").mkdir(mode=0o700, exist_ok=True)
        directory = str(app.home / "validators" / "public-example" if demo else default_directory(app.home, vote))
    # Folders this request makes, innermost first: a refused submission removes them again if still empty.
    fresh, part = [], Path(directory).expanduser()
    while part.is_absolute() and part != part.parent and not os.path.lexists(part):
        fresh.append(part)
        part = part.parent
    try:
        return _create(app, workspace(directory), prepared, demo)
    except BaseException:
        for folder in fresh:
            try:
                folder.rmdir()
            except OSError:
                break
        raise


def _create(app, root, prepared, demo):
    if demo and child(root, "dashboard-profile.json").exists():
        if not read_profile(root).get("public_example"):
            raise InputError("Choose an empty example directory.")
        app.activate(root)
        return "/overview"
    if demo:
        prepared.update(vote=VOTES["public-chorus"], name="Chorus One", start_month="2025-02",
                        end_month="2025-02", synthetic="yes")
    p = app.activate(root, "practical-create", prepared)
    if not demo:
        p["setup_pending"] = True
    if demo:
        entry = finance.default_month("2025-02")
        entry.update(mainnet_usd="1000", testnet_usd="200", management_usd="500", rpc_software_usd="100",
                     other_usd="50", workload_basis="monthly", monthly_hours="28", compensation_basis="central",
                     notes="Synthetic expenses for the public demonstration")
        finance.save_month(root, entry)
    retrieve(app, p, include_stake=True)
    return "/overview?retrieval=" + p["job"]["id"]
