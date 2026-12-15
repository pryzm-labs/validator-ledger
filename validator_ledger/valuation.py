"""Historical daily closes and dated FX fixings, independent of revenue recognition."""
import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

from .evidence import admission
from .allocation import apportion, month_start, next_month, utc
from .evidence import child
from .capture_selection import active_sources
from .amounts import sol

BENCH = "benchmarks-20261202"
BENCH_PIN = "bd7fb2025c72bc599c24d26df8cb9f91211876373cbafc061ed46ff853b394de"
CM = "Coin Metrics Community"
CM_RIGHTS = "CC BY-NC 4.0. Attribute Coin Metrics and identify derived valuations. Business and adviser delivery rights unresolved."
ECB_RIGHTS = "Credit ECB statistics, retain original data and metadata. Third-party exceptions apply."


@dataclass
class Rates:
    prices: dict
    fx: dict
    sources: dict
    usd_per_unit: dict = field(default_factory=dict)


def positive(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,24})?", value):
        raise ValueError("Invalid decimal quote")
    rate = Decimal(value)
    if rate <= 0:
        raise ValueError("Expected a positive quote")
    return rate


def add_rate(rates, day, value):
    if date.fromisoformat(day).isoformat() != day or day in rates:
        raise ValueError("Duplicate or invalid price date")
    rates[day] = positive(value)


def benchmark(store, currency):
    manifest = json.loads(store.file(BENCH, "manifest.json", BENCH_PIN))
    entries = {r["file"]: r for r in manifest["entries"]}
    prices, fx, sources = {}, {}, {}
    for kind, name in (("sol_usd", "cm-series.json"), ("usd_per_eur", "ecb-holiday.csv")):
        if kind == "usd_per_eur" and currency != "EUR":
            continue
        r = entries["responses/" + name]
        bundle = BENCH + "/responses"
        ref = bundle + "/" + name
        data = store.file(bundle, name, r["sha256"])
        store.meta(ref, dict(r, bundle=BENCH))
        if kind == "sol_usd":
            page = json.loads(data)
            if page.get("next_page_url"):
                raise ValueError("Incomplete price capture")
            for row in page["data"]:
                if row["asset"] != "sol" or not re.fullmatch(r".{10}T00:00:00(?:\.0+)?Z", row["time"]):
                    raise ValueError("Unexpected Coin Metrics price interval")
                add_rate(prices, row["time"][:10], row["PriceUSD"])
            provider, method, rights = CM, "PriceUSD multi-market closing reference for labelled UTC day", CM_RIGHTS
            terms = "https://creativecommons.org/licenses/by-nc/4.0/"
        else:
            for row in csv.DictReader(io.StringIO(data.decode())):
                if (row["KEY"], row["UNIT_MULT"], row["OBS_STATUS"]) != ("EXR.D.USD.EUR.SP00.A", "0", "A"):
                    raise ValueError("Unexpected ECB fixing")
                add_rate(fx, row["TIME_PERIOD"], row["OBS_VALUE"])
            provider, method, rights = "ECB statistics", "USD per EUR reference fixing on published date", ECB_RIGHTS
            terms = "https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/usage_policy.en.html"
        sources[kind] = dict(provider=provider, method=method, rights=rights, terms=terms,
                             retrieved_utc=r["response_completed_utc"], evidence=ref, sha256=r["sha256"])
    return Rates(prices, fx, sources)


@admission()
def import_rates(store, bundle, pin):
    """Import a pinned external daily CSV package, validating before caching its bytes."""
    if not re.fullmatch(r"rates-[a-zA-Z0-9_-]{1,64}", bundle):
        raise ValueError("Expected a rates- bundle name")
    def read(name, digest):
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Invalid rate file digest")
        path = (child(child(store.archive, bundle), name) if store.archive is not None
                else child(store.raw, digest))
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Frozen price evidence digest mismatch")
        return data

    manifest = json.loads(read("manifest.json", pin))
    from .amounts import SCALE
    allowed = {"sol_usd"} | {"usd_per_" + asset.lower() for asset in SCALE if asset not in {"SOL", "USD"}}
    if not isinstance(manifest, dict) or not manifest or not set(manifest) <= allowed:
        raise ValueError("Expected historical USD per unit series for supported currencies")
    sources, tables = {}, {}
    for kind, meta in manifest.items():
        fields = {"provider", "method", "rights", "terms", "retrieved_utc", "sha256", "source"}
        if not isinstance(meta, dict) or set(meta) != fields or not all(
                isinstance(v, str) and v.strip() and v.isprintable() for v in meta.values()):
            raise ValueError("Invalid rate source metadata")
        for field in ("terms", "source"):
            url = urlsplit(meta[field])
            if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("Expected a public HTTPS reference without credentials or query")
        utc(meta["retrieved_utc"])
        name = kind + ".csv"
        data = read(name, meta["sha256"])
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        if reader.fieldnames != ["date", kind]:
            raise ValueError("Unexpected price columns or quote direction")
        table = {}
        for row in reader:
            if None in row:
                raise ValueError("Unexpected price column")
            add_rate(table, row["date"], row[kind])
        tables[kind] = table
        ref = bundle + "/" + name
        store.file(bundle, name, meta["sha256"])
        store.meta(ref, meta)
        sources[kind] = dict(meta, evidence=ref)
    store.file(bundle, "manifest.json", pin)
    if hasattr(store, "capture_coverage"):
        store.capture_coverage[bundle] = {k: {"first_date": min(v, default=None), "last_date": max(v, default=None),
                                                "observed_days": len(v)} for k, v in tables.items()}
    return Rates(tables.get("sol_usd", {}), tables.get("usd_per_eur", {}), sources,
                 {k[8:].upper(): v for k, v in tables.items() if k.startswith("usd_per_") and k != "usd_per_eur"})


