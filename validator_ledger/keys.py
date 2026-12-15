"""The two API keys the app needs: report whether each was found, never its value, and stop without them."""
from . import practical_market_prices, svt
from .dashboard_profile import InputError

# (label, variable, what it is used for)
KEYS = (("SVT", "SVT_API_KEY", "Epoch revenue history"),
        ("Birdeye", "BIRDEYE_API_KEY", "USD market prices"))
HOW_TO = "Add keys to .env in the project folder. The README explains how to get them."
PAGE_HOW_TO = "Both keys are required. The README explains how to get and add them."


def _found(label):
    read = svt.credential if label == "SVT" else practical_market_prices.credential
    try:
        return "found" if read() else "missing"
    except (ValueError, OSError):
        return "invalid"


def status():
    rows = []
    for label, variable, used_for in KEYS:
        state = _found(label)
        line = {"found": f"{label} key found.",
                "missing": f"No {label} key ({variable}).",
                "invalid": f"The {label} key ({variable}) is not valid."}[state]
        rows.append(dict(label=label, variable=variable, state=state, used_for=used_for, line=line))
    return rows


def problems():
    return [r["line"] for r in status() if r["state"] != "found"]


def startup_lines(how_to=HOW_TO):
    rows = status()
    return [r["line"] for r in rows] + ([how_to] if any(r["state"] != "found" for r in rows) else [])


def startup_refusal():
    """The terminal message when a key is missing or not valid, or None when both were found."""
    found = problems()
    return "\n".join(["Validator Ledger needs both API keys to run.", *found, HOW_TO]) if found else None


def require():
    """Stop a fetch before it starts when a key was removed or broken after startup."""
    found = problems()
    if found:
        raise InputError(" ".join(["Validator Ledger needs both API keys to fetch data.", *found, PAGE_HOW_TO]))
