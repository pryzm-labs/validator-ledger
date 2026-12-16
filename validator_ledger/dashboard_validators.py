"""The validators this dashboard has opened: a list of workspace folders kept in the dashboard home."""
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
from uuid import uuid4

from .dashboard_html import esc, form, page_destination
from .dashboard_profile import PROFILE_FILE, InputError, read_profile, save_json
from .evidence import child
from . import validator_info

LIST_FILE = "validators.json"
OLD_DEFAULT_NAME = "Validator workspace"
BUSY_LINE = "Switching and adding validators are available when the current fetch finishes."
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _stored_rows(home):
    try:
        rows = json.loads(child(home, LIST_FILE).read_text(encoding="utf-8"))["validators"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return rows if isinstance(rows, list) else []


def _readable(row):
    return isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("directory"), str)


def read_list(home):
    """The readable rows; a damaged row is skipped so the others still open."""
    return [dict(id=row["id"], directory=row["directory"]) for row in _stored_rows(home) if _readable(row)]


def _save(home, rows):
    kept = [row for row in _stored_rows(home) if not _readable(row)]     # never drop a damaged row unseen
    save_json(child(home, LIST_FILE), dict(version=1, validators=rows + kept))


def same_folder(first, second):
    if Path(first) == Path(second):
        return True
    try:
        return os.path.samefile(first, second)       # another spelling, such as letter case on this volume
    except OSError:
        return False


def remember(home, directory):
    folder = str(Path(directory).expanduser().resolve())
    rows = read_list(home)
    for row in rows:
        if same_folder(row["directory"], folder):
            return row["id"]
    rows.append(dict(id=uuid4().hex, directory=folder))
    _save(home, rows)
    return rows[-1]["id"]


def directory_for(home, entry_id):
    for row in read_list(home):
        if row["id"] == entry_id:
            return Path(row["directory"])
    raise InputError("Choose a validator from the list.")


def forget(home, entry_id):
    directory_for(home, entry_id)
    _save(home, [row for row in read_list(home) if row["id"] != entry_id])


def short_vote(vote):
    return vote if len(vote) <= 9 else vote[:4] + "…" + vote[-4:]


def display_name(profile, folder=None):
    """The operator's own name, else the validator's published on-chain name, else the shortened vote account."""
    name, vote = profile.get("name") or "", profile["vote"]
    if name and name not in (OLD_DEFAULT_NAME, short_vote(vote)):
        return name
    published = validator_info.read(folder, vote=vote) if folder else None
    return (published or {}).get("name") or short_vote(vote)


def period_label(start_month, end_month):
    (first_year, first), (last_year, last) = (month.split("-") for month in (start_month, end_month))
    first, last = MONTHS[int(first) - 1], MONTHS[int(last) - 1]
    if start_month == end_month:
        return f"{first} {first_year}"
    if first_year == last_year:
        return f"{first} – {last} {last_year}"
    return f"{first} {first_year} – {last} {last_year}"


def _locked_elsewhere(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _status(profile):
    task = profile.get("job") or {}
    if task.get("state") == "Running":
        return "Fetching data"
    if task.get("state") in {"Failed", "Interrupted"}:
        return "Fetch stopped"
    if not profile.get("revenue_digest"):
        return "No data yet"
    if task.get("state") == "Complete" and isinstance(task.get("started"), int):
        try:
            day = datetime.fromtimestamp(task["started"], timezone.utc)
        except (OverflowError, OSError, ValueError):
            return "Data saved"
        return f"Data fetched {day.day} {MONTHS[day.month - 1]} {day.year}"
    return "Data saved"


def describe(entry, active_root, *, probe_lock=False):
    folder = Path(entry["directory"])
    active = active_root is not None and same_folder(folder, active_root)
    row = dict(id=entry["id"], directory=str(folder), usable=False, reason="", active=active, name=folder.name,
               vote="", short_vote="", period="", status="", tags=[], icon=False)
    profile = None
    try:
        if not folder.is_dir():
            row["reason"] = "Folder not found"
        elif folder.stat().st_mode & 0o077:
            row["reason"] = "Folder is not owner-only"
        elif folder.is_symlink() or not child(folder, PROFILE_FILE).is_file():
            row["reason"] = "Not a compatible workspace"
        else:
            profile = read_profile(folder)
            if probe_lock and not active and _locked_elsewhere(folder):
                row["reason"] = "Open in another dashboard"
    except Exception:      # whatever is wrong with one folder, the list and every other page still render
        row["reason"], profile = "Not a compatible workspace", None
    if profile:
        try:
            published = validator_info.read(folder, vote=profile["vote"]) or {}
            row.update(name=display_name(profile, folder), vote=profile["vote"], short_vote=short_vote(profile["vote"]),
                       icon=bool(published.get("icon")),
                       period=period_label(profile["start_month"], profile["end_month"]), status=_status(profile),
                       tags=["Example"] if profile.get("public_example") or profile.get("synthetic") else [])
        except Exception:
            row["reason"] = "Not a compatible workspace"
    row["usable"] = not row["reason"]
    return row


def entries(home, active_root, *, probe_lock=False):
    return [describe(entry, active_root, probe_lock=probe_lock) for entry in read_list(home)]


def _initials(name):
    words = [word for word in name.replace("…", " ").split() if word[:1].isalnum()]
    letters = "".join(word[0] for word in words[:2]) if len(words) > 1 else name[:2]
    return letters.upper()


def _mark(row):
    if row.get("icon"):
        return f'<img class="initials" src="/validator-icon?id={esc(row["id"])}" alt="">'
    return f'<span class="initials" aria-hidden="true">{esc(_initials(row["name"]))}</span>'


def _row(row, busy):
    facts = " · ".join(part for part in (row["short_vote"], row["period"]) if part)
    state = " · ".join([part for part in (row["status"],) if part] + row["tags"])
    detail = (f'<span class="muted">{esc(facts)}</span>' if facts else '') + (
        f'<span class="validator-status">{esc(state)}</span>' if state else '')
    if not row["usable"]:
        detail += (f'<span class="validator-problem">{esc(row["reason"])}</span>'
                   f'<span class="muted validator-path">{esc(row["directory"])}</span>')
    if row["active"]:
        action = '<span class="validator-current">Open now</span>'
    elif busy:
        action = ''
    else:
        action = form("switch", f'<input type="hidden" name="id" value="{esc(row["id"])}">'
                      '<button type="submit">Open</button>') if row["usable"] else ''
        action += f'<a class="validator-remove" href="/validators?forget={esc(row["id"])}">Remove from list</a>'
    classes = "validator-row" + (" current" if row["active"] else "") + ("" if row["usable"] else " unusable")
    return (f'<li class="{classes}">{_mark(row)}'
            f'<div class="validator-main"><strong>{esc(row["name"])}</strong>{detail}</div>'
            f'<div class="validator-actions">{action}</div></li>')


def validators_page(rows, *, busy, forget_id=""):
    body = f'<p class="busy-line">{esc(BUSY_LINE)}</p>' if busy else ''
    target = next((row for row in rows if row["id"] == forget_id and not row["active"]), None)
    if target and not busy:
        body += (f'<section class="panel" id="forget"><h2>Remove {esc(target["name"])} from the list</h2>'
                 f'<p>This forgets the folder. Its data stays at {esc(target["directory"])}.</p>'
                 + form("forget", f'<input type="hidden" name="id" value="{esc(target["id"])}">'
                        '<button type="submit">Remove from list</button>')
                 + '<a class="cancel" href="/validators">Cancel</a></section>')
    if rows:
        body += '<ul class="validator-list">' + ''.join(_row(row, busy) for row in rows) + '</ul>'
    else:
        body += '<p class="muted">No validators yet.</p>'
    if not busy:
        body += '<div class="page-destinations">' + page_destination("/setup", "Add validator") + '</div>'
    return body


def switcher(rows, section, *, busy):
    current = next((row for row in rows if row["active"]), None)
    items = []
    for row in rows:
        label = f'<strong>{esc(row["name"])}</strong><small>{esc(row["short_vote"])}</small>'
        if row["active"]:
            items.append(f'<li class="current" aria-current="true">{label}</li>')
        elif not row["usable"]:
            continue
        elif busy:
            items.append(f'<li>{label}</li>')
        else:
            items.append('<li>' + form("switch", f'<input type="hidden" name="id" value="{esc(row["id"])}">'
                                       f'<input type="hidden" name="return_to" value="{esc(section)}">'
                                       f'<button type="submit">{label}</button>') + '</li>')
    if current:
        tag = f'<small class="tag">{esc(current["tags"][0])}</small>' if current["tags"] else ''
        summary = (_mark(current) +
                   f'<span class="switcher-name"><strong>{esc(current["name"])}</strong>'
                   f'<small>{esc(current["short_vote"])}</small>{tag}</span>')
    else:
        summary = '<span class="switcher-name"><strong>Validators</strong></span>'
    links = '<a href="/validators">All validators</a>' + ('' if busy else '<a href="/setup">Add validator</a>')
    return ('<details class="switcher"><summary>' + summary + '</summary>'
            + (f'<ul>{"".join(items)}</ul>' if items else '')
            + (f'<p>{esc(BUSY_LINE)}</p>' if busy else '') + f'<div class="switcher-links">{links}</div></details>')


def default_directory(home, vote):
    base = Path(home) / "validators"
    number = 1
    while True:
        folder = base / (vote[:8] + ("" if number == 1 else f"-{number}"))
        if not folder.exists() or (folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir())):
            return folder
        number += 1
