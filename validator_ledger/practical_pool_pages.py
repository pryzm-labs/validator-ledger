"""Pages for the Marinade bond, validator LSTs and Marinade matching: the Wallets panel, its save and the Summary notes."""
from http.client import HTTPException

from . import practical_lst
from .dashboard_html import button, esc, form, grid, input_field as field, select_field as select
from .dashboard_profile import InputError
from .evidence import child

HINT = ("Add a liquid staking token whose pool stakes only with this validator. Tokens in your registered wallets "
        "count as your stake when Estimate historical stake gaps is on.")
NO_LIST = "Pools listed for this validator appear here after the first fetch."
FETCH = "Fetch new data reads each pool’s stake history and your token balances."
UNREAD = "The pool couldn’t be read. Try again later."
CHOOSE = "Choose a listed pool or enter a pool address."
SLOW = "Adding a pool reads it on chain, which can take up to half a minute."
KNOWN = {practical_lst.REFUSAL, practical_lst.UNSUPPORTED_POOL, practical_lst.DUPLICATE}


def _remove(pool):
    return form("p-lst-pool", f'<input type="hidden" name="remove" value="{esc(pool)}">' + button("Remove"))


def lst_panel(root, profile):
    """The saved pools with a way to remove each, then one form to add a listed or pasted pool."""
    from .practical_dashboard import panel, table
    vote = profile["vote"]
    saved = practical_lst.pools(root, vote)
    added = {row["pool"] for row in saved}
    body = '<p class="hint">' + esc(HINT) + '</p>'
    body += table(["Token", "Pool address", "Added (UTC)", "Change"],
                  ([esc(row["name"]), esc(row["pool"]), esc(row["added_utc"][:10]), _remove(row["pool"])] for row in saved),
                  empty="No pools added.")
    if saved:
        body += '<p>' + esc(FETCH) + '</p>'
    listed = [row for row in practical_lst.saved_list(root, vote) if row["pool"] not in added]
    # The empty remove field tells this form apart from the remove buttons when a rejection is placed.
    controls = [select("Listed pool", "listed", [("", "Choose a pool")] + [(r["pool"], r["name"]) for r in listed])
                ] if listed else []
    controls.append(field("Pool address", "pool"))
    has_list = child(practical_lst._dir(root, vote), practical_lst._LIST).exists()
    body += form("p-lst-pool", '<input type="hidden" name="remove" value="">' + grid(*controls)
                 + ('' if has_list else '<p class="hint">' + esc(NO_LIST) + '</p>')
                 + '<p class="hint">' + esc(SLOW) + '</p>' + button("Add pool", busy="Reading the pool…"))
    return panel("Liquid staking tokens", body, anchor="liquid-staking")


def save_lst_pool(root, profile, fields):
    """Remove a saved pool, or add one after reading it on chain. A refused or unread pool saves nothing."""
    vote = profile["vote"]
    if fields.get("remove"):
        practical_lst.remove_pool(root, vote, fields["remove"])
        return
    name = "listed" if fields.get("listed") else "pool"
    pool = fields.get(name, "").strip()
    if not pool:
        raise InputError(CHOOSE, field="pool")
    try:
        practical_lst.save_pool(root, vote, pool, read_account=practical_lst.account_reader(root, vote))
    except (OSError, HTTPException, KeyError, TypeError, IndexError):
        raise InputError(UNREAD, field=name) from None
    except ValueError as exc:
        raise InputError(str(exc) if str(exc) in KNOWN else practical_lst.UNSUPPORTED_POOL, field=name) from None


def summary_notes(root, profile, results):
    """Under the period sentence: a selected bond not yet checked, and Marinade stake that is not removed."""
    from .practical_marinade import BOND_PROVIDER, grey_notes
    from .practical_multi_stake import DEFAULT_SELECTION
    selection = profile.get("stake_selection", DEFAULT_SELECTION)
    notes = []
    if BOND_PROVIDER in selection["providers"]:
        notes += dict.fromkeys(r["providers"][BOND_PROVIDER]["note"] for r in results.values()
                               if r["providers"][BOND_PROVIDER].get("note"))
    notes += grey_notes(root, profile["vote"], list(results))
    return ''.join('<p class="hint">' + esc(note) + '</p>' for note in notes)
