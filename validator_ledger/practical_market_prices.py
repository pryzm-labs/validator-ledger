"""Birdeye market history and immutable source responses in a local SQLite cache."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from dotenv import dotenv_values

from .allocation import month_start, months, next_month
from .capture import _NoRedirect
from .evidence import child, private_root, screen_evidence
from .practical_kamino_sources import PROVIDER_MINTS
from .stake_sources import WSOL

ASSETS = {"SOL": WSOL, "bSOL": PROVIDER_MINTS["SolBlaze"],
          "definSOL": PROVIDER_MINTS["Definity"], "vSOL": PROVIDER_MINTS["Vault"]}
SOURCE = "Birdeye"
TERMS = "https://birdeye.so/data-api/terms-of-service"
RIGHTS = "Operator-confirmed permission for local retention and report replay"
ORIGIN = "https://public-api.birdeye.so"
HOUR = 3600
STALE_AFTER = 6 * HOUR
CHUNK = 28 * 24 * HOUR
LIMIT = 2_000_000
HISTORY = "/defi/history_price"
CANDLES = "/defi/v3/ohlcv"
CHECKPOINT = "/defi/historical_price_unix"
ERRORS = (OSError, ValueError, TypeError, KeyError, ArithmeticError, HTTPException)


def credential():
    names = ("BIRDEYE_API_KEY", "BIRD_EYE_API_KEY")
    key = next((os.environ[n] for n in names if os.environ.get(n)), None)
    if key is None:
        parents = (Path(__file__).resolve().parents[1], Path.cwd(), *Path.cwd().parents)
        project = next((p for p in parents if (p / "validator_ledger/dashboard.py").is_file()
                        and (p / "pyproject.toml").is_file()), None)
        if project is None:
            return None
        path = child(project, ".env")
        values = dotenv_values(path, interpolate=False)
        key = next((values[n] for n in names if values.get(n)), None)
    if key and not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", key):
        raise ValueError("Invalid Birdeye API key configuration")
    return key


def _read(path, params, key):
    request = Request(ORIGIN + path + "?" + urlencode(params),
                      headers={"Accept": "application/json", "x-chain": "solana"})
    request.add_unredirected_header("X-API-KEY", key)
    opener = build_opener(ProxyHandler({}), _NoRedirect)
    try:
        for attempt in range(2):
            try:
                with opener.open(request, timeout=16) as response:
                    body = response.read(LIMIT + 1)
                if len(body) > LIMIT or key.encode() in body:
                    raise ValueError("Birdeye response withheld")
                screen_evidence(body)
                return body
            except HTTPError as exc:
                wait = exc.headers.get("Retry-After", "")
                status = exc.code
                exc.close()
                if attempt or status != 429 or (wait.isdecimal() and int(wait) > 30):
                    raise
                sleep(max(2, int(wait) if wait.isdecimal() else 2) + 1)
    finally:
        sleep(1.2)


def _database(root, *, write=False):
    path = child(private_root(Path(root)) if write else Path(root), "market-prices.sqlite")
    if not write:
        return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) if path.is_file() else None
    for suffix in ("-journal", "-wal", "-shm"):
        child(path.parent, path.name + suffix)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS price_capture (
            id TEXT PRIMARY KEY, endpoint TEXT NOT NULL, parameters TEXT NOT NULL,
            fetched_at TEXT NOT NULL, sha256 TEXT NOT NULL, response BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS price_point (
            mint TEXT NOT NULL, kind TEXT NOT NULL, timestamp INTEGER NOT NULL,
            value TEXT, observed_at INTEGER, capture TEXT NOT NULL REFERENCES price_capture(id),
            PRIMARY KEY (mint, kind, timestamp)
        );
    """)
    return db


def _capture(db, path, params, body):
    stamp = datetime.now(timezone.utc).isoformat()
    request = json.dumps(params, sort_keys=True, separators=(",", ":"))
    digest = sha256(body).hexdigest()
    receipt = sha256(json.dumps([path, request, stamp, digest]).encode()).hexdigest()
    db.execute("INSERT OR IGNORE INTO price_capture VALUES (?,?,?,?,?,?)",
               (receipt, ORIGIN + path, request, stamp, digest, body))
    return receipt


def _price(value):
    n = Decimal(str(value)) if value is not None else Decimal(0)
    return str(n) if n.is_finite() and n > 0 else None


def _payload(body):
    document = json.loads(body, parse_float=Decimal)
    if not isinstance(document, dict) or document.get("success") is not True or not isinstance(document.get("data"), dict):
        raise ValueError("Birdeye price data unavailable")
    return document["data"]


def _hour_points(body, lo, hi, *, trade=False):
    date, price = ("unix_time", "c") if trade else ("unixTime", "value")
    points = {}
    for row in _payload(body)["items"]:
        at = row[date]
        if type(at) is not int or at % HOUR:
            raise ValueError("Unexpected Birdeye hour")
        if lo <= at < hi and (not trade or _price(row.get("v"))):
            value = _price(row[price])
            if at in points and points[at] != value:
                raise ValueError("Conflicting Birdeye hourly prices")
            points[at] = value
    return points


def _upsert(db, rows):
    db.executemany("""INSERT INTO price_point VALUES (?,?,?,?,?,?)
        ON CONFLICT(mint,kind,timestamp) DO UPDATE SET
        value=excluded.value, observed_at=excluded.observed_at, capture=excluded.capture""", rows)


def _fetch_hours(db, mint, lo, hi, key):
    params = dict(address=mint, type="1H", time_from=lo, time_to=hi-1)
    history = dict(params, address_type="token")
    candles = dict(params, currency="usd", mode="range", padding="false")
    chart, trades = _read(HISTORY, history, key), _read(CANDLES, candles, key)
    chart_points = _hour_points(chart, lo, hi)
    trade_points = _hour_points(trades, lo, hi, trade=True)
    with db:
        for kind, path, request, body, values in (
                ("hour", HISTORY, history, chart, chart_points), ("trade", CANDLES, candles, trades, trade_points)):
            pin = _capture(db, path, request, body)
            _upsert(db, ((mint, kind, at, values.get(at), None, pin) for at in range(lo, hi, HOUR)))


def _fetch_checkpoint(db, mint, at, key):
    params = dict(address=mint, unixtime=at)
    body = _read(CHECKPOINT, params, key)
    data = _payload(body)
    price, observed = _price(data.get("value")), data.get("updateUnixTime")
    if not price or type(observed) is not int or not 0 < observed <= at:
        price, observed = None, None
    with db:
        receipt = _capture(db, CHECKPOINT, params, body)
        _upsert(db, [(mint, "mark", at, price, observed, receipt)])


def _bounds(first, last):
    return int(month_start(first).timestamp()), int(next_month(month_start(last)).timestamp())


def _month_ends(first, last):
    return {m: int(next_month(month_start(m)).timestamp()) - 1 for m in months(first, last)}


def _missing_ranges(db, mint, start, end, reingest):
    existing = set() if reingest else {r[0] for r in db.execute(
        "SELECT timestamp FROM price_point WHERE mint=? AND kind='hour' AND timestamp>=? AND timestamp<?",
        (mint, start, end))}
    lo = None
    for at in range(start, end, HOUR):
        if at in existing:
            if lo is not None:
                yield lo, at
                lo = None
            continue
        if lo is None:
            lo = at
        if at + HOUR - lo == CHUNK:
            yield lo, at + HOUR
            lo = None
    if lo is not None:
        yield lo, end


def backfill(root, first, last, progress, *, reingest=False):
    """Fetch missing windows and checkpoints. Only successful responses replace observations."""
    try:
        key = credential()
        if not key:
            return "Add a Birdeye API key to the app’s settings file to fetch market prices. The README explains how."
        start, end = _bounds(first, last)
        failures = 0
        with closing(_database(root, write=True)) as db:
            for label, mint in ASSETS.items():
                for lo, hi in _missing_ranges(db, mint, start - 24 * HOUR, end, reingest):
                    progress(f"Fetching Birdeye hourly prices for {label}", 0)
                    try:
                        _fetch_hours(db, mint, lo, hi, key)
                    except ERRORS as exc:
                        if isinstance(exc, HTTPError) and exc.code in (401, 403, 429):
                            return f"Birdeye market price retrieval paused (HTTP {exc.code})."
                        failures += 1
                for month, at in _month_ends(first, last).items():
                    if not reingest and db.execute(
                            "SELECT 1 FROM price_point WHERE mint=? AND kind='mark' AND timestamp=?", (mint, at)).fetchone():
                        continue
                    progress(f"Checking Birdeye month-end price for {label} · {month}", 0)
                    try:
                        _fetch_checkpoint(db, mint, at, key)
                    except ERRORS as exc:
                        if isinstance(exc, HTTPError) and exc.code in (401, 403, 429):
                            return f"Birdeye market price retrieval paused (HTTP {exc.code})."
                        failures += 1
    except ERRORS + (sqlite3.Error,):
        return "Birdeye market prices could not be updated. Check the key and workspace."
    return ("Birdeye market prices updated with retrieval gaps." if failures
            else "Birdeye market prices checked.")


def snapshot(root, first, last):
    """Read the selected period without contacting a source or mutating the cache."""
    db = _database(root)
    if db is None:
        return None
    start, end = _bounds(first, last)
    coverage, hourly = [], {}
    deadlines = _month_ends(first, last)
    checkpoints = {m: {} for m in deadlines}
    with closing(db):
        for label, mint in ASSETS.items():
            quotes = {}
            last_trade = trade_receipt = None
            for at, chart, chart_pin, close, candle_pin in db.execute("""
                SELECT p.timestamp,p.value,p.capture,t.value,t.capture
                FROM price_point p JOIN price_point t
                  ON t.mint=p.mint AND t.timestamp=p.timestamp AND t.kind='trade'
                WHERE p.mint=? AND p.kind='hour' AND p.timestamp>=? AND p.timestamp<?
                ORDER BY p.timestamp
            """, (mint, start - 24 * HOUR, end)):
                if close:
                    last_trade, trade_receipt = at, candle_pin
                if at < start or not chart:
                    continue
                age = at - last_trade if last_trade is not None else None
                status = ("observed" if close else "unknown" if age is None
                          else "stale" if age >= STALE_AFTER else "carried")
                quotes[at] = dict(price=chart, status=status, age_seconds=age, evidence=chart_pin,
                                  observed_at=last_trade,
                                  trade_evidence=trade_receipt or candle_pin)
            if label == "SOL":
                hourly = quotes
            coverage.append(dict(asset=label, expected=(end-start)//HOUR, available=len(quotes),
                                 carried=sum(q["status"] == "carried" for q in quotes.values()),
                                 stale=sum(q["status"] == "stale" for q in quotes.values()),
                                 unverified=sum(q["status"] == "unknown" for q in quotes.values())))
            for month, at in deadlines.items():
                row = db.execute("""SELECT value,observed_at,capture FROM price_point
                    WHERE mint=? AND kind='mark' AND timestamp=?""", (mint, at)).fetchone()
                if row and row[0]:
                    price, seen, pin = row
                    age = at - seen
                    checkpoints[month][label] = dict(
                        price=price, status="stale" if age >= STALE_AFTER else "observed",
                        age_seconds=age, timestamp=at, observed_at=seen, evidence=pin, method="Timestamp lookup")
                elif (hourly_close := quotes.get(at // HOUR * HOUR)) is not None:
                    checkpoints[month][label] = dict(hourly_close, timestamp=at, method="Hourly close")
    return dict(hourly=hourly, coverage=coverage, checkpoints=checkpoints)
