"""The Phase bonds area of the Monthly ledger: the question for a found bond, the last check, damaged files and
a folded list where each bond's choice can be changed. It all sits in one place above the Months table."""
from calendar import month_name
from datetime import datetime, timezone
from decimal import Decimal

from .dashboard_html import esc, form
from .dashboard_validators import short_vote
from .practical_dashboard import table

ELSEWHERE_NOTE = "Refund paid to another wallet, not counted"
UNRECOGNISED_NOTE = "Phase bond transaction not recognised"
# A choice answers with the whole page: every total on it may have changed.
SWAP = ".page"
STATUS = {"confirmed": "Counted", "rejected": "Not counted", "unconfirmed": "Not confirmed yet"}


def _month(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m")


def _day(stamp):
    day = datetime.fromtimestamp(stamp, timezone.utc)
    return f"{day.day} {month_name[day.month]} {day.year}"


def bond_state(root, profile):
    """The saved bonds, the last check and any damaged file. Nothing before a capture first ran."""
    from .practical_phase_bonds import DamagedSave, bonds, last_check, saved
    vote, state = profile["vote"], dict(found=[], damaged="", check=None)
    try:
        state["check"] = last_check(root, vote)
    except DamagedSave as exc:
        state["check"] = dict(ok=False, problem=str(exc))
    if saved(root, vote):
        try:
            state["found"] = bonds(root, vote)
        except DamagedSave as exc:   # the same words the statement uses
            state["damaged"] = f"{exc}, so Phase bonds aren’t counted."
    return state


def touched(bond, period):
    """Months in the period whose deposit the bond changes: everything but a refund paid to another wallet."""
    return {_month(e["at"]) for e in bond["events"] if not e["elsewhere"]} & set(period)


def still_held(bond, last):
    """Its latest round by the end of month ``last`` was posted and not refunded to its wallet."""
    kinds = [e["kind"] for e in bond["events"]
             if not e["elsewhere"] and e["kind"] in ("posted", "returned") and _month(e["at"]) <= last]
    return bool(kinds) and kinds[-1] == "posted"


def latest_posting(bond, last=None):
    """The posting of the bond's latest round by the end of month ``last``, else its first; None without one."""
    posted = [e for e in bond["events"] if e["kind"] == "posted"]
    shown = [e for e in posted if last is None or _month(e["at"]) <= last]
    return (shown or posted or [None])[-1 if shown else 0]


def month_notes(found, period):
    """Notes for the months of confirmed bonds: a refund paid elsewhere, and a transaction not recognised."""
    notes = {}
    for bond in found:
        if bond["status"] != "confirmed":
            continue
        for event in bond["events"]:
            month = _month(event["at"])
            unrecognised = event["kind"] == "unrecognised"
            note = ELSEWHERE_NOTE if event["elsewhere"] else UNRECOGNISED_NOTE if unrecognised else ""
            if note and month in period and note not in notes.setdefault(month, []):
                notes[month].append(note)
    return notes


def _amount(event):
    """A posting's SOL value, with the jphaseLST it was paid in."""
    if event["lamports"] is None:
        return "Amount unknown"
    estimated = ", rate estimated" if event.get("rate_basis") not in (None, "exact") else ""
    paid = (f" (paid as {Decimal(event['tokens']) / 10**9:,.2f} jphaseLST{estimated})"
            if event.get("tokens", 0) > 0 else " (rate estimated)" if estimated else "")
    return f"{Decimal(event['lamports']) / 10**9:,.2f} SOL{paid}"


def _paid_elsewhere(bond, period=None):
    return any(e["kind"] == "returned" and e["elsewhere"] and (period is None or _month(e["at"]) in period)
               for e in bond["events"])


def _choice(bond, choices):
    buttons = ''.join(f'<button type="submit" name="choice" value="{value}"{extra}>{label}</button>'
                      for value, label, extra in choices)
    return form("p-phase-bond", f'<input type="hidden" name="account" value="{esc(bond["account"])}">'
                f'<div class="actions">{buttons}</div>', swap=SWAP)


MINE = ("mine", "It's mine", "")
NOT_MINE = ("not-mine", "Not mine", ' class="secondary-action"')


def bond_notice(bond, period):
    """The question for one found bond, or nothing when it has no posting or never reaches the period."""
    shown = latest_posting(bond, period[-1])
    if shown is None:
        return ""
    prior = [e["kind"] for e in bond["events"] if e["kind"] in ("posted", "returned") and _month(e["at"]) < period[0]]
    changed, before = touched(bond, period), bool(prior) and prior[-1] == "posted"
    if not changed and not before:
        return ""
    lines = [f"Phase bond found: {_amount(shown)} from wallet {short_vote(bond['wallet'])}, "
             f"posted {_day(shown['at'])}. Count it as a refundable deposit?"]
    if _paid_elsewhere(bond):
        lines.append("Its refund was paid to another wallet; enter it by hand if it was yours.")
    if before and not changed:
        lines.append("Posted before this period, so it adds nothing here.")
    return ('<div class="notice bond-notice">' + ''.join(f'<p>{esc(line)}</p>' for line in lines)
            + _choice(bond, (MINE, NOT_MINE)) + '</div>')


def bond_list(found):
    """Every found bond with its status and a button for the opposite choice, folded away."""
    def row(bond):
        posted = latest_posting(bond)
        status = STATUS[bond["status"]]
        if bond["status"] == "confirmed" and bond["choice"] is None:
            status = "Counted: wallet registered as yours"
        choices = {"confirmed": (NOT_MINE,), "rejected": (MINE,)}.get(bond["status"], (MINE, NOT_MINE))
        return [esc(short_vote(bond["wallet"])), esc(_day(posted["at"])) if posted else "Posting not found",
                esc(_amount(posted)) if posted else "—", esc(status),
                _choice(bond, choices)]
    summary = f"Phase bonds · {len(found)} found"
    return (f'<details class="bond-list" id="phase-bond-list"><summary>{esc(summary)}</summary>'
            + table(["Wallet", "Posted", "Amount", "Status", "Choice"], (row(b) for b in found)) + '</details>')


def bond_area(state, period):
    """What needs saying about Phase bonds above the Months table: a question, a failed check, a damaged file.
    The list of every bond is folded away after the results (bond_list)."""
    lines = []
    check = state["check"]
    if check is not None and not check["ok"]:
        problem = check["problem"] if not state["damaged"] else ""
        lines.append("Phase bond not checked." + (f" {problem}." if problem else ""))
    if state["damaged"]:
        lines.append(state["damaged"])
    lines += [f"Phase bond from wallet {short_vote(b['wallet'])}: its refund was paid to another wallet; "
              "enter it by hand if it was yours." for b in state["found"]
              if b["status"] == "confirmed" and _paid_elsewhere(b, period)]
    body = ''.join(f'<p class="notice">{esc(line)}</p>' for line in lines)
    body += ''.join(bond_notice(b, period) for b in state["found"] if b["status"] == "unconfirmed")
    return f'<div class="bond-area" id="phase-bonds">{body}</div>' if body else ""


AREA = "/monthly#phase-bonds"


def bond_items(root, profile):
    """Overview's needs-attention items for Phase bonds: a question waiting, a damaged file, a failed check."""
    from .allocation import months
    state, items = bond_state(root, profile), []
    period = months(profile["start_month"], profile["end_month"])
    if state["damaged"]:
        items.append(("Action", state["damaged"], "Review Phase bonds", AREA))
    # The same bonds that ask on the Monthly ledger: unanswered, and reaching the period.
    waiting = sum(1 for b in state["found"] if b["status"] == "unconfirmed" and bond_notice(b, period))
    if waiting:
        items.append(("Action", "A Phase bond was found. Confirm whether it’s yours." if waiting == 1 else
                      f"{waiting} Phase bonds were found. Confirm whether they’re yours.", "Review Phase bonds", AREA))
    check = state["check"]
    if check is not None and not check["ok"] and not state["damaged"]:
        items.append(("Note", "Phase bonds weren’t checked in the last fetch.", "Fetch new data", "/settings#retrieval"))
    return items
