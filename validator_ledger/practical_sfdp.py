"""Historical SFDP matching under a fixed eligibility and residual assumption."""
import json
from datetime import datetime, timezone
from fractions import Fraction

from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .investments import integer
from .practical_stake_sources import folder, freeze, jpool_composition, read_capture
from .amounts import require


SOL = 1_000_000_000
# The Foundation's case study dates the revised strategy to epoch 578.
SCHEDULE = ((578, 100), (865, 90), (872, 80), (879, 70), (886, 60), (893, 50))
# Nov 6 overlaps epochs 1078 and 1079. This gates evidence, not effective policy.
TRANSITION_REVIEW = 1078
# Typical wait between a matching change and active stake. The Foundation describes two to three epochs.
ESTIMATE_LAG = 2
AMOUNTS = ("eligible_external_lamports", "foundation_active_lamports",
           "residual_active_lamports", "residual_target_lamports")


def _validated(row, epoch):
    require(isinstance(row, dict) and integer(row.get("epoch")) == epoch, "SFDP epoch mismatch")
    eligibility = row.get("eligibility", "unknown")
    policy = row.get("policy", "unknown")
    require(eligibility in ("eligible", "ineligible", "unknown"), "Invalid SFDP matching eligibility")
    require(policy in ("matching", "total", "unknown"), "Select a matching-only, total or unknown SFDP cap")
    require(policy != "total" or epoch >= TRANSITION_REVIEW,
            "The historical published schedule caps matching alone")
    evidence = row.get("evidence")
    require(isinstance(evidence, str) and evidence.strip(), "Supply the historical SFDP evidence or assumption")
    policy_evidence = row.get("policy_evidence", "")
    require(isinstance(policy_evidence, str), "Invalid SFDP policy evidence")
    clean = dict(epoch=epoch, eligibility=eligibility, policy=policy,
                 evidence=evidence.strip(), policy_evidence=policy_evidence.strip())
    use_jpool = row.get("use_jpool_composition", False)
    require(type(use_jpool) is bool, "Declare use of the historical JPool stake grouping")
    clean["use_jpool_composition"] = use_jpool
    for key in AMOUNTS:
        if row.get(key) is not None:
            clean[key] = integer(row[key])
    total, residual = clean.get("foundation_active_lamports"), clean.get("residual_active_lamports")
    require(total is None or residual is None or residual <= total, "Residual exceeds active SFDP stake")
    if row.get("active_target_epoch") is not None:
        prior = integer(row["active_target_epoch"])
        require(prior < epoch, "SFDP activation needs an earlier allocation epoch")
        clean["active_target_epoch"] = prior
    return clean


def save_sfdp(root, vote, row):
    """Keep immutable dated manual revisions and replace the selected revision atomically."""
    clean = _validated(row, integer(row.get("epoch")))
    revision = dict(vote=vote, saved_utc=datetime.now(timezone.utc).isoformat(), inputs=clean)
    body = json.dumps(revision, sort_keys=True).encode()
    pin = freeze(folder(root, vote, "sfdp-revisions"), body, {})["sha256"]
    save_json(child(folder(root, vote, "sfdp"), f"{clean['epoch']}.json"), {"revision": pin})
    return dict(clean, revision=pin, saved_utc=revision["saved_utc"])


def estimated_sfdp(root, vote, epoch, validator_active_lamports):
    """Default inputs from the saved JPool breakdown when no manual input exists for the epoch."""
    row = dict(epoch=epoch, eligibility="eligible", policy="matching", residual_active_lamports=0,
               evidence="Estimated from the saved JPool breakdown", estimated=True,
               policy_evidence="Assumed matching cap plus residual, as the program page illustrates"
               if epoch >= TRANSITION_REVIEW else "")
    if epoch - ESTIMATE_LAG >= SCHEDULE[0][0]:
        row["active_target_epoch"] = epoch - ESTIMATE_LAG
    _use_composition(row, root, vote, epoch, validator_active_lamports, tolerant=True)
    if row.get("composition_issue"):
        return dict(epoch=epoch, eligibility="unknown", policy="unknown", evidence=row["evidence"], estimated=True,
                    composition_issue=row["composition_issue"])
    if row["foundation_active_lamports"] == 0:
        row["eligibility"] = "unknown"
    row["validator_active_lamports"] = integer(validator_active_lamports)
    return row


def read_sfdp(root, vote, epoch, *, validator_active_lamports=None, estimate=False):
    path = child(folder(root, vote, "sfdp"), f"{integer(epoch)}.json")
    if not path.exists():
        return estimated_sfdp(root, vote, integer(epoch), validator_active_lamports) if estimate else {}
    pin = json.loads(path.read_bytes())["revision"]
    revision = json.loads(checked_blob(folder(root, vote, "sfdp-revisions"), None, pin))
    require(revision["vote"] == vote, "Historical SFDP input belongs to a different vote")
    row = dict(_validated(revision["inputs"], epoch), revision=pin, saved_utc=revision["saved_utc"])
    if row["use_jpool_composition"]:
        row["manual_amounts"] = {field: row[field] for field in AMOUNTS if field in row}
        _use_composition(row, root, vote, epoch, validator_active_lamports)
    if validator_active_lamports is not None:
        row["validator_active_lamports"] = integer(validator_active_lamports)
    return row


def _use_composition(row, root, vote, epoch, total, *, tolerant=False):
    """Only compare active source buckets after validating their scope and denominator.

    JPool lists only tagged stake, so real breakdowns sum to less than the validator total. An estimate
    therefore accepts any breakdown that does not exceed the total by more than 1 SOL or 0.01%, counts
    the untagged remainder as eligible outside stake, and reads a missing Foundation group as zero."""
    if total is None:
        row["composition_issue"] = "Active validator denominator required to reconcile JPool stake groups"
        return
    integer(total)
    try:
        bundle, read = read_capture(root, vote, epoch)
        source = bundle["sources"]["jpool"]
        row["composition_evidence"] = source
        groups = jpool_composition(read("jpool"), vote, epoch)
        foundation = groups.get("SFDP", 0) if tolerant else groups["SFDP"]
    except (ValueError, KeyError, TypeError, OSError):
        row["composition_issue"] = ("No JPool stake breakdown saved for this epoch, use Fetch new data" if tolerant
                                    else "Historical JPool SFDP group missing or unverifiable")
        return
    grouped = sum(groups.values())
    if tolerant and grouped > total + max(SOL, total // 10_000):
        row["composition_issue"] = "JPool’s stake breakdown exceeds the validator’s active stake"
        return
    if not tolerant and grouped != total:
        row["composition_issue"] = "JPool group totals do not reconcile to historical validator active stake"
        return
    foundation = min(foundation, total)
    candidate = dict(foundation_active_lamports=foundation, eligible_external_lamports=total - foundation)
    if (any(row.get(key, amount) != amount for key, amount in candidate.items())
            or row.get("residual_active_lamports", 0) > foundation):
        row["composition_issue"] = "Manual SFDP inputs conflict with the reconciled JPool composition"
        return
    row.update(candidate, composition_basis="reconciled JPool grouped stake, assumed eligible outside SFDP",
               composition_total_lamports=total)


def _targets(result):
    issues = result["issues"]
    epoch = result["epoch"]
    eligibility, policy = result["eligibility"], result["policy"]
    if eligibility == "ineligible":
        result.update(original_target_lamports=0, adjusted_target_lamports=0, dependent_target_lamports=0)
        return
    if epoch < SCHEDULE[0][0]:
        issues.append("The published SFDP matching schedule does not cover this epoch")
        return
    if eligibility != "eligible":
        issues.append("Historical validator SFDP matching eligibility is unknown")
        return
    if policy == "unknown" or (epoch >= TRANSITION_REVIEW and not result.get("policy_evidence")):
        issues.append("Effective SFDP cap and transition status require historical policy evidence for this vote")
        return
    ratio = next(percent for start, percent in reversed(SCHEDULE) if start <= epoch)
    cap = ratio * 1_000 * SOL
    result.update(matching_ratio_percent=ratio, published_cap_lamports=cap)
    if policy == "total":
        residual = result.get("residual_target_lamports")
        if residual is None or residual > cap:
            issues.append("A total SFDP cap needs a supported residual target within the cap")
            return
        cap -= residual
    result["matching_cap_lamports"] = cap
    external, removed = result.get("eligible_external_lamports"), result["removed_lamports"]
    if external is None:
        issues.append("Historical eligible non-SFDP stake is unknown")
        return
    original = min(cap, external * ratio // 100)
    result["original_target_lamports"] = original
    if removed is None or removed > external:
        issues.append("Selected non-SFDP tranches are missing or exceed the eligible external stake")
        return
    remaining = external - removed
    adjusted = min(cap, remaining * ratio // 100)
    result.update(remaining_eligible_lamports=remaining, adjusted_target_lamports=adjusted,
                  dependent_target_lamports=original - adjusted)


def _active(result, prior):
    total, residual = result.get("foundation_active_lamports"), result.get("residual_active_lamports")
    matching = total - residual if total is not None and residual is not None else None
    if total == 0:
        matching = 0
    result["matching_active_lamports"] = matching
    if matching == 0:
        result.update(dependent_active_lamports=0, active_basis="zero matching capacity in the supplied active stake")
        return
    source_epoch = result.get("active_target_epoch")
    if source_epoch is None:
        result["issues"].append("Active SFDP dependency unresolved; targets may activate several epochs later")
        return
    if matching is None:
        result["issues"].append("The SFDP activation estimate needs observed Foundation and residual active stake")
        return
    if not prior or prior.get("epoch") != source_epoch or prior.get("dependent_target_lamports") is None:
        result["issues"].append("Earlier SFDP target for the selected tranches is unavailable")
        return
    original, marginal = prior["original_target_lamports"], prior["dependent_target_lamports"]
    if not original and matching:
        result["issues"].append("Active matching cannot be allocated to an earlier zero matching target")
        return
    # Allocate only the matching portion consistent with the identified target.
    amount = round(Fraction(min(matching, original) * marginal, original))
    result.update(dependent_active_lamports=amount,
                  active_basis=f"modeled proportional activation of epoch {source_epoch} matching target",
                  activation_target_lamports=original, activation_marginal_lamports=marginal,
                  activation_evidence=prior.get("evidence"), activation_policy_evidence=prior.get("policy_evidence"))


def calculate_sfdp(epoch, row, removed_lamports, *, active_target=None):
    """Remove disjoint eligible stake. Pass a prior target recalculated for this selection."""
    integer(epoch)
    if removed_lamports is not None:
        integer(removed_lamports)
    data = _validated(row, epoch) if row else dict(epoch=epoch, eligibility="unknown", policy="unknown")
    result = dict(data, removed_lamports=removed_lamports, original_target_lamports=None,
                  adjusted_target_lamports=None, dependent_target_lamports=None, dependent_active_lamports=None,
                  matching_ratio_percent=None, published_cap_lamports=None, matching_cap_lamports=None,
                  active_basis="unavailable", issues=[])
    for key in ("revision", "saved_utc", "composition_evidence", "composition_basis", "composition_total_lamports", "estimated"):
        if row and key in row:
            result[key] = row[key]
    if row and row.get("composition_issue"):
        result["issues"].append(row["composition_issue"])
    total = row.get("validator_active_lamports") if row else None
    if total is not None:
        integer(total)
        # A known subtotal already exceeding the denominator is a conflict even when
        # the other component is unknown. A residual is itself a Foundation lower bound.
        external = result.get("eligible_external_lamports", 0)
        foundation = result.get("foundation_active_lamports", result.get("residual_active_lamports", 0))
        if external + foundation > total:
            result["issues"].append("Historical eligible outside and Foundation active stake exceed the validator total")
            result["matching_active_lamports"] = None
            return result
    _targets(result)
    _active(result, active_target)
    return result
