"""Kamino's cumulative obligation P&L, scoped to one selected position and pricing basis."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPException
from urllib.parse import urlencode

from .allocation import month_start, next_month, utc
from .claims import public_key
from .dashboard_profile import save_json
from .evidence import checked_blob, child
from .practical_pool_sources import _read
from .practical_stake_sources import folder, freeze
from .amounts import require
from .stake_sources import WSOL, decode

BASE = "https://api.kamino.finance/v2/kamino-market/"
PROVIDER_MINTS = {
    "Vault": "vSoLxydx6akxyMD9XEcPvGYNGq6Nn66oqVb3UkGkei7",
    "JPool": "7Q2afV64in6N6SeZsAAB81TJzwDoD6zpqmHkzi9Dcavn",
    "SolBlaze": "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1",
    "Definity": "DEF1NXSZ8Th9n28hYBayrFtx9bj1EwwTiy3mhHEB9oyA",
}
BAD_DATA = (TypeError, KeyError, ValueError, ArithmeticError, OverflowError, AttributeError)


def _identity(position, use_stake_rate):
    require(type(use_stake_rate) is bool, "Choose an explicit Kamino pricing basis")
    identity = {key: public_key(position[key]) for key in ("market", "obligation", "wallet")}
    require(position["provider"] in PROVIDER_MINTS, "Choose a supported directed LST")
    return dict(identity, provider=position["provider"], use_stake_rate=use_stake_rate)


def _filename(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest() + ".json"


def _number(value):
    require(type(value) in (str, Decimal, int), "Invalid Kamino decimal quantity")
    result = Decimal(value)
    require(result.is_finite() and (result.is_zero() or -100 <= result.adjusted() <= 100),
            "Unsupported Kamino decimal quantity")
    return str(result)


def _amounts(data, prefix):
    return {f"{prefix}_{unit}": _number(data[unit]) for unit in ("sol", "usd")}


def _accounting(data):
    version, status = data["accountingVersion"], data["status"]
    require(type(version) is int and status in ("complete", "partial", "unavailable"), "Unknown accounting metadata")
    reasons = data["reasons"]
    require(isinstance(reasons, list) and all(isinstance(s, str) for s in reasons), "Invalid accounting reasons")
    truncated = data.get("truncatedHistory")
    require(truncated is None or type(truncated) is bool, "Invalid truncation indicator")
    return dict(accounting_version=version, status=status, reasons=reasons, truncated=truncated)


def _summary(data):
    amounts = _amounts(data, "pnl")
    if data.get("invested") is not None:
        amounts.update(_amounts(data["invested"], "invested"))
    return dict(**_accounting(data), **amounts)


def _iso(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sorted(rows):
    by_time = {}
    for row in rows:
        key = row["timestamp"]
        require(by_time.get(key, row) == row, "Conflicting obligation snapshots at one instant")
        by_time[key] = row
    return [by_time[key] for key in sorted(by_time)]


def _history(data, start, end):
    accounting = _accounting(data)
    require(type(accounting["truncated"]) is bool and isinstance(data["history"], list), "Incomplete P&L envelope")
    rows = []
    for item in data["history"]:
        require(type(item["timestamp"]) is int and isinstance(item["type"], str), "Invalid P&L event")
        when = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=item["timestamp"])
        require(start is None or start <= when < end, "P&L outside requested period")
        rows.append(dict(timestamp=_iso(when), event=item["type"], **_amounts(item["pnl"], "pnl"),
                         **_amounts(item["investment"], "invested"), **_amounts(item["positionValue"], "equity")))
    return dict(**accounting, history=_sorted(rows),
                current_totals=dict(**_amounts(data["totalPnl"], "pnl"), **_amounts(data["invested"], "invested")))


def _metrics(data, obligation, start, end):
    require(data["obligation"] == obligation and isinstance(data["history"], list), "Metrics obligation mismatch")
    rows = []
    for item in data["history"]:
        when = utc(item["timestamp"])
        require(start is None or start <= when <= end, "Metrics outside requested period")
        row = dict(timestamp=_iso(when), tag=item["tag"],
                   deposit_mints=sorted({public_key(x["mintAddress"]) for x in item["deposits"]}),
                   borrow_mints=sorted({public_key(x["mintAddress"]) for x in item["borrows"]}))
        for container, key, label in (
                ("refreshedStats", "userTotalDeposit", "gross_usd"), ("refreshedStats", "userTotalBorrow", "debt_usd"),
                ("refreshedStats", "netAccountValue", "equity_usd"), ("obligationSolValues", "collateralValueSol", "gross_sol"),
                ("obligationSolValues", "debtValueSol", "debt_sol"), ("obligationSolValues", "netValueSol", "equity_sol")):
            value = (item.get(container) or {}).get(key)
            row[label] = _number(value) if value is not None else None
        rows.append(row)
    return _sorted(rows)


def _read_attempt(raw, url):
    record = dict(url=url, method="GET", utc=_iso(datetime.now(timezone.utc)), http=None)
    try:
        status, body = _read(url)
    except (OSError, HTTPException):
        return dict(record, error="transport"), None
    except ValueError:
        return dict(record, error="invalid response"), None
    return freeze(raw, body, dict(record, http=status)), body


def capture_position(root, vote, position, start_month, end_month, use_stake_rate):
    identity = _identity(position, use_stake_rate)
    require((start_month is None) == (end_month is None), "Choose both reporting months or all available history")
    previous = read_position(root, vote, position, use_stake_rate)
    start = end = None
    dates = {}
    if start_month is None or previous and previous["start_month"] is None:
        start_month = end_month = None
    else:
        require(month_start(start_month) <= month_start(end_month), "Start month follows end month")
        if previous:
            start_month, end_month = min(start_month, previous["start_month"]), max(end_month, previous["end_month"])
        start = month_start(start_month) - timedelta(days=1)
        end = next_month(month_start(end_month)) + timedelta(days=1)
        dates = dict(start=_iso(start), end=_iso(end))
    rate = str(use_stake_rate).lower()
    result = dict(**identity, vote=public_key(vote), start_month=start_month, end_month=end_month, history=[], metrics=[], summary={},
                  status="unavailable", accounting_version=None, reasons=[], truncated=None, issues=[], sources={})
    raw = folder(root, vote, "raw")
    base = BASE + identity["market"] + "/obligations/" + identity["obligation"] + "/"
    routes = (("summary", "pnl", {"useStakeRate": rate}),
              ("history", "pnl/history", dict(useStakeRate=rate, **dates)),
              ("metrics", "metrics/history", dict(useStakeRateForObligation=rate, **dates)))
    parsed_history = False
    parsed_metrics = False
    for name, path, parameters in routes:
        url = base + path + "?" + urlencode(parameters)
        record, body = _read_attempt(raw, url)
        if name == "history" and (record.get("error") == "transport" or record["http"] in (502, 503, 504)):
            result["sources"]["history first attempt"] = record
            record, body = _read_attempt(raw, url)
        result["sources"][name] = record
        if record["http"] is None:
            result["issues"].append(name + " retrieval failed")
            continue
        if record["http"] != 200:
            result["issues"].append(f"{name} HTTP {record['http']}")
            continue
        try:
            data = decode(body)
            if name == "history":
                result.update(_history(data, start, end))
                parsed_history = True
            elif name == "summary":
                result["summary"] = _summary(data)
            else:
                result["metrics"] = _metrics(data, identity["obligation"], start, end)
                parsed_metrics = True
        except BAD_DATA:
            result["issues"].append(name + " response did not match the supported schema or range")
    # A collateral/debt pair also occurs in ordinary loans. Verify the Multiply tag
    # and underlying mints independently of the operator's position label.
    occupied = [row for row in result["metrics"] if row["deposit_mints"] or row["borrow_mints"]]
    mint = PROVIDER_MINTS[identity["provider"]]
    verified = bool(occupied) and any(row["deposit_mints"] == [mint] for row in occupied) and all(
        type(row["tag"]) is int and row["tag"] == 1
        and row["deposit_mints"] in ([], [mint]) and row["borrow_mints"] in ([], [WSOL]) for row in occupied)
    result["multiply_verified"] = verified
    result["provider_status"] = result["status"]
    if not verified:
        result["issues"].append("Dated metrics do not verify the selected LST Multiply product")
        result["status"] = "unavailable"
    if parsed_history and result["accounting_version"] != 2:
        result["issues"].append("Unsupported historical accounting version")
    if result["truncated"]:
        result["issues"].append("Kamino dropped historical transactions or marks")
    if not result["history"]:
        result["issues"].append("No dated P&L observations for this window")
    if not result["metrics"]:
        result["issues"].append("No dated obligation metrics for this window")
    result["coverage"] = f'{len(result["history"])} P&L observations, {len(result["metrics"])} metrics'
    retain_prior = bool(previous.get("history")) and (
        not parsed_history or (previous.get("multiply_verified") and not parsed_metrics))
    if retain_prior:
        result["issues"].append("Earlier historical selection retained after failed refresh")
    pin = freeze(raw, json.dumps(result, sort_keys=True, separators=(",", ":")).encode(), {})["sha256"]
    if not retain_prior:
        selection = child(folder(root, vote, "kamino-captures"), _filename(identity))
        save_json(selection, {"evidence": pin})
    return dict(result, evidence=pin)


def read_position(root, vote, position, use_stake_rate):
    identity = _identity(position, use_stake_rate)
    selection = child(folder(root, vote, "kamino-captures"), _filename(identity))
    if not selection.exists():
        return {}
    pin = json.loads(selection.read_bytes())["evidence"]
    raw = folder(root, vote, "raw")
    result = json.loads(checked_blob(raw, None, pin))
    require(result["vote"] == vote and all(result[key] == value for key, value in identity.items()), "Kamino position selection mismatch")
    for record in result["sources"].values():
        if "sha256" in record:
            checked_blob(raw, None, record["sha256"])
    return dict(result, evidence=pin)
