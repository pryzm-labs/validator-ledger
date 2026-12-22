"""Practical form actions: every p- save and start, and price inputs."""
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io

from . import practical_finance as finance
from . import practical_statement as model
from .allocation import months
from .dashboard_html import input_field as field
from .dashboard_profile import InputError, reporting, text_field, write_profile
from .evidence import _publish_blob, child, private_root
from .amounts import json_bytes
from .practical_dashboard import HISTORICAL_REVIEW, RATES, check_completed_month, table
from .practical_jobs import refresh_validator_info, refresh_wallets, retrieve


def _pool_rows(value):
    rows = {}
    for pair in filter(None, (p.strip() for p in value.split(","))):
        name, sep, amount = pair.partition("=")
        if not sep or name.strip() in rows:
            raise InputError("Use a distinct Pool=SOL entry for each source.", field="pools")
        rows[name.strip()] = _units(amount.strip(), "pools")
    return rows


def _units(value, field=""):
    from .providers import _lamports
    try:
        n = _lamports(value, True)
    except (ValueError, ArithmeticError):
        raise InputError("Use nonnegative SOL amounts with up to nine decimals.", field=field) from None
    if n < 0:
        raise InputError("Use nonnegative active stake.", field=field)
    return n


def _named(field, check, *args):
    """Run a shared check and tie its fixed message to the form field it concerns."""
    try:
        return check(*args)
    except InputError as exc:
        raise InputError(str(exc), field=field) from None


def prices(root, p, fields, data):
    from .valuation import add_rate
    from urllib.parse import urlsplit
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    if reader.fieldnames != ["date", "sol_usd"]:
        raise InputError("Use the CSV columns date,sol_usd.")
    table = {}
    for row in reader:
        if None in row or not all(row.values()):
            raise InputError("Enter one UTC date and historical USD price per row.")
        add_rate(table, row["date"], row["sol_usd"])
    if not table:
        raise InputError("Include at least one dated historical price.")
    meta = {k: text_field(fields, k, 1024) for k in ("provider", "method", "source", "rights", "terms")}
    for k in ("source", "terms"):
        url = urlsplit(meta[k])
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise InputError("Use public HTTPS references without credentials, query strings or fragments.")
    meta.update(sha256=hashlib.sha256(data).hexdigest(), retrieved_utc=datetime.now(timezone.utc).isoformat())
    body = json_bytes(dict(sol_usd=meta))
    pin = hashlib.sha256(body).hexdigest()
    archive = private_root(child(root, "archive"))
    name = "rates-" + pin[:24]
    path = private_root(child(archive, name))
    _publish_blob(child(path, "sol_usd.csv"), data)
    _publish_blob(child(path, "manifest.json"), body)
    p["price_bundle"] = [name, pin]


def submit(app, p, fields, files):
    from . import practical_stake as stake
    root, action = app.root, fields["action"]
    dest = "settings"
    if action in {"p-retrieve", "p-reingest"}:
        retrieve(app, p, reingest=action == "p-reingest", include_stake=True)
        return "/overview?retrieval=" + p["job"]["id"]
    if action == "p-validator-info":
        return "/settings?retrieval=" + refresh_validator_info(app, p) + "#validator-info"
    if action.startswith("p-setup-"):
        from .practical_setup_steps import submit as setup_submit
        return setup_submit(app, p, fields)
    if action == "p-financial-view":
        # A checkbox: present means results without your stake, absent means all stake.
        choice = fields.get("estimate", "")
        if choice not in {"", "yes"}:
            raise InputError("Choose a financial view.", field="estimate")
        p["financial_view"] = "E" if choice else "A"
        write_profile(root, p)
        return "/stake?view=scenarios#revenue-view"
    if action in {"p-verify", "p-payer"}:
        epoch = fields.get("epoch", "")
        if epoch not in {str(e["epoch"]) for e in model.revenue(root, p)["epochs"]}:
            raise InputError("Choose an epoch in the current statement.", field="epoch")
        if action == "p-verify":
            retrieve(app, p, (int(epoch),))
            return f"/{HISTORICAL_REVIEW}&retrieval=" + p["job"]["id"]
        stream, payer = fields.get("stream"), fields.get("payer")
        if stream not in {"vote_cost", "vat"} or payer not in {"operator", "third party", "unknown"}:
            raise InputError("Choose a supported charge and payer.",
                             field="stream" if stream not in {"vote_cost", "vat"} else "payer")
        p.setdefault("cost_responsibility", {}).setdefault(epoch, {})[stream] = payer
        p.setdefault("cost_evidence", {}).setdefault(epoch, {})[stream] = _named("evidence", text_field, fields, "evidence", 1000)
        model.publish(root, p)
        write_profile(root, p)
        return f"/{HISTORICAL_REVIEW}&done=saved"
    if action == "p-period":
        _named("start_month", reporting, dict(p, start_month=fields.get("start_month"), end_month=fields.get("start_month")))
        opts = _named("end_month", reporting, dict(p, start_month=fields.get("start_month"), end_month=fields.get("end_month")))
        _named("end_month", check_completed_month, opts["end_month"])
        changed = any(opts[key] != p[key] for key in ("start_month", "end_month"))
        p.update(opts, name=_named("name", text_field, fields, "name"))
        if changed and not p.get("public_example"):
            retrieve(app, p, include_stake=True)
            return "/overview?retrieval=" + p["job"]["id"]
        if p.get("public_example") or p.get("captures"):
            model.publish(root, p)
        else:
            p.pop("revenue_digest", None)
    elif action == "p-thresholds":
        for key in RATES:
            try:
                number = Decimal(fields.get(key, ""))
            except ArithmeticError:
                number = Decimal("NaN")
            if not number.is_finite() or not 0 <= number <= 10**12:
                raise InputError("Enter a nonnegative review threshold.", field=key)
            p[key] = str(number)
        model.publish(root, p)
        dest = HISTORICAL_REVIEW
    elif action in {"p-map", "p-unmap"}:
        from .dashboard_profile import add_mapping
        if action == "p-map":
            add_mapping(p, fields)
        else:
            p["mappings"] = [r for r in p["mappings"] if r["id"] != fields.get("id")]
        model.publish(root, p)
        dest = HISTORICAL_REVIEW
    elif action == "p-prices":
        if "csv" not in files:
            raise InputError("Select a historical price CSV.")
        prices(root, p, fields, files["csv"][1])
        model.publish(root, p)
    elif action in {"p-month", "p-fx"}:
        if fields.get("month", "") not in months(p["start_month"], p["end_month"]):
            raise InputError("Choose a month in the reporting period.")
        if action == "p-fx":
            finance.save_converted_expense(root, fields)
        else:
            # Time left equal to the recurring block is not stored as the month's own.
            finance.save_month(root, finance.settle_time(fields, finance.read_recurring(root)))
        write_profile(root, p)
        return f'/monthly?month={fields["month"]}&saved={fields["month"]}#month-{fields["month"]}'
    elif action == "p-phase-bond":
        from .practical_phase_bonds import DamagedSave, bonds, save_choice, saved
        choice = fields.get("choice", "")
        if choice not in {"mine", "not-mine"}:
            raise InputError("Choose It's mine or Not mine.")
        try:
            if not saved(root, p["vote"]) or fields.get("account", "") not in {b["account"] for b in bonds(root, p["vote"])}:
                raise InputError("Choose a Phase bond shown on this page.")
            save_choice(root, p["vote"], fields["account"], choice == "mine")
        except DamagedSave as exc:   # left as it is, so a backup can replace it
            raise InputError(f"{exc}, so the choice wasn’t saved.") from None
        write_profile(root, p)
        return "/monthly#months"
    elif action == "p-recurring":
        # The form carries every recurring field, so a save replaces the record.
        finance.save_recurring(root, {key: fields[key] for key in finance.RECURRING_FIELDS if key in fields})
        write_profile(root, p)
        return "/monthly?saved=recurring#recurring"
    elif action.startswith("p-capital-"):
        from .practical_capital_dashboard import submit as capital_submit
        redirect = capital_submit(app, p, fields)
        if redirect:
            return redirect
        dest = "stake?view=capital"
    elif action in {"p-provider-selection", "p-provider-observation", "p-sfdp"}:
        from .practical_provider_forms import submit as provider_submit
        redirect = provider_submit(app, p, fields)
        if redirect:
            return redirect
        if action == "p-provider-selection":
            dest = "stake"
        else:
            dest = "stake?view=epochs" + ("&epoch=" + str(int(fields["epoch"])) if fields.get("epoch") else "")
    elif action == "p-wallet":
        known = {w["address"] for w in stake.wallets(root, p["vote"])}
        wallet = stake.save_wallet(root, p["vote"], fields)
        if wallet["address"] not in known:
            return "/stake?view=wallets&retrieval=" + refresh_wallets(app, p, [wallet], refresh=False)
        dest = "stake?view=wallets"
    elif action == "p-lst-pool":
        from .practical_pool_pages import save_lst_pool
        save_lst_pool(root, p, fields)
        return "/stake?view=wallets&done=saved#liquid-staking"
    elif action == "p-wallet-refresh":
        registry = stake.wallets(root, p["vote"])
        if not registry:
            raise InputError("Register a wallet before refreshing.")
        return "/settings?retrieval=" + refresh_wallets(app, p, registry, refresh=True)
    elif action == "p-vault-estimate":
        enabled = fields.get("enabled")
        if enabled == "yes":
            p["vault_estimate_period"] = [p["start_month"], p["end_month"]]
        elif enabled == "no":
            p.pop("vault_estimate_period", None)
        else:
            raise InputError("Choose whether to use the Vault target estimate.")
        dest = "stake"
    elif action == "p-stake":
        period = fields.get("period", "").strip()
        row = dict(evidence=fields.get("evidence", ""), notes=fields.get("notes", ""),
                   pools=_pool_rows(fields.get("pools", "")), assume_target_mix=fields.get("assume_target_mix") == "yes")
        if period.isdigit():
            row["epoch"] = int(period)
        else:
            row["month"] = period
        for key in ("validator_active", "direct_active", "personal_active", "bonus_active"):
            if fields.get(key, "").strip():
                row[key + "_lamports"] = _units(fields[key], key)
        row.update({k: fields[k] for k in ("personal_active_pct", "bonus_active_pct") if fields.get(k)})
        stake.save_stake(root, p["vote"], row)
        dest = HISTORICAL_REVIEW
    elif action == "p-pools":
        names = [stake.pool_name(n.strip()) for n in fields.get("pools", "").split(",") if n.strip()]
        if len(set(names)) != len(names):
            raise InputError("Choose each pool once.", field="pools")
        p["selected_pools"] = names
        dest = "stake?view=scenarios"
    else:
        raise InputError("Choose a practical workspace action.")
    write_profile(root, p)
    # The stake summary is long; these saves return to their own form.
    anchor = "#providers" if action in {"p-provider-selection", "p-vault-estimate"} else ""
    return "/" + dest + ("&" if "?" in dest else "?") + "done=saved" + anchor
