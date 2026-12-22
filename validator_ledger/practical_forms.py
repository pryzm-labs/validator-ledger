"""Where each practical form lives and which saved record it edits.

A rejected save returns to its form, and a form is out of date only when its own record changed.
"""
import json
from hashlib import sha256
from pathlib import Path

from . import practical_finance as finance
from .claims import public_key

# Profile keys a form edits. A save elsewhere that leaves them alone does not make the form out of date.
PROFILE_KEYS = {
    "p-period": ("name", "start_month", "end_month"),
    "p-thresholds": ("threshold_pct", "threshold_usd"),
    "p-map": ("mappings",), "p-unmap": ("mappings",),
    "p-pools": ("selected_pools",),
    "p-vault-estimate": ("vault_estimate_period",),
    "p-provider-selection": ("stake_selection", "estimate_stake_gaps"),
    "p-payer": ("cost_responsibility", "cost_evidence"),
    "p-capital-settings": ("capital_performance", "kamino_stake_rate"),
}
# Record stores under practical-stake/<vote>/. Where the record is chosen inside the form, the whole store is stamped.
STORES = {
    "p-wallet": "wallets", "p-stake": "manual", "p-provider-observation": "provider-epochs", "p-sfdp": "sfdp",
    "p-capital-cost": "capital-inputs", "p-capital-override": "capital-inputs",
    "p-capital-position": "kamino-positions", "p-capital-include": "kamino-positions",
    "p-phase-bond": "phase-bonds",
}

HISTORICAL = {"p-thresholds", "p-map", "p-unmap", "p-payer", "p-stake"}
CAPITAL = {"p-capital-settings", "p-capital-position", "p-capital-cost", "p-capital-override", "p-capital-include"}

# Saves that touch nothing a running fetch reads or writes, and that start no fetch and rebuild no statement.
BUSY_ACTIONS = {"p-month", "p-fx", "p-recurring", "p-provider-selection", "p-vault-estimate", "p-pools",
                "p-financial-view", "p-setup-done", "p-setup-costs", "p-setup-skip",
                "p-setup-wallets"}
WAIT = "A fetch is running. This can be saved when it finishes."


def home(action, fields):
    """Return (section, query) for the page that shows this action's form, or None when it has no form to return to."""
    if action in {"p-month", "p-fx"}:
        return "monthly", {"month": fields.get("month", "")}
    if action == "p-recurring":
        return "monthly", {"edit": "recurring"}
    if action == "p-setup-costs":
        return "setup", {"step": "costs"}
    if action == "p-setup-wallets":
        return "setup", {"step": "stake"}
    if action == "p-phase-bond":
        return "monthly", {}
    if action in {"p-period", "appearance"}:
        return "settings", {}
    if action in HISTORICAL:
        return "reports", {"detail": "historical"}
    if action in {"p-wallet", "p-lst-pool"}:
        return "stake", {"view": "wallets"}
    if action in {"p-provider-selection", "p-vault-estimate"}:
        return "stake", {}
    if action in {"p-provider-observation", "p-sfdp"}:
        epoch = fields.get("epoch", "")
        return "stake", dict({"view": "epochs"}, **({"epoch": epoch} if epoch.isdigit() else {}))
    if action in CAPITAL:
        return "stake", {"view": "capital"}
    if action in {"p-pools", "p-financial-view"}:
        return "stake", {"view": "scenarios"}
    return None


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def workspace_stamp(root, profile):
    """Identify the open validator, so a form left open on another one is never applied to this one."""
    return _digest([str(Path(root).resolve()), profile.get("vote")])


def record_stamp(root, profile, action, key=""):
    """Digest of the saved record this action edits; empty for an action with no record."""
    if action in {"p-month", "p-fx"}:
        return _digest(finance.read_months(root).get(key))
    if action in {"p-recurring", "p-setup-costs"}:
        return _digest(finance.read_recurring(root))
    if action == "p-lst-pool":
        # Only the list of added pools: a fetch rewrites the pools' evidence beside it.
        path = Path(root) / "practical-stake" / public_key(profile["vote"]) / "lst" / "lst-pools.json"
        return _digest(sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
    if action in PROFILE_KEYS:
        return _digest([profile.get(name) for name in PROFILE_KEYS[action]])
    if action in STORES:
        # Read the store where it lies; looking must not create it.
        directory = Path(root) / "practical-stake" / public_key(profile["vote"]) / STORES[action]
        files = sorted(directory.glob("*.json")) if directory.is_dir() else []
        return _digest([[path.name, sha256(path.read_bytes()).hexdigest()] for path in files])
    return ""
