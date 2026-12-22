"""Launch the local Validator Ledger dashboard."""
import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import secrets
from threading import RLock

from . import dashboard_problems as problems
from .dashboard_problems import problems_summary
from .dashboard_appearance import chosen_theme, read_theme, save_theme, theme_attribute
from .dashboard_html import (BRANDMARK, MONTH_PICKER_SCRIPT, PAGE_SWAP_SCRIPT, TAB_BOOKMARKS_SCRIPT, TABLE_TOOLS_SCRIPT, esc, form_rejected, form_revision, form_stamper, form_token,
                             form_waiting, page_destination, reveal)
from .dashboard_profile import (InputError, OtherWorkspace, PROFILE_FILE, new_profile, read_profile, save_json,
                                workspace, write_profile)
from .dashboard_validators import (LIST_FILE, directory_for, display_name, entries, forget, read_list, remember,
                                   same_folder, switcher as validator_switcher, validators_page)
from .evidence import app_data, child, folder_lock, private_root


GROUPS = (
    ("Financial reporting", (("overview", "Overview"), ("monthly", "Monthly ledger"),
                             ("stake", "Your stake"), ("reports", "Reports & evidence"))),
    ("Workspace", (("settings", "Settings"),)),
)
TITLES = {key: title for _, links in GROUPS for key, title in links}
NOTICES = {"saved": "Changes saved.",
           "opened": "Workspace opened.",
           "unusable": "That validator's folder can't be opened. The reason is shown below.",
           "unlisted": "That validator is no longer in the list. Choose one below or add it again.",
           "forgotten": "Removed from the list. Its data is unchanged.",
           "appearance": "Appearance saved."}
# Confirmations fade as toasts; a failure or a next step to act on stays on the page.
TOASTS = {"saved", "opened", "forgotten", "appearance"}
SETUP_TITLES = {"setup": "Add a validator", "validators": "Validators"}
DEFAULT_HOME = app_data() / "practical-dashboard"


@contextmanager
def locked_directory(path):
    try:
        lock = folder_lock(path)
        lock.__enter__()
    except BlockingIOError:
        raise InputError("This workspace is open in another dashboard process.") from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def shell(section, profile, body, notice="", *, error=False, toast=True, page_title="", parent_page=None, switcher="", theme="", root=None):
    p = profile or {}
    title = page_title or ("Action needs attention" if section == "error" else TITLES.get(section) or SETUP_TITLES.get(section, "Open a workspace"))
    nav = []
    current_link = ' aria-current="location"' if page_title else ' aria-current="page"'
    for group, links in GROUPS if profile else ():
        items = []
        for key, label in links:
            current = current_link if key == section else ''
            items.append(f'<a href="/{key}"{current}>{esc(label)}</a>')
        nav.append(f'<div class="nav-group"><p>{group}</p>{"".join(items)}</div>')
    name = esc(display_name(p, root) if p.get("vote") else p.get("name", "Local workspace"))
    if p.get("synthetic"):
        name += ' <small>Demo</small>'
    period = ''
    # Adding a validator is not about the open one, so its period is not shown there.
    if profile and section != "setup":
        start, end = p['start_month'], p['end_month']
        months = start if start == end else f'{start} – {end}'
        period = f'<a class="context period-link" href="/settings#period" aria-label="Change reporting period, {esc(months)}"><span>Reporting period</span><strong>{esc(months)}</strong></a>'
    navigation = '<nav aria-label="Workspace navigation">' + ''.join(nav) + '</nav>' if nav else ''
    workspace_name = f'<span class="case-name">{name}</span>'
    context = '<header>' + ('' if switcher else workspace_name) + period + '</header>' if profile else ''
    parent = ""
    if parent_page:
        href, label = parent_page
        parent = f'<a class="parent-page" href="{esc(href)}">Back to {esc(label)}</a>'
    feedback = ('notice', 'alert') if error else ('toast' if toast else 'retrieval-result', 'status')
    # A chosen mode pins the browser's own controls to it; System lets them follow the computer.
    scheme = next((mode for mode in ("light", "dark") if f'data-theme="{mode}"' in theme), "light dark")
    return (f'<!doctype html><html lang="en"{theme}><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width, initial-scale=1"><meta name="color-scheme" content="{scheme}">'
            f'<title>{esc(title)} · Validator Ledger</title>'
            '<link rel="icon" href="/logo.svg" type="image/svg+xml">'
            '<link rel="preload" href="/fonts/inter-latin.woff2" as="font" type="font/woff2" crossorigin>'
            '<link rel="stylesheet" href="/dashboard.css"></head><body>'
            '<a class="skip" href="#content">Skip to content</a>'
            # Saves made in place announce themselves here; it lives outside the region they replace.
            '<div id="ledger-announce" class="sr-only" role="status" aria-live="polite"></div><aside><div class="brand">'
            + BRANDMARK + '<div>Validator <br>Ledger</div></div>'
            + switcher + navigation + '</aside><main id="content" tabindex="-1">' + context
            + '<div class="page">' + parent + '<h1>' + esc(title) + '</h1>'
            + (f'<div class="{feedback[0]}" role="{feedback[1]}">{esc(notice)}</div>' if notice else '')
            + body + '</div></main></body></html>')


class Dashboard:
    def __init__(self, home):
        self.home = private_root(home)
        self.pointer = child(self.home, "active-workspace.json")
        self.root = None
        self.guard = None
        self.lock = RLock()
        self.token = secrets.token_urlsafe(32)
        self.worker = None
        self.retrieval_progress = None
        self.setup_draft = None        # step 1 of setup, checked but not saved
        self.setup_check = 0           # the newest address check; an older one that ends later is dropped
        self.setup_created = None      # the confirmation that made the open validator, and its folder
        try:
            target = Path(json.loads(self.pointer.read_text(encoding="utf-8"))["directory"])
        except (OSError, ValueError, KeyError, TypeError):
            target = None
        if target and target.is_absolute():
            if not child(self.home, LIST_FILE).exists():
                remember(self.home, target)
            try:
                if target.is_dir() and child(target, PROFILE_FILE).is_file():
                    self.activate(workspace(str(target)))
            except (ValueError, OSError, KeyError, AttributeError, TypeError):
                self.root = None      # the folder is listed with its reason; only the home or the port stops startup

    def close(self):
        while self.worker and self.worker.is_alive():
            self.worker.join()      # a fetch can start one more job as it ends: the check of wallets added meanwhile
        if self.guard:
            self.guard.__exit__(None, None, None)
            self.guard = None

    def activate(self, root, action="open", fields=None):
        guard = None if root == self.root else locked_directory(root)
        if guard:
            guard.__enter__()
        try:
            if child(root, PROFILE_FILE).exists():
                if action == "practical-create":
                    raise InputError("A workspace already exists here. Use Open an existing folder to open it.")
                p = read_profile(root)
                if guard and p.get("job", {}).get("state") == "Running":
                    p["job"].update(state="Interrupted", message="Retrieval was interrupted when the dashboard closed.")
                    write_profile(root, p)
            else:
                if action == "open":
                    raise InputError("Choose a directory with a saved dashboard profile.")
                p = new_profile(fields)
                p.update(workflow="practical", public_example=fields.get("public_example") is True)
                write_profile(root, p)
            save_json(self.pointer, {"directory": str(root)})
            remember(self.home, root)
        except BaseException:
            if guard:
                guard.__exit__(None, None, None)
            raise
        if guard:
            if self.guard:
                self.guard.__exit__(None, None, None)
            self.root, self.guard = root, guard
            if p.get("setup_wallets"):
                from .practical_jobs import settle_waiting_wallets
                settle_waiting_wallets(self, root, check=False)
                p = read_profile(root)
        return p

    def profile(self):
        if self.root and child(self.root, PROFILE_FILE).exists():
            p = read_profile(self.root)
            if self.retrieval_progress and p.get("job", {}).get("id") == self.retrieval_progress["id"]:
                p["job"] = self.retrieval_progress
            return p
        return None

    def render(self, section, query, error="", entered=None, field=""):
        from . import practical_forms
        with self.lock:
            p = self.profile()
            if not p and section != "setup":
                section = "validators" if read_list(self.home) else "setup"
            if section not in {*TITLES, *SETUP_TITLES}:
                raise KeyError()
            form_token.set(self.token)
            form_revision.set(p['revision'] if p else "")
            theme = read_theme(self.home)
            chosen_theme.set(theme)
            # Only Settings reads the problem log, so no other page pays for parsing it.
            problems_summary.set(dict(found=problems.summary(self.home), path=str(self.home / problems.FILE))
                                 if section == "settings" else None)
            stamper = None
            if p:
                root, mark = self.root, practical_forms.workspace_stamp(self.root, p)
                stamper = lambda action, key: (mark, practical_forms.record_stamp(root, p, action, key))
            form_stamper.set(stamper)
            task = (p or {}).get("job", {})
            running = bool(p) and task.get("state") == "Running"
            # Only a workspace with no statement yet waits behind the progress screen; other pages stay usable.
            busy = (running and task.get("kind") != "wallets" and not task.get("revenue_ready")
                    and not p.get("revenue_digest"))
            form_waiting.set(practical_forms.BUSY_ACTIONS if running else None)

            def with_rejection(draw):
                """A rejected save is shown again inside the form it came from, with what was typed."""
                nonlocal error
                rejected = (dict(action=entered.get("action"), fields=entered, message=error, field=field)
                            if entered is not None and error else None)
                marker = form_rejected.set(rejected)
                try:
                    shown = draw()
                finally:
                    form_rejected.reset(marker)
                if rejected:
                    shown = reveal(shown)
                    if rejected.get("placed"):
                        error = ""
                return shown

            from .practical_setup_steps import LABELS, page as setup_page, shown_step
            step = shown_step(p, query) if section == "setup" else ""
            if step:
                # Setup carries on beside the first fetch, so its pages never wait behind the progress screen.
                body = with_rejection(lambda: setup_page(step, self.root, p, query))
            elif busy:
                from .practical_dashboard import loading
                body = loading(section, self.root, p, query=query)
            elif section == "validators":
                body = validators_page(entries(self.home, self.root, probe_lock=True),
                                       busy=running, forget_id=query.get("forget", ""))
            elif section == "setup":
                from .practical_setup import onboarding, replacement
                listed = read_list(self.home)
                body = onboarding(self.home, entered, first_run=not listed, busy=running,
                                  step=query.get("step", ""), draft=self.setup_draft,
                                  unfinished=replacement(self.home, self.root, p))
                if listed and not p:
                    body = ('<div class="page-destinations">' + page_destination("/validators", "All validators")
                            + '</div>' + body)
            else:
                from .practical_dashboard import render
                if section == "monthly" and entered is not None:
                    typed = error
                    body = with_rejection(lambda: render(section, self.root, p, query, entered=entered, error=typed))
                    error = ""
                else:
                    body = with_rejection(lambda: render(section, self.root, p, query))
            page_title = LABELS[step] if step else ""
            parent_page = None
            if section == "stake" and p:
                from .practical_stake_tabs import navigation
                if query.get("view") == "capital" and query.get("history"):
                    page_title = "Kamino position history"
                    parent_page = ("/stake?view=capital#included-positions", "Kamino")
                else:
                    # Bookmarks into the old one-page layout open the tab that now holds their section.
                    body = navigation(query) + body + TAB_BOOKMARKS_SCRIPT + PAGE_SWAP_SCRIPT
            elif section == "reports" and p:
                from .practical_dashboard import SOURCE_COMPARISONS
                from .practical_reports import report_navigation
                if query.get("detail") == "epochs":
                    page_title = "Epoch evidence"
                    parent_page = (SOURCE_COMPARISONS, "Source comparisons")
                else:
                    body = report_navigation(query) + body + PAGE_SWAP_SCRIPT
            if " data-table-note " in body or " data-auto-submit>" in body:
                body += TABLE_TOOLS_SCRIPT
            # Any page with a form asks before leaving it with unsaved edits.
            if '<form method="post"' in body and MONTH_PICKER_SCRIPT not in body:
                body += MONTH_PICKER_SCRIPT
            rail = validator_switcher(entries(self.home, self.root), section, busy=running) if p else ""
            return shell(section, p, body, error or NOTICES.get(query.get("done"), ""),
                         error=bool(error), toast=query.get("done") in TOASTS, page_title=page_title, parent_page=parent_page, switcher=rail,
                         theme=theme_attribute(theme), root=self.root)

    def validator_icon(self, list_id):
        """The cached icon of a listed validator as (bytes, type), or None."""
        from . import validator_info
        entry = next((e for e in read_list(self.home) if e["id"] == list_id), None)
        if not entry:
            return None
        try:
            folder = Path(entry["directory"])
            return validator_info.icon_file(folder, vote=read_profile(folder)["vote"])
        except Exception:
            return None

    def download(self, query):
        from .practical_downloads import download
        with self.lock:
            p = self.profile()
            if not p:
                raise InputError("Open a validator before downloading records.")
            return download(self.root, p, query)

    @staticmethod
    def require_current(p, fields, running):
        """For saves outside the open validator's own forms: the page is up to date and no fetch is running."""
        if fields.get("revision") != (p["revision"] if p else ""):
            raise InputError("This form is out of date. Reload the page before saving.")
        if running:
            raise InputError("A fetch is running. Open Overview to follow its progress.")

    def check_validator(self, fields):
        """Look the address up before anything is created. The lookup can take a while, so the lock is released for it."""
        from .practical_setup import prepare_check, refuse_other_replacement
        from .validator_info import check
        with self.lock:
            p = self.profile()
            self.require_current(p, fields, bool(p) and p.get("job", {}).get("state") == "Running")
            draft = dict(prepare_check(self.home, fields), replaces=refuse_other_replacement(self, fields))
            self.setup_check += 1
            number = self.setup_check
        result = check(draft["vote"])
        with self.lock:
            if number != self.setup_check:
                return "/setup"        # another check, or a new validator, has taken its place
            self.setup_draft = dict(draft, result=result)
        return "/setup?step=confirm"

    def apply(self, fields, files):
        from . import practical_forms
        if fields.get("action") == "practical-check":
            return self.check_validator(fields)
        with self.lock:
            p = self.profile()
            action = fields.get("action", "")
            running = bool(p) and p.get("job", {}).get("state") == "Running"
            if action == "appearance":
                # The mode belongs to the dashboard, not to a validator, so no workspace check applies.
                save_theme(self.home, fields.get("theme", ""))
                return "/settings?done=appearance#appearance"
            if p and action.startswith("p-"):
                # A form names its validator and the record it edits; other saves leave it usable.
                if fields.get("workspace") != practical_forms.workspace_stamp(self.root, p):
                    raise OtherWorkspace("This form belongs to another validator. Open it again from the current one.")
                if running and action not in practical_forms.BUSY_ACTIONS:
                    raise InputError(practical_forms.WAIT)
                if fields.get("stamp", "") != practical_forms.record_stamp(self.root, p, action, fields.get("month", "")):
                    raise InputError("This was changed elsewhere since the page was opened. "
                                     "Check the values below and save again.")
            else:
                if action == "practical-create" and p and self.setup_created == (fields, self.root):
                    from .practical_setup_steps import address, first_open
                    if p.get("setup"):
                        return address(first_open(p))      # the same confirmation sent twice: it was already done
                self.require_current(p, fields, running)
            if action == "switch":
                try:
                    target = directory_for(self.home, fields.get("id", ""))
                except InputError:
                    return "/validators?done=unlisted"      # no row to show a reason on
                try:
                    if not target.is_dir():
                        raise InputError("Folder not found")
                    self.activate(workspace(str(target)))
                except (ValueError, OSError, KeyError, AttributeError, TypeError):
                    return "/validators?done=unusable"
                return "/" + (fields.get("return_to") if fields.get("return_to") in TITLES else "overview")
            if action == "forget":
                target = directory_for(self.home, fields.get("id", ""))
                if self.root is not None and same_folder(target, self.root):
                    raise InputError("Open another validator before removing this one.")
                forget(self.home, fields.get("id", ""))
                try:      # a removed folder must not be reopened at the next start
                    if same_folder(json.loads(self.pointer.read_text(encoding="utf-8"))["directory"], target):
                        self.pointer.unlink()
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                return "/validators?done=forgotten"
            if action in {"practical-create", "practical-demo"}:
                from .practical_setup import create
                return create(self, fields, action == "practical-demo")
            if action == "open":
                chosen = Path(fields.get("directory", "") or ".").expanduser()
                if chosen.is_absolute() and not chosen.is_dir():
                    raise InputError("Folder not found. Check the path.")      # never create a mistyped folder
                self.activate(workspace(fields.get("directory", "")))
                return "/overview?done=opened"
            if not p:
                raise InputError("Create or open a workspace first.")
            from .practical_actions import submit
            return submit(self, p, fields, files)


def startup_problem(exc, home, port):
    text = str(exc)
    if "owner-only" in text:
        return f'The dashboard folder must be private to you. Run: chmod 700 "{home}"'
    if "outside Git" in text:
        return f"The dashboard folder is inside a Git checkout: {home}. Choose a folder outside it with --home."
    if "another dashboard process" in text:
        return f"Another dashboard is already using this folder: {home}. Close it, or choose another folder with --home."
    # Windows reports a taken port with its own codes: WSAEADDRINUSE, or WSAEACCES when it is held exclusively.
    if isinstance(exc, OSError) and exc.errno in {errno.EADDRINUSE, 10048, 10013}:
        return f"Port {port} is already in use. Choose another with --port."
    return "Could not open the local workspace. Check the directory permissions and loopback port."


def main():
    from .dashboard_http import serve
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=DEFAULT_HOME, help="external owner-only dashboard directory")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-login", action="store_true", help="allow access without a password on this computer")
    args = parser.parse_args()
    os.umask(0o077)
    from .keys import startup_refusal
    refusal = startup_refusal()
    if refusal:
        parser.exit(1, refusal + "\n")
    try:
        serve(args.home, args.port, require_login=not args.no_login)
    except (OSError, ValueError) as exc:
        parser.exit(1, startup_problem(exc, Path(args.home).expanduser(), args.port) + "\n")


if __name__ == "__main__":
    main()
