"""Guided setup for a new validator: the steps, key presence and creating the workspace."""
import os
from pathlib import Path

from . import evidence, keys, practical_finance as finance, practical_stake as stake
from .allocation import last_completed_utc_month
from .dashboard_html import button, esc, form, grid, input_field as field, page_destination
from .dashboard_profile import VOTES, InputError, case_for_vote, read_profile, reporting, text_field, workspace
from .dashboard_validators import (BUSY_LINE, default_directory, directory_for, entries, forget, period_label, read_list,
                                   same_folder, short_vote)
from .evidence import child
from .practical_dashboard import check_completed_month, completed_month_message, panel, table
from .practical_jobs import retrieve
from .practical_setup_steps import address, first_open, new_state, replaceable, steps


PERIODS = (("last", "Last month"), ("twelve", "Last 12 months"), ("custom", "Choose months"))
# What the check found, as the page says it. A vote account with a published name shows the name instead.
FOUND = {
    "unnamed": "This is a vote account. It has no published name.",
    "unread": "This is a vote account. Its published name couldn’t be read.",
    "other": "This is not a vote account. Check that you haven’t entered a wallet or identity address.",
    "missing": "No account was found at this address.",
    "unreachable": "The address couldn’t be checked just now.",
}
CREATE_FIELDS = ("name", "vote", "start_month", "end_month", "directory")


def period_choice(fields, latest):
    """The first and last month of the chosen period. Only completed months can be chosen."""
    choice = fields.get("period", "last")
    if choice == "last":
        return latest, latest
    if choice == "twelve":
        year, month = int(latest[:4]), int(latest[5:])
        return (f"{year}-01" if month == 12 else f"{year - 1}-{month + 1:02}"), latest
    if choice != "custom":
        raise InputError("Choose a reporting period.")
    period = _reporting(fields)
    if period["end_month"] > latest:
        raise InputError(completed_month_message(latest), field="end_month")
    return period["start_month"], period["end_month"]


def _reporting(fields):
    return reporting(dict(fields, basis="earned", currency="USD", period_name="Selected period", timezone="UTC"))


def _vote(fields):
    vote = fields.get("vote", "").strip()
    try:
        case_for_vote(vote)
    except ValueError:
        raise InputError("Enter a valid 32-byte Solana vote account in base58.") from None
    return vote


def prepare_check(home, fields):
    """Step 1's answers, validated before the address is looked up. Writes nothing."""
    vote = _vote(fields)
    start, end = period_choice(fields, last_completed_utc_month())
    name, directory = fields.get("name", "").strip(), fields.get("directory", "").strip()
    if name:
        text_field(fields, "name")
    if directory and not Path(directory).expanduser().is_absolute():
        raise InputError("Enter an absolute path for the private local directory.")
    return dict(vote=vote, name=name, start_month=start, end_month=end, directory=directory, period="custom")


def refuse_other_replacement(app, fields):
    """A form that names a validator to replace may only name the open one, and only before it has a statement."""
    ident = fields.get("replaces", "")
    if ident and not (app.root and same_folder(directory_for(app.home, ident), app.root) and replaceable(app.profile())):
        raise InputError("Only the open validator can be replaced, and only before its first fetch has finished.")
    return ident


def replacement(home, root, profile):
    """Step 1 filled in from the open validator, to be replaced by the one that is created. None when it can't be."""
    ident = next((row["id"] for row in read_list(home) if root and same_folder(row["directory"], root)), "")
    if not ident or not replaceable(profile):
        return None
    name = "" if profile["name"] == short_vote(profile["vote"]) else profile["name"]
    return dict(vote=profile["vote"], name=name, start_month=profile["start_month"], end_month=profile["end_month"],
                replaces=ident, wallets=bool(profile.get("setup_wallets") or stake.wallets(root, profile["vote"])))


def _hidden(values, names):
    return ''.join(f'<input type="hidden" name="{name}" value="{esc(values.get(name, ""))}">' for name in names)


def check_form(entered, latest):
    folder = entered.get("directory", "")
    # Months from a refusal or an earlier check are shown as the choice that gives them.
    chosen = entered.get("period") or ("custom" if entered.get("start_month") else "last")
    months = entered.get("start_month"), entered.get("end_month")
    if chosen == "custom":
        chosen = next((preset for preset in ("last", "twelve") if months == period_choice(dict(period=preset), latest)), chosen)
    choices = ''.join(f'<label class="check"><input type="radio" name="period" value="{value}"'
                      f'{" checked" if value == chosen else ""}>{label}</label>' for value, label in PERIODS)
    months = grid(*(field(label, key, entered.get(key) or latest, "month", maximum=latest, described_by="period-hint")
                    for label, key in (("First month", "start_month"), ("Last month", "end_month"))))
    missing = keys.problems()
    readiness = ('<ul class="readiness">' + ''.join(f'<li>{esc(line)}</li>' for line in (*missing, keys.PAGE_HOW_TO))
                 + '</ul>') if missing else ''
    replaces = _hidden(entered, ("replaces",)) if entered.get("replaces") else ""
    return form("practical-check", replaces
        + field("Validator vote account", "vote", entered.get("vote", ""), required=True)
        + f'<label>Name (optional)<input name="name" type="text" value="{esc(entered.get("name", ""))}" '
          'placeholder="Northwind" maxlength="120"></label>'
        + '<fieldset class="period-choice"><legend>Period</legend><div class="stake-choices">' + choices + '</div>'
        + f'<div class="period-months">{months}</div></fieldset>'
        + f'<p class="hint" id="period-hint">{esc(completed_month_message(latest))} One month is the quickest to fetch. '
          'You can change the period later in Settings.</p>'
        + f'<details class="folder-choice"{" open" if folder else ""}><summary>Data folder</summary>'
        + field("Folder path", "directory", folder)
        + '<p class="hint">Leave blank to keep data in the app’s folder.</p></details>'
        + readiness + button("Check validator", busy="Checking the address…"))


def confirmation(home, draft, latest):
    """What the address turned out to be, and what can be done next. Every value is carried in the form itself."""
    result = draft["result"]
    state = result["state"]
    if state == "other":
        return panel("Validator", f'<p class="notice" role="alert">{esc(FOUND["other"])}</p>' + check_form(draft, latest))
    if state == "vote" and result["name"]:
        found = f'<p class="setup-found"><strong>{esc(result["name"])}</strong></p>'
    else:
        kind = ("unnamed" if result["name_read"] else "unread") if state == "vote" else state
        found = f'<p class="{"setup-found" if state == "vote" else "notice"}" role="status">{esc(FOUND[kind])}</p>'
    facts = [["Vote account", esc(draft["vote"])]]
    if result["identity"]:
        facts.append(["Identity", esc(result["identity"])])
    if draft["name"]:
        facts.append(["Your name for it", esc(draft["name"])])
    facts.append(["Period", esc(period_label(draft["start_month"], draft["end_month"]))])
    if draft["directory"]:
        facts.append(["Data folder", esc(draft["directory"])])
    listed = ""
    if any(row["vote"] == draft["vote"] and row["id"] != draft["replaces"] for row in entries(home, None)):
        listed = ('<p class="hint">This validator is already in your list. <a href="/validators">Open it from Validators</a>, '
                  'or continue to add it again with its own data.</p>')
    again = (form("practical-check", _hidden(draft, (*CREATE_FIELDS, "period", "replaces"))
                  + button("Try again", busy="Checking the address…")) if state == "unreachable" else "")
    go = "Fetch history" if state == "vote" else "Continue without checking"
    return panel("Validator", found + table(["Detail", "Value"], facts, row_headers=True) + listed
                 + '<div class="actions setup-actions">' + again
                 + form("practical-create", _hidden(draft, (*CREATE_FIELDS, "replaces"))
                        + button(go, busy="Starting the fetch…"))
                 + '<a href="/setup?step=edit">Change</a></div>')


def onboarding(home, entered=None, *, first_run=False, busy=False, step="", draft=None, unfinished=None):
    if busy:
        return (f'<p class="busy-line">{esc(BUSY_LINE)}</p><div class="page-destinations">'
                + page_destination("/validators", "All validators") + '</div>')
    latest = last_completed_utc_month()
    if step == "confirm" and draft and entered is None:
        return steps("validator") + confirmation(home, draft, latest)
    if entered is None and step == "edit":
        entered = draft
    if entered is None and step == "replace":
        entered = unfinished
    entered = entered or {}
    intro = ''
    if entered.get("replaces"):
        intro = ('<p class="report-note">The unfinished validator is taken off the list when the new one is created. '
                 'Its folder is kept, and the recurring costs you entered are copied.'
                 + (" Wallets you entered are not copied." if (unfinished or {}).get("wallets") else "") + '</p>')
    elif first_run:
        intro = ('<div class="setup-intro">'
                 '<p>Validator Ledger works out what a Solana validator earned: protocol revenue per epoch, '
                 'your costs, and profit by month and year.</p>'
                 '<p>Your data is kept on this computer, in the app’s folder.</p></div>')
    existing = entered.get("existing", "")
    return (intro + steps("validator") + '<div class="setup-layout">' + panel("Validator", check_form(entered, latest))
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
        _vote(fields)
        keys.require()        # before any folder is made
    replaces = refuse_other_replacement(app, fields)
    carried = (finance.read_recurring(app.root), app.profile()["setup"]["costs"]) if replaces else ({}, "open")
    if not directory:
        child(app.home, "validators").mkdir(mode=0o700, exist_ok=True)
        directory = str(app.home / "validators" / "public-example" if demo else default_directory(app.home, vote))
    # Folders this request makes, innermost first: a refused submission removes them again if still empty.
    fresh, part = [], Path(directory).expanduser()
    while part.is_absolute() and part != part.parent and not os.path.lexists(part):
        fresh.append(part)
        part = part.parent
    try:
        location = _create(app, workspace(directory), prepared, demo, carried)
    except BaseException:
        for folder in fresh:
            try:
                folder.rmdir()
            except OSError:
                break
        raise
    app.setup_created = None if demo else (dict(fields), app.root)
    if replaces:
        forget(app.home, replaces)        # last, so a refused creation keeps the validator it was to replace
    return location


def _create(app, root, prepared, demo, carried):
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
        costs, answer = carried
        if costs:
            finance.save_recurring(root, costs)
        p["setup"] = dict(new_state(), costs="done" if costs else answer)
    if demo:
        entry = finance.default_month("2025-02")
        entry.update(mainnet_usd="1000", testnet_usd="200", management_usd="500", rpc_software_usd="100",
                     other_usd="50", workload_basis="monthly", monthly_hours="28", compensation_basis="central",
                     notes="Synthetic expenses for the public demonstration")
        finance.save_month(root, entry)
    retrieve(app, p, include_stake=True)
    app.setup_draft = None
    app.setup_check += 1
    if not demo:
        return address(first_open(p))
    return "/overview?retrieval=" + p["job"]["id"]
