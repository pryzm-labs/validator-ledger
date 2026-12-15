"""Read-only, whole-epoch public sources. Wallet selection happens entirely locally."""
import csv
import hashlib
import io
import json
import re
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from . import practical_jpool as jpool
from .capture import _NoRedirect
from .claims import public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child, private_root, screen_evidence, _publish_blob
from .investments import integer, leaders, unique
from .amounts import day, require
from .stake_sources import decode, one

RAW = "https://raw.githubusercontent.com/SolanaVault/"
REPOSITORY = "https://api.github.com/repos/SolanaVault/stakebot-data/"
PINS = {"stake-m00-20261202-v2": "e95d00b891f0743601925aa545a8afc7b30a1bbdd919171665e74b45b87b44aa",
        "stake-independent-m00-20261202": "0081a7a546f77e37862b7a30c343268225532fba13a99b9d62071232f8608269"}


class VoteMissing(ValueError):
    """The snapshot exists, but does not publish a target record for this vote."""


PARSE_ERRORS = (ValueError, KeyError, TypeError, IndexError, ArithmeticError, UnicodeError, csv.Error)


def folder(root, vote, section):
    parent = private_root(Path(root))
    for name in ("practical-stake", public_key(vote), section):
        parent = child(parent, name)
        parent.mkdir(mode=0o700, exist_ok=True)
    return parent


def pool_name(name):
    require(isinstance(name, str) and re.fullmatch(r"[\w -]{1,60}", name) and name.strip(), "Invalid pool name")
    name = " ".join(name.lower().split())
    return {"vault": "Vault", "vault_pool": "Vault", "the vault": "Vault", "jpool": "JPool",
            "jito": "Jito", "sfdp": "SFDP", "foundation": "SFDP", "definity": "Definity",
            "blazestake": "SolBlaze", "solblaze": "SolBlaze"}.get(name, name)


def freeze(raw, body, record):
    screen_evidence(body)
    digest = hashlib.sha256(body).hexdigest()
    if record.get("sha256") and (digest != record["sha256"] or len(body) != record["bytes"]):
        raise ValueError("Historical stake evidence failed digest verification")
    _publish_blob(child(raw, digest), body)
    return dict(record, bytes=len(body), sha256=digest)


def _read(url):
    request = Request(url, headers={"User-Agent": "Validator-Ledger-public-history/1"})
    try:
        response = build_opener(_NoRedirect).open(request, timeout=20)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.read(24_000_001)


def _get(raw, bundle, key, url):
    record = dict(url=url, method="GET", utc=datetime.now(timezone.utc).isoformat(), http=None)
    try:
        status, body = jpool.public_requests.read(url, _read) if key == "jpool" else _read(url)
        record["http"] = status
        require(len(body) <= 24_000_000, "Stake response exceeds size limit")
        if key == "jpool":
            if jpool.challenged(body):
                record["deferred"] = jpool.CHALLENGE
            elif status == 429:
                record["deferred"] = jpool.RATE_LIMIT
        record = freeze(raw, body, record)
        if status == 200 and "deferred" not in record:
            bundle["sources"][key] = record
            return body
    except jpool.Deferred as exc:
        record["deferred"] = str(exc)
    except (OSError, HTTPException, ValueError):
        pass
    bundle["failures"][key] = record
    bundle["issues"].append(key + " historical capture unavailable")
    return None


def vault_index(root, vote):
    """Resolve the latest run per epoch from one revision of the public Vault repository."""
    raw = folder(root, vote, "raw")
    evidence = dict(sources={}, failures={}, issues=[])
    runs = {}
    revision = None
    ref = _get(raw, evidence, "vault_ref", REPOSITORY + "git/ref/heads/main")
    if ref is not None:
        try:
            revision = json.loads(ref)["object"]["sha"]
            require(re.fullmatch(r"[a-f0-9]{40}", revision), "Invalid Vault repository revision")
            tree = _get(raw, evidence, "vault_tree", REPOSITORY + f"git/trees/{revision}?recursive=1")
            if tree is not None:
                listing = json.loads(tree)
                require(listing["truncated"] is False, "Incomplete Vault repository index")
                for entry in listing["tree"]:
                    match = re.fullmatch(r"([0-9]+)/bot-stats-([0-9]+)\.json", entry["path"])
                    if entry["type"] == "blob" and match:
                        epoch, offset = map(int, match.groups())
                        if offset < 432000:
                            runs[epoch] = max(offset, runs.get(epoch, 0))
        except (ValueError, KeyError, TypeError):
            runs.clear()
            evidence["index_coverage"] = "unsupported_schema"
            evidence["issues"].append("Vault repository index could not be verified")
    return revision, runs, evidence


def _capture_jpool_composition(raw, bundle, vote, epoch):
    body = _get(raw, bundle, "jpool", f"https://api.jpool.one/delegation?vote={vote}&epoch={epoch}")
    if body is None:
        missing = bundle["failures"]["jpool"]["http"] in (404, 410)
        bundle["source_coverage"]["jpool"] = "missing_history" if missing else "retrieval_failed"
        return
    try:
        jpool_composition(body, vote, epoch)
    except PARSE_ERRORS:
        bundle["rejected_sources"]["jpool"] = bundle["sources"].pop("jpool")
        bundle["source_coverage"]["jpool"] = "unsupported_schema"
        bundle["issues"].append("jpool did not supply a usable historical observation")
    else:
        bundle["source_coverage"]["jpool"] = "observed"


def jpool_composition_needs_retry(root, vote, bundle):
    if "jpool" in bundle.get("sources", {}):
        return False
    attempt = bundle.get("failures", {}).get("jpool") or bundle.get("rejected_sources", {}).get("jpool", {})
    if attempt.get("deferred") or attempt.get("http") == 429:
        return True
    return (attempt.get("http") in (200, 403) and "sha256" in attempt
            and jpool.challenged(checked_blob(folder(root, vote, "raw"), None, attempt["sha256"])))


def retry_jpool_composition(root, vote, epoch, bundle):
    """Retry a deferred JPool request without downloading the saved Vault inputs again."""
    bundle["previous_manifest"] = bundle.pop("manifest")
    bundle.setdefault("failures", {}).pop("jpool", None)
    bundle.setdefault("rejected_sources", {}).pop("jpool", None)
    bundle["issues"] = [issue for issue in bundle["issues"] if issue not in (
        "jpool historical capture unavailable", "jpool did not supply a usable historical observation")]
    _capture_jpool_composition(folder(root, vote, "raw"), bundle, vote, epoch)
    failure = bundle["failures"].get("jpool", {})
    if failure.get("deferred") and failure["http"] is None:
        return {"issues": bundle["issues"]}
    return publish_bundle(root, vote, bundle)


def capture_vault(root, vote, epoch, day_utc, *, start_day=None, index=None, on_progress=None):
    """Archive the final available run, inclusive holdings and independent pool groupings."""
    integer(epoch)
    last = day(day_utc)
    first = day(start_day) if start_day is not None else last
    require(first <= last, "Vault holdings dates are reversed")
    raw = folder(root, vote, "raw")
    revision, runs, evidence = vault_index(root, vote) if index is None else index
    bundle = dict(epoch=epoch, day=None, requested_day=day_utc, vote=vote, sources=dict(evidence["sources"]),
                  failures=dict(evidence["failures"]), issues=list(evidence["issues"]), source_coverage={},
                  rejected_sources={})

    def get(key, url, activity):
        if on_progress:
            on_progress(activity)
        return _get(raw, bundle, key, url)

    def usable(key, body, parser, *args):
        if body is None:
            missing = bundle["failures"].get(key, {}).get("http") in (404, 410)
            bundle["source_coverage"][key] = "missing_history" if missing else "retrieval_failed"
            return False
        try:
            parser(body, *args)
        except PARSE_ERRORS as exc:
            bundle["source_coverage"][key] = "missing_history" if isinstance(exc, VoteMissing) else "unsupported_schema"
            bundle["rejected_sources"][key] = bundle["sources"].pop(key)
            bundle["issues"].append(f"{key} did not supply a usable historical observation")
            return False
        bundle["source_coverage"][key] = "observed"
        return True

    if epoch in runs:
        offset = runs[epoch]
        body = get("bot", f"{RAW}stakebot-data/{revision}/{epoch}/bot-stats-{offset}.json", "Reading Vault stake directions")
        if usable("bot", body, bot_observation, vote):
            bundle["offset"] = offset
    else:
        bundle["source_coverage"]["bot"] = evidence.get("index_coverage", "retrieval_failed" if evidence["failures"] else "missing_history")
        if bundle["source_coverage"]["bot"] == "missing_history":
            bundle["issues"].append("Vault index has no published allocation snapshot for this epoch")
    for delta in range((last - first).days + 1):
        selected_day = (last - timedelta(days=delta)).isoformat()
        key = f"holdings-{selected_day}" if delta else "holdings"
        body = get(key, f"{RAW}holdings-data/main/{selected_day}/vSOL-holdings.csv", "Reading Vault vSOL holdings")
        if usable(key, body, holdings_balances):
            bundle["day"] = selected_day
            if delta:
                bundle["sources"]["holdings"] = bundle["sources"].pop(key)
                bundle["source_coverage"]["holdings"] = "observed"
            break
        if bundle["source_coverage"][key] != "missing_history":
            bundle["source_coverage"]["holdings"] = bundle["source_coverage"][key]
            break
    if on_progress:
        on_progress("Checking JPool delegation")
    _capture_jpool_composition(raw, bundle, vote, epoch)

    previous, read = read_capture(root, vote, epoch)
    old_sources = previous.get("sources", {})
    if previous:
        bundle["previous_manifest"] = previous["manifest"]
    for key in ("bot", "holdings", "jpool", "stakemap", "direction"):
        if key in old_sources and key not in bundle["sources"]:
            if key == "holdings" and (not previous.get("day") or not first <= day(previous["day"]) <= last):
                continue
            try:
                if key == "bot":
                    bot_observation(read(key), vote)
                elif key == "holdings":
                    holdings_balances(read(key))
                elif key == "jpool":
                    jpool_composition(read(key), vote, epoch)
            except (*PARSE_ERRORS, OSError):
                continue
            bundle["sources"][key] = old_sources[key]
            bundle["source_coverage"][key] = "observed"
            if key == "bot":
                bundle["offset"] = previous["offset"]
            elif key == "holdings":
                bundle["day"] = previous["day"]
    return publish_bundle(root, vote, bundle)


def publish_bundle(root, vote, bundle):
    # Keep every selected envelope as well as a mutable, atomically replaced selection.
    manifest = json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
    record = freeze(folder(root, vote, "raw"), manifest, {})
    save_json(child(folder(root, vote, "captures"), str(integer(bundle["epoch"])) + ".json"),
              {"manifest": record["sha256"]})
    return dict(manifest=record["sha256"], issues=bundle["issues"], sources=list(bundle["sources"]))


def import_public_epoch(root, vote, epoch, archive):
    """Replay the pinned public snapshots for any vote in epoch 820 or 1102."""
    require(epoch in (820, 1102), "The pinned public replay covers epochs 820 and 1102")
    raw = folder(root, vote, "raw")
    offset = 396577 if epoch == 820 else 401417
    bundle = dict(vote=vote, epoch=epoch, offset=offset, day="2025-07-20" if epoch == 820 else None,
                  sources={}, issues=[])
    keys = [("bot", f"bot{epoch}"), ("stakemap", f"snap{epoch}")]
    if epoch == 820:
        keys.extend([("holdings", "holdings"), ("direction", "direction")])
    for name, pin in PINS.items():
        directory = Path(archive) / name
        manifest = checked_blob(raw, directory / "manifest.json", pin)
        records = json.loads(manifest)
        for label, key in keys:
            if key in records:
                record = records[key]
                require(record["http"] == 200, "Public archive contains an unsuccessful retrieval")
                bundle["sources"][label] = freeze(raw, (directory / (key + ".body")).read_bytes(), record)
    require(set(bundle["sources"]) == {k for k, _ in keys}, "Public archive is incomplete")
    return publish_bundle(root, vote, bundle)


def read_capture(root, vote, epoch):
    path = child(folder(root, vote, "captures"), str(integer(epoch)) + ".json")
    if not path.exists():
        return {}, lambda key: None
    raw = folder(root, vote, "raw")
    pin = json.loads(path.read_bytes())["manifest"]
    bundle = json.loads(checked_blob(raw, None, pin))
    require((bundle["vote"], bundle["epoch"]) == (vote, epoch), "Stake capture selection mismatch")
    bundle["manifest"] = pin

    def read(key):
        return checked_blob(raw, None, bundle["sources"][key]["sha256"])
    return bundle, read


def bot_observation(body, vote):
    data = decode(body)
    require(isinstance(data["validatorTargets"], list) and isinstance(data["directedStakeTargets"], list),
            "Unsupported Vault bot target lists")
    targets = unique(data["validatorTargets"], "votePubkey")
    if vote not in targets:
        raise VoteMissing("The historical bot has no record for this vote")
    target = targets[vote]
    configured = bot_units(target["targetStake"]["directed"])
    vote_directions = unique(data["directedStakeTargets"], "votePubkey").get(vote)
    require(vote_directions is not None or not configured, "No wallet list for a positive directed target")
    raw_amounts = unique(vote_directions["wallets"], "adress") if vote_directions else {}
    amounts = {public_key(key): Fraction(row["amount"]) for key, row in raw_amounts.items()}
    total = sum(amounts.values(), Fraction(0))
    require(all(v >= 0 for v in amounts.values()) and
            abs(total - Fraction(vote_directions["sum"] if vote_directions else 0)) < 1 and
            abs(total - configured) <= 1, "Bot wallet directions disagree with vote target")
    # Wallet-wide balances cannot be assigned twice if a later schema permits split directions.
    elsewhere = {w["adress"] for row in data["directedStakeTargets"] if row["votePubkey"] != vote
                 for w in row["wallets"] if Fraction(w["amount"]) > 0}
    return dict(amounts=amounts, total=total, targets=targets, split_wallets=elsewhere.intersection(amounts),
                total_target=bot_units(target["targetTotalStake"]),
                vault_active=bot_units(target["existingActiveStake"]))


def bot_units(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return integer(value)


def historical_rank(targets, vote, removed):
    # Require the complete period cohort to reproduce this rule and the observed recipients.
    require(all(type(r.get("onAllowList")) is bool and type(r.get("meetsDelegationCriteria")) is bool
                for r in targets.values()), "Historical fixed leaders eligibility flags unavailable")
    cohort = []
    for key, row in targets.items():
        eligible = row["onAllowList"] and row["meetsDelegationCriteria"]
        award = bot_units(row["targetStake"]["bucketDirectedStake"])
        require(eligible or not award, "Observed award to an ineligible vote")
        if eligible:
            cohort.append(dict(vote=key, directed=bot_units(row["targetStake"]["directed"]), award=award))
    if not (targets[vote]["onAllowList"] and targets[vote]["meetsDelegationCriteria"]):
        require(bool(cohort), "Historical leaders cohort unavailable")
        leaders(cohort, cohort[0]["vote"], 0, 100)
        return dict(bonus_target=0, dependent_target=0, rule="Ineligible under the observed historical flags")
    result = leaders(cohort, vote, removed, 100)
    result["rule"] = "100 equal awards reproduced from the historical allow-listed, eligible cohort"
    result["eligible_count"] = len(cohort)
    result["qualifying_places"] = 100
    return result


def holdings_balances(body):
    rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    require(rows.fieldnames and {"wallet", "balance"}.issubset(rows.fieldnames), "Unsupported vSOL holdings format")
    result = {key: Fraction(row["balance"]) for key, row in unique(rows, "wallet").items()}
    require(all(v >= 0 for v in result.values()), "Negative eligible vSOL balance")
    return result


def stakemap_observation(body, vote, epoch):
    data = decode(body)
    require(data["metadata"]["epoch"] == epoch and data["metadata"]["cluster_name"] == "mainnet-beta",
            "StakeMap observation belongs to another epoch or network")
    row = one(r for r in data["validators"] if r["info"]["vote_pubkey"] == vote)
    pools = [r for r in row["aggregations"]["by_pool"] if r["name"] == "VAULT_POOL"]
    vault = one(pools) if pools else {}
    return dict(validator_active=integer(row["totals"]["total_active_lamports"]),
                **{k: integer(vault[k]) if vault.get(k) is not None else None
                   for k in ("active_lamports", "activating_lamports", "deactivating_lamports")})


def jpool_composition(body, vote, epoch):
    data = decode(body)
    require(isinstance(data, list), "Unsupported JPool historical stake format")
    result = {}
    for row in data:
        require((row["vote_account"], row["epoch"]) == (vote, epoch), "JPool vote or epoch mismatch")
        name = pool_name(row["stake_type"])
        require(name not in result, "Overlapping JPool group")
        result[name] = integer(row["stake_amount"])
    return result
