"""Setup after the validator is created: costs, own stake and the first result, beside the running first fetch.

The profile's setup entry says how far the operator got. It is removed when setup ends.
"""
from . import practical_finance as finance
from .dashboard_html import button, esc, form, page_destination
from .dashboard_profile import InputError, write_profile
from .practical_dashboard import loading, panel
from .practical_monthly import recurring_fields

STEP_ORDER = ("costs", "result")
LABELS = {"validator": "Validator", "costs": "Costs and time", "stake": "Your stake (optional)", "result": "First result"}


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


def result_page(root, profile):
    return panel("First result", form("p-setup-done", button("Open the dashboard")))


PAGES = {"costs": costs_page, "result": result_page}


def page(step, root, profile, query):
    return steps(step, profile) + _progress(step, root, profile, query) + PAGES[step](root, profile)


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
    if action == "p-setup-skip":
        step = fields.get("step")
        if step not in p["setup"]:
            raise InputError("Choose a setup step that can be skipped.")
        p["setup"][step] = "skipped"
    elif action == "p-setup-costs":
        step = "costs"
        saved = finance.save_recurring(root, {key: fields[key] for key in finance.RECURRING_FIELDS if key in fields})
        p["setup"][step] = "done" if saved else "skipped"
    else:
        raise InputError("Choose a practical workspace action.")
    write_profile(root, p)
    return after(step)
