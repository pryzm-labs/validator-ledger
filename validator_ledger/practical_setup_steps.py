"""Setup after the validator is created: costs, own stake and the first result, beside the running first fetch.

The profile's setup entry says how far the operator got. It is removed when setup ends.
"""
from datetime import date, timedelta
import re

from . import practical_finance as finance
from . import practical_overview as overview
from . import practical_stake as stake
from . import practical_statement as model
from .allocation import month_start
from .claims import public_key
from .dashboard_html import button, esc, form, input_field as field, page_destination
from .dashboard_profile import InputError, write_profile
from .practical_dashboard import loading, panel, table
from .practical_monthly import recurring_fields

STEP_ORDER = ("costs", "stake", "result")
LABELS = {"validator": "Validator", "costs": "Costs and time", "stake": "Your stake (optional)", "result": "First result"}


MOST_WALLETS = 50


def today():
    return date.today()


def long_date(when):
    return f"{when.day} {when:%B %Y}"


def new_state():
    """Each step an operator answers is open, done or skipped."""
    return {"costs": "open", "stake": "open"}


def first_open(profile):
    return next((step for step in STEP_ORDER if profile["setup"].get(step) == "open"), "result")


def address(step):
    return "/setup?step=" + step


def after(step):
    """The address of the step that follows."""
    return address(STEP_ORDER[STEP_ORDER.index(step) + 1])


def shown_step(profile, query):
    """The step this address opens for the open validator, or "" when the address is not one of these pages."""
    return query.get("step") if (profile or {}).get("setup") and query.get("step") in STEP_ORDER else ""


def redirect(path, query, profile):
    """Unfinished setup is where the main address leads; a finished one has no step pages."""
    unfinished = bool((profile or {}).get("setup"))
    if path in {"", "/"} and unfinished:
        return address(first_open(profile))
    if path == "/setup" and query.get("step") in STEP_ORDER and not unfinished:
        return "/overview"
    return None


def steps(current, profile=None):
    """The numbered steps. An answered one is a link, so its answer can be changed."""
    answers = (profile or {}).get("setup") or {}
    items = []
    for key, label in LABELS.items():
        answer = "done" if key == "validator" and answers else answers.get(key, "open")
        text = esc(label)
        if key != current and answer != "open":
            text = (f'<a href="{"/settings#period" if key == "validator" else address(key)}">{text}</a>'
                    f'<span class="sr-only"> ({answer})</span>')
        here = ' aria-current="step"' if key == current else ""
        items.append(f'<li class="{answer}"{here}>{text}</li>')
    return f'<ol class="steps" aria-label="Setup steps">{"".join(items)}</ol>'


def _progress(step, root, profile, query):
    job = profile.get("job", {})
    if job.get("state") == "Running":
        return loading("setup", root, profile, query={"step": step}, compact=True)
    if job.get("state") == "Complete" and query.get("retrieval") and query["retrieval"] == job.get("id"):
        return f'<p class="retrieval-result" role="status">{esc(job["message"])}</p>'
    return ""


def replaceable(profile):
    """Whether the open validator is an unfinished one with no statement yet, so another can take its place."""
    return bool(profile and profile.get("setup") and not profile.get("revenue_digest"))


def failure_panel(profile):
    """What stopped the fetch and the ways on, or "" when nothing is missing. Another job that ran since doesn't hide
    that the first fetch never finished."""
    job, saved = profile.get("job", {}), profile.get("revenue_digest")
    stopped = job.get("state") in {"Failed", "Interrupted"} and job.get("kind") != "validator-info"
    if not profile.get("setup") or job.get("state") == "Running" or (saved and not stopped):
        return ""
    title = "The fetch stopped" if stopped else "History has not been fetched yet"
    return (f'<section class="panel" id="fetch-stopped"><h2>{title}</h2>'
            + (f'<p class="notice" role="alert">{esc(job["message"])}</p>' if stopped else "")
            + ("<p>Results may be incomplete until a fetch finishes. " if saved else "<p>")
            + 'Trying again reuses what was already saved.</p><div class="actions setup-actions">'
            + form("p-setup-retry", button("Try again"))
            + ("" if saved else '<a href="/setup?step=replace">Change validator</a>')
            + '<a href="/settings#period">Change period</a></div></section>')


def _skip(step):
    """The form behind a step's Skip button, which sits beside Save in the step's own form."""
    return form("p-setup-skip", f'<input type="hidden" name="step" value="{step}">', ident="setup-skip")


SKIP_BUTTON = '<button type="submit" form="setup-skip" class="secondary-action">Skip for now</button>'


def costs_page(root, profile):
    values = {key: finance.DEFAULTS.get(key, "") for key in finance.RECURRING_FIELDS}
    values.update(finance.read_recurring(root))
    return panel("Recurring costs and time",
                 '<p>Enter what is the same most months. A month uses these unless you enter something different for it '
                 'later.</p>' + form("p-setup-costs", recurring_fields(values)
                                     + '<div class="actions">' + button("Save and continue") + SKIP_BUTTON + '</div>')
                 + _skip("costs"))


def parse_wallets(text, vote, taken=()):
    """The wallet addresses, one per line, in order. Blank lines, repeats and addresses in taken are left out."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        address = line.strip()
        if not address or address in found:
            continue
        if address == vote:
            raise InputError(f"Line {number} is the validator’s vote account, not a wallet.", field="addresses")
        try:
            found.append(public_key(address))
        except ValueError:
            raise InputError(f"Line {number} is not a valid wallet address.", field="addresses") from None
    if not found:
        raise InputError("Enter at least one wallet address, or choose Skip for now.", field="addresses")
    if len(found) > MOST_WALLETS:
        raise InputError(f"Enter up to {MOST_WALLETS} addresses at a time.", field="addresses")
    return [address for address in found if address not in taken]


def hold_wallets(root, profile, fields):
    """Keep the wallets typed into setup in the profile until they can be registered. The caller saves the profile.
    One still waiting takes the new date. One already registered is left as it is; returns whether its date differs."""
    saved = {row["address"]: row for row in stake.wallets(root, profile["vote"])}
    waiting = {row["address"]: row for row in profile.get("setup_wallets", [])}
    entered = parse_wallets(fields.get("addresses", ""), profile["vote"])
    owned = fields.get("start_date", "").strip()
    try:
        since = date.fromisoformat(owned)
        if since.isoformat() != owned:
            raise ValueError
    except ValueError:
        raise InputError("Enter the date you have owned these wallets since.", field="start_date") from None
    if since > today():
        raise InputError("Owned since can’t be in the future.", field="start_date")
    if fields.get("mine") != "yes":
        raise InputError("Tick the box to confirm these wallets are yours.", field="mine")
    numbers = [int(match.group(1)) for row in (*saved.values(), *waiting.values())
               if (match := re.fullmatch(r"Wallet ([0-9]{1,6})", row["label"]))]
    first = max(numbers, default=0) + 1
    declared = f"Declared as mine during setup on {long_date(today())}"
    new = [address for address in entered if address not in saved and address not in waiting]
    labels = {address: f"Wallet {number}" for number, address in enumerate(new, first)}
    for address in entered:
        if address not in saved:
            label = labels.get(address) or waiting[address]["label"]
            waiting[address] = dict(address=address, label=label, start_date=owned, ownership_declaration=declared)
    if waiting:
        profile["setup_wallets"] = list(waiting.values())
    return any(address in saved and saved[address]["start_date"] != owned for address in entered)


def register_waiting(root, profile):
    """Register the wallets held in the profile, then drop them from it. One already registered is left as it is."""
    waiting = profile.get("setup_wallets")
    if not waiting:
        return []
    known = {row["address"] for row in stake.wallets(root, profile["vote"])}
    saved = [stake.save_wallet(root, profile["vote"], row) for row in waiting if row["address"] not in known]
    profile.pop("setup_wallets")
    write_profile(root, profile)
    return saved


def stake_page(root, profile):
    waiting = profile.get("setup_wallets", [])
    rows = [[esc(w["address"]), esc(w["label"]), esc(w["start_date"] or "Not set"), state]
            for group, state in ((stake.wallets(root, profile["vote"]), "Added"), (waiting, "Waiting for the fetch to finish"))
            for w in group]
    early = long_date(month_start(profile["start_month"]).date() - timedelta(days=7))
    listed = table(["Wallet", "Label", "Owned since", "Status"], rows) if rows else ""
    return panel("Your wallets",
        '<p>Add the wallets you stake from to see what your own stake earns. Only public addresses are needed.</p>'
        + listed + form("p-setup-wallets",
            '<label>Wallet addresses<textarea name="addresses" rows="4" required spellcheck="false" autocomplete="off" '
            'aria-describedby="addresses-hint"></textarea></label>'
            f'<p class="hint" id="addresses-hint">One address per line, up to {MOST_WALLETS}.</p>'
            + '<div class="field-grid">' + field("Owned since", "start_date", "", "date", True, maximum=today().isoformat(),
                                                  described_by="since-hint") + '</div>'
            + f'<p class="hint" id="since-hint">Stake before this date isn’t counted. A date of {early} or earlier '
              'covers the whole period.</p>'
            + '<label class="check"><input type="checkbox" name="mine" value="yes" required>These wallets are mine</label>'
            + '<div class="actions">' + button("Save and continue") + SKIP_BUTTON + '</div>')
        + _skip("stake")
        + '<p class="hint">Wallets with different dates can be added later on '
          '<a href="/stake?view=wallets">Your stake → Wallets</a>.</p>')


def _entered(root, profile):
    """What the operator has given so far, while there is no result to show yet."""
    answers = profile["setup"]
    costs = ("Costs entered" if finance.read_recurring(root) else
             "Costs skipped" if answers.get("costs") == "skipped" else "Costs not entered yet")
    count = len({row["address"] for row in stake.wallets(root, profile["vote"]) + profile.get("setup_wallets", [])})
    wallets = (f'{count} {"wallet" if count == 1 else "wallets"} added' if count else
               "Wallets skipped" if answers.get("stake") == "skipped" else "No wallets added yet")
    return (f'<ul class="setup-next"><li>{costs} · <a href="{address("costs")}">Change</a></li>'
            f'<li>{wallets} · <a href="{address("stake")}">Change</a></li></ul>')


def _still_missing(root, profile, recorded):
    """Overview's list, with each item leading to its setup step where it has one."""
    items = []
    for kind, sentence, link, target in overview.attention_items(root, profile, recorded):
        if link == "Continue":
            continue
        items.append((kind, sentence, link, address("costs") if target == "/monthly#recurring" else target))
    if not stake.wallets(root, profile["vote"]) and not profile.get("setup_wallets"):
        items.append(("Note", overview.WALLETS_NOTE, "Add wallets", address("stake")))
    return overview.attention(items)


def _profit_needs(recorded):
    """What keeps every month without a profit: costs still to enter, a SOL price, or both. A percentage management fee
    in a month with no price waits for the price, not for the operator."""
    if any(row["operating_surplus_usd"] is not None for row in recorded):
        return ""
    unpriced = any(row["net"] is not None and row["net_usd"] is None for row in recorded)
    costs = any(key in finance.EXPENSE_FIELDS and (key != "management_usd" or row["net_usd"] is not None)
                for row in recorded for key in row["missing_expenses"])
    if costs and unpriced:
        return "<p>Profit needs your costs and a SOL price in USD. Both are missing for this period.</p>"
    if unpriced:
        return "<p>Profit needs a SOL price in USD, which is missing for this period.</p>"
    return "<p>Profit needs your costs. Until they are entered, only revenue is shown.</p>" if costs else ""


def result_page(root, profile):
    running = profile.get("job", {}).get("state") == "Running"
    if not profile.get("revenue_digest"):
        waiting = "<p>Your first result appears here when the fetch finishes.</p>" if running else ""
        return panel("What you have entered", waiting + _entered(root, profile))
    done = form("p-setup-done", button("Open the dashboard"))
    history = model.revenue(root, profile)
    if not history["epochs"]:
        return panel("No historical records for this period", '<p>Try another reporting period. '
                     '<a href="/settings#period">Change the period</a></p>') + done
    recorded = model.statement(root, profile, history)
    return (overview.period_cards(recorded) + _profit_needs(recorded) + ("" if running else _still_missing(root, profile, recorded)) + done)


KEPT_DATE = ('<p class="notice" role="status">A wallet you entered was already added, so its ownership date was not changed. '
             'Change it on <a href="/stake?view=wallets">Your stake → Wallets</a>.</p>')
PAGES = {"costs": costs_page, "stake": stake_page, "result": result_page}


def page(step, root, profile, query):
    return (steps(step, profile) + _progress(step, root, profile, query) + failure_panel(profile)
            + (KEPT_DATE if query.get("kept") else "") + PAGES[step](root, profile))


def continue_link(profile):
    return ('<div class="page-destinations">' + page_destination(address(first_open(profile)), "Continue setup") + '</div>'
            if profile.get("setup") else "")


def submit(app, p, fields):
    """Every p-setup- save. Returns the address to open next."""
    root, action = app.root, fields["action"]
    if action == "p-setup-done":
        p.pop("setup", None)
        p.pop("setup_pending", None)
        write_profile(root, p)
        return "/overview"
    if not p.get("setup"):
        raise InputError("Setup is already finished. Open Overview to continue.")
    if action == "p-setup-retry":
        from .practical_jobs import retrieve
        retrieve(app, p, include_stake=True)
        return address(first_open(p))
    if action == "p-setup-skip":
        step = fields.get("step")
        if step not in p["setup"]:
            raise InputError("Choose a setup step that can be skipped.")
        p["setup"][step] = "skipped"
    elif action == "p-setup-costs":
        step = "costs"
        saved = finance.save_recurring(root, {key: fields[key] for key in finance.RECURRING_FIELDS if key in fields})
        p["setup"][step] = "done" if saved else "skipped"
    elif action == "p-setup-wallets":
        from .practical_jobs import settle_waiting_wallets
        step = "stake"
        kept = hold_wallets(root, p, fields)
        p["setup"][step] = "done"
        write_profile(root, p)
        if p.get("job", {}).get("state") != "Running":
            settle_waiting_wallets(app, root, check=True)
        return after(step) + ("&kept=1" if kept else "")
    else:
        raise InputError("Choose a practical workspace action.")
    write_profile(root, p)
    return after(step)
