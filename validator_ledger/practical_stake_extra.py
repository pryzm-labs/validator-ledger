"""The Marinade bond, single-validator LSTs and Marinade Stake Matching in the stake model.

Thin hooks for ``practical_multi_stake.combined_history``; every figure comes from saved data only."""
from . import practical_lst, practical_marinade
from .practical_lst import LST_PROVIDER
from .practical_marinade import BOND_PROVIDER

EXTRA_PROVIDERS = (BOND_PROVIDER, LST_PROVIDER)
BOND_WALLET = "validator"   # the bond belongs to the vote account, so its saved records use this key
NOT_CHECKED = "not checked"
NOT_CHECKED_NOTE = "Marinade bond not checked yet: fetch historical data to check it."
MATCHING_NOT_CHECKED_NOTE = "Marinade matching not checked yet: fetch historical data to check it."
_SELF_STAKE = ("Native", BOND_PROVIDER)   # Marinade counts these as self-stake; native only in part


def _report(name, coverage, lamports, **extra):
    return dict(provider=name, exposure=lamports, direct_active=lamports, pool_total=None, matching_target=0,
                matching_active=0, coverage=coverage, confidence=coverage, wallets=[], issues=[], allocation=None,
                **extra)


def bond_period(root, vote, epochs):
    """{epoch: (coverage, lamports)}. Until a complete auction index was read the bond is not checked and counts
    as zero, so an operator who never reached Marinade gets no partial months; after that, its saved results apply."""
    if not practical_marinade.auctions_checked(root, vote):
        return {int(e): (NOT_CHECKED, 0) for e in epochs}
    return practical_marinade.bond_lamports(root, vote, epochs)


def bond_report(records, epoch_bond):
    """The bond as a provider. A saved record for the validator wins over Marinade's published figure."""
    record = next((r for r in records if (r["provider"], r["wallet"]) == (BOND_PROVIDER, BOND_WALLET)), None)
    if record is None:
        coverage, lamports = epoch_bond
        report = _report(BOND_PROVIDER, coverage, lamports, source=practical_marinade.SOURCE)
        return dict(report, note=NOT_CHECKED_NOTE) if coverage == NOT_CHECKED else report
    return dict(_report(BOND_PROVIDER, record["coverage"], record["direct_active"], source="saved record"),
                exposure=record["exposure"])


def lst_period(root, profile, history):
    """None when no pool is saved. Otherwise the estimates by epoch, read only with gap estimates on."""
    if not practical_lst.pools(root, profile["vote"]):
        return None
    return practical_lst.lst_estimates(root, profile, history) if profile.get("estimate_stake_gaps") else {}


def lst_inputs(estimates_epoch):
    """(pool total, traced wallets) for ``provider_report``.

    With the pools' stake on this validator unknown, no wallet figure is used: with several pools a
    wallet's figure then covers only the pools whose stake is known, so the provider stays open."""
    if not estimates_epoch or estimates_epoch["pool_total"] is None:
        return None, {}
    return estimates_epoch["pool_total"], dict(estimates_epoch["wallets"])


def lst_report(records, stake, start, end, period, epoch):
    """The LST provider: confirmed absent without a saved pool, else registered wallets as for other pools."""
    from .practical_multi_stake import provider_report
    if period is None and not any(r["provider"] == LST_PROVIDER for r in records):
        return dict(_report(LST_PROVIDER, "confirmed absent", 0), pool_total=0, pool_coverage="confirmed absent",
                    rate_basis=None)
    estimates = (period or {}).get(epoch)
    total, traced = lst_inputs(estimates)
    pools = dict(stake["pools"], **({LST_PROVIDER: total} if total is not None else {}))
    result = provider_report(LST_PROVIDER, records, dict(stake, pools=pools), start, end, traced=traced)
    if estimates:
        result.update(rate_basis=estimates["rate_basis"], pool_coverage=estimates["pool_coverage"])
    return result


def extra_reports(records, stake, start, end, bond, period, epoch):
    return {BOND_PROVIDER: bond_report(records, bond), LST_PROVIDER: lst_report(records, stake, start, end, period, epoch)}


def _native_outside(root, vote, epoch, native):
    """The part of the removed native stake that Marinade's self-stake does not hold, in lamports.

    Marinade counts its bond plus some of the operator's stake accounts as self-stake, so native stake beyond
    selfStakeSol - bondBalanceSol in the epoch's auction is outside stake. None when that is unknown."""
    if not native:
        return native
    found = practical_marinade.auction(root, vote, int(epoch))
    if found is None:
        return None
    if not found["present"]:
        return native
    self_stake, bond = (found["validator"].get(k) for k in ("selfStakeSol", "bondBalanceSol"))
    if self_stake is None:
        return None
    held = practical_marinade.sol_lamports(self_stake) - practical_marinade.sol_lamports(bond or 0)
    return max(0, native - max(0, held))


def marinade_matching(root, profile, stake, epoch, *, covered_only=True):
    """Set ``stake["marinade"]`` and return the Marinade Stake Matching that depends on the operator, or None.

    R is the selected direct stake and pool matching of every provider except native stake and the bond, plus
    the selected native stake beyond what Marinade's self-stake already holds.
    D is this epoch's SFDP dependent active matching when SFDP is selected, else 0. An unknown D counts as 0
    under ``covered_only`` (a lower bound: a larger D only raises the matching) and is unknown otherwise.
    Before a complete auction index was read for the vote the matching is not checked: 0, with a note. With gap
    estimates off, an epoch where Marinade matched stake to the validator is left unknown, with a note; elsewhere
    it is 0. An unknown input never takes the nothing-removed shortcut: the auction decides."""
    selection = stake["selection"]
    fields = [f for f, on in (("direct_active", selection["direct"]), ("matching_active", selection["pool_matching"]))
              if on]
    amounts = [stake["providers"][p][f] for p in selection["providers"] if p not in _SELF_STAKE for f in fields]
    if "Native" in selection["providers"] and selection["direct"]:
        amounts.append(_native_outside(root, profile["vote"], epoch, stake["providers"]["Native"]["direct_active"]))
    if covered_only:
        outside = sum(v for v in amounts if v is not None)
    else:
        outside = None if None in amounts else sum(amounts)
    sfdp_on = selection["sfdp"] and selection["providers"] and (selection["direct"] or selection["pool_matching"])
    foundation = stake["sfdp"]["dependent_active_lamports"] if sfdp_on else 0
    unknown = None in amounts or foundation is None
    if foundation is None and covered_only:
        foundation = 0
    if outside == 0 and foundation == 0 and not unknown:
        # Nothing removed, so nothing depends on the operator. With an input unknown, the auction decides.
        result = dict(lamports=0, estimated=True, issues=[], auction=None)
    elif not practical_marinade.auctions_checked(root, profile["vote"]):
        result = dict(lamports=0, estimated=True, issues=[], auction=None, note=MATCHING_NOT_CHECKED_NOTE)
    else:
        # Always modelled and labelled as an estimate, like SFDP matching, whatever the gap-estimates option.
        result = practical_marinade.dependent_matching(root, profile["vote"], epoch, outside, foundation)
    stake["marinade"] = dict(result, outside_lamports=outside, foundation_lamports=foundation)
    return result["lamports"]
