"""Editable earned-month USD inputs and operator labor for the practical statement."""
import csv
import fcntl
import hashlib
import io
import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path

from .allocation import month_start
from .dashboard_profile import InputError, save_json
from .evidence import _publish_blob, check_text, child, private_root
from .amounts import SCALE, day, json_bytes, units
from .valuation import positive


BENCHMARKS = {"conservative": Decimal(100000), "central": Decimal(150000), "upper": Decimal(200000)}
EXPENSE_FIELDS = ("mainnet_usd", "testnet_usd", "management_usd", "rpc_software_usd", "other_usd")
FIELD_LABELS = {
    "month": "Calendar month",
    "mainnet_usd": "Mainnet infrastructure (USD)",
    "testnet_usd": "Testnet infrastructure (USD)",
    "management_usd": "Actual third-party management invoice (USD)",
    "rpc_software_usd": "RPC and software (USD)",
    "other_usd": "Other operating expenses (USD)",
    "management_estimate_pct": "Fallback management fee (% of gross protocol earnings)",
    "notes": "Expense notes",
    "evidence": "Local invoice references",
    "workload_basis": "Recurring workload to use",
    "weekly_hours": "Human validator hours per working week",
    "monthly_hours": "Human validator hours per month",
    "compensation_basis": "Compensation to use",
    "annual_salary_usd": "Custom full-time annual salary (USD)",
    "hourly_usd": "Hourly compensation (USD)",
    "day_rate_usd": "Contractor day rate (USD)",
    "hours_per_day": "Hours per contractor day",
    "full_time_hours_week": "Full-time hours per working week",
    "weeks_per_year": "Working weeks per year",
    "annual_hours": "Annual paid hours override",
    "one_off_hours": "Additional human engineering or migration hours this month",
    "project_hours": "Additional project hours this month",
    "project_scope": "Type of additional project work",
    "project_allocation_pct": "Share of human project hours allocated to this validator (%)",
    "responsibilities": "Recurring duties, one-off work and allocation notes",
    "labor_evidence": "Local labor evidence references",
}
FIELD_OPTIONS = {
    "workload_basis": ("weekly", "monthly"),
    "compensation_basis": (*BENCHMARKS, "annual", "hourly", "day"),
    "project_scope": ("unclassified", "validator", "commercial", "legal", "unattended"),
}
# Stored values stay as they are so saved months keep reading; only the names on screen are neutral.
OPTION_LABELS = {"unclassified": "Not classified", "validator": "This validator", "commercial": "Other product work",
                 "legal": "Financial reporting", "unattended": "Unattended AI work"}
TEXT_FIELDS = ("notes", "evidence", "responsibilities", "labor_evidence")
DEFAULTS = dict(workload_basis="monthly", compensation_basis="central", project_scope="unclassified",
                hours_per_day="8", full_time_hours_week="40", weeks_per_year="52")
FILENAME = "monthly-finance.json"
# Recurring values apply to every month that has no entry of its own. Operator time follows them as one block.
RECURRING_FILE = "monthly-recurring.json"
RECURRING_LABOR = ("workload_basis", "weekly_hours", "monthly_hours", "compensation_basis", "annual_salary_usd",
                   "hourly_usd", "day_rate_usd", "hours_per_day", "full_time_hours_week", "weeks_per_year", "annual_hours")
RECURRING_FIELDS = (*EXPENSE_FIELDS, "management_estimate_pct", *RECURRING_LABOR)
INPUT_LABELS = dict(mainnet_usd="Mainnet", testnet_usd="Testnet", management="Management fee",
                    rpc_software_usd="RPC and software", other_usd="Other expenses", operator_time="Operator time")
FX_COLUMN = "conversion_receipts"
FX_DIRECTORY = "monthly-fx-receipts"
FIAT_CURRENCIES = tuple(k for k in SCALE if k not in {"SOL", "USD"})
ZERO = Decimal(0)


def default_month(month):
    month_start(month)
    return {key: month if key == "month" else DEFAULTS.get(key, "") for key in FIELD_LABELS}


def _row(fields):
    row = default_month(fields.get("month", ""))
    for key in row:
        if key not in fields:
            continue
        value = fields[key]
        if not isinstance(value, str):
            raise InputError("Monthly input fields must contain text.")
        value = value.strip()
        if key in FIELD_OPTIONS:
            if value not in FIELD_OPTIONS[key]:
                raise InputError(f"Select a supported option for {FIELD_LABELS[key]}.", field=key)
        elif key in TEXT_FIELDS:
            if len(value) > 4000 or any(not c.isprintable() and c not in "\r\n\t" for c in value):
                raise InputError(f"Use up to 4,000 text characters for {FIELD_LABELS[key]}.", field=key)
            check_text(value.encode())
        elif key != "month":
            if value:
                # Bound explicit decimal digits before arithmetic; reject NaN, exponents and signs.
                if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,9})?", value):
                    raise InputError(f"Use a nonnegative decimal for {FIELD_LABELS[key]}.", field=key)
                number = Decimal(value)
                if key in {"weeks_per_year", "full_time_hours_week", "annual_hours", "hours_per_day"} and not number:
                    raise InputError(f"Use a positive value for {FIELD_LABELS[key]}.", field=key)
                limit = {"weeks_per_year": 53, "hours_per_day": 24, "full_time_hours_week": 168,
                         "annual_hours": 8784, "weekly_hours": 168, "management_estimate_pct": 100,
                         "project_allocation_pct": 100}.get(key)
                if limit is not None and number > limit:
                    raise InputError(f"{FIELD_LABELS[key]} exceeds {limit}.", field=key)
            elif key in DEFAULTS:
                value = DEFAULTS[key]
        row[key] = value
    return row


def same_time(first, second):
    """Compare two operator-time blocks: options as text, amounts as numbers, blank equal only to blank."""
    for key in RECURRING_LABOR:
        a, b = first.get(key, "").strip(), second.get(key, "").strip()
        if key in FIELD_OPTIONS or not a or not b:
            if a != b:
                return False
        else:
            try:
                if Decimal(a) != Decimal(b):
                    return False
            except ArithmeticError:
                return False
    return True


def own_time(row):
    """Whether this record carries its own operator time rather than the untouched defaults."""
    return not same_time(row, {key: DEFAULTS.get(key, "") for key in RECURRING_LABOR})


def recurring_values(fields):
    """Validate recurring values like a month's fields. Nothing set gives an empty record."""
    if any(key not in RECURRING_FIELDS for key in fields):
        raise InputError("Recurring values contain an unsupported field.")
    # A blank selection means the usual option, as a blank schedule value means the usual schedule.
    row = _row({"month": "2000-01", **{key: value for key, value in fields.items()
                                       if value != "" or key not in FIELD_OPTIONS}})
    values = {key: row[key] for key in RECURRING_FIELDS}
    if values["management_usd"] and values["management_estimate_pct"]:
        raise InputError("Enter the management fee as a percentage or a fixed amount, not both.", field="management_usd")
    if not any(values[key] for key in (*EXPENSE_FIELDS, "management_estimate_pct")) and not own_time(values):
        return {}
    return values


def read_recurring(root):
    path = child(private_root(Path(root)), RECURRING_FILE)
    if not path.exists():
        return {}
    try:
        data = path.read_bytes()
        check_text(data)
        stored = json.loads(data)
        if not isinstance(stored, dict) or stored.get("version") != 1 or not isinstance(stored.get("values"), dict):
            raise ValueError
        return recurring_values(stored["values"])
    except (InputError, ValueError):
        raise InputError("The recurring values file monthly-recurring.json cannot be read. Rename or remove it to "
                         "start the recurring values again. It is in the validator's folder, shown in Settings "
                         "under Local workspace.") from None


def save_recurring(root, fields):
    """Replace the recurring values. A blank submission clears them."""
    values = recurring_values(fields)
    root = private_root(Path(root))
    fd = os.open(child(root, "monthly-finance.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        save_json(child(root, RECURRING_FILE), {"version": 1, "values": values})
    finally:
        os.close(fd)
    return values


def effective_month(row, recurring):
    """Return the record to calculate with and which inputs it took from the recurring values.

    A month's own entry always wins, an entered zero included. Its own invoice or percentage settles
    the management fee, and its own operator time replaces the recurring block as a whole.
    """
    out, used = dict(row), []
    if recurring:
        for key in INPUT_LABELS:
            if key == "management":
                if row["management_usd"] == "" and row["management_estimate_pct"] == "":
                    source = "management_usd" if recurring["management_usd"] else "management_estimate_pct"
                    if recurring[source]:
                        out[source] = recurring[source]
                        used.append(key)
            elif key == "operator_time":
                if not own_time(row) and own_time(recurring):
                    out.update({name: recurring[name] for name in RECURRING_LABOR})
                    used.append(key)
            elif row[key] == "" and recurring[key]:
                out[key] = recurring[key]
                used.append(key)
    return (out, used) if used else (row, [])


def time_echo(values):
    """The time block as one string, for the month editor to echo what it showed."""
    return json.dumps([values.get(key, "") for key in RECURRING_LABOR], separators=(",", ":"))


def settle_time(fields, recurring):
    """Prepare a submitted month: time equal to the recurring block is not stored as the month's own."""
    fields = dict(fields)
    again = fields.pop("use_recurring_time", "") != ""
    # The editor of a month that follows the recurring time echoes the block it showed. Time left as shown was
    # not entered, even when the recurring time has changed since the page was opened.
    shown = fields.pop("time_shown", "")
    complete = all(isinstance(fields.get(key), str) for key in RECURRING_LABOR)
    # Compare what the time means: a cleared schedule field is the usual schedule, as it is when saved.
    meant = {key: fields[key].strip() or DEFAULTS.get(key, "") for key in RECURRING_LABOR} if complete else {}
    untouched = complete and (same_time(meant, recurring) or shown != "" and shown == time_echo(meant))
    if recurring and own_time(recurring) and (again or untouched):
        fields.update({key: DEFAULTS.get(key, "") for key in RECURRING_LABOR})
    return fields


def read_months(root):
    path = child(private_root(Path(root)), FILENAME)
    if not path.exists():
        return {}
    data = path.read_bytes()
    check_text(data)
    rows = json.loads(data)
    if not isinstance(rows, dict) or any(not isinstance(row, dict) or month != row.get("month")
                                         for month, row in rows.items()):
        raise InputError("The monthly finance file has an invalid month record.")
    result = {}
    for month, row in rows.items():
        result[month] = _row(row)
        if conversion_receipts(row):
            receipts = _verify_receipts(conversion_receipts(row), result[month])
            for receipt in receipts.values():
                raw = child(child(path.parent, FX_DIRECTORY), receipt["sha256"]).read_bytes()
                if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
                    raise InputError("The stored dated conversion receipt failed its integrity check.")
            result[month][FX_COLUMN] = receipts
    return result


def conversion_receipts(row):
    """Active dated currency conversions, keyed by their monthly expense category."""
    return row.get(FX_COLUMN, {})


def _currency_receipt(fields):
    month = fields.get("month", "")
    month_start(month)
    key = fields.get("expense_field")
    asset = fields.get("currency", "").strip().upper()
    if key not in EXPENSE_FIELDS or asset not in FIAT_CURRENCIES:
        raise InputError("Select an expense category and a supported non-USD fiat currency.", field="currency")
    native = fields.get("amount", "").strip()
    count = units(native, asset)
    if count < 0:
        raise InputError("Enter a nonnegative original invoice total.", field="amount")
    invoice = fields.get("invoice_date", "")
    if day(invoice) > datetime.now(timezone.utc).date():
        raise InputError("Enter the invoice date for the historical fixing.", field="invoice_date")
    quote = fields.get("usd_per_unit", "").strip()
    rate = positive(quote)
    ref = fields.get("evidence", "").strip()
    if not ref or len(ref) > 4000 or not ref.isprintable():
        raise InputError("Reference the invoice and its dated conversion evidence in a single line.", field="evidence")
    with localcontext() as ctx:
        ctx.prec = 90
        total = (Decimal(native) * rate).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    receipt = dict(month=month, expense_field=key, currency=asset, amount=native, invoice_date=invoice,
                   usd_per_unit=quote, evidence=ref, usd_total=format(total, "f"))
    body = json_bytes(receipt)
    check_text(body)
    return dict(receipt, sha256=hashlib.sha256(body).hexdigest())


def _verify_receipts(receipts, row):
    if not isinstance(receipts, dict):
        raise InputError("Invalid monthly currency conversion records.")
    for key, record in receipts.items():
        if (key not in EXPENSE_FIELDS or not isinstance(record, dict)
                or not all(isinstance(v, str) for v in record.values()) or record != _currency_receipt(record)
                or record["expense_field"] != key or record["month"] != row["month"]
                or _amount(row[key]) != Decimal(record["usd_total"])):
            raise InputError("The dated conversion does not match the recorded monthly expense.")
    return receipts


def _save(root, updates, converted=None):
    root = private_root(Path(root))
    lock = child(root, "monthly-finance.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        rows = read_months(root)
        pending = {}
        for update in updates:
            month = update.get("month", "")
            previous = rows.get(month, {})
            row = _row({**previous, **update})
            receipts = {key: r for key, r in conversion_receipts(previous).items()
                        if _amount(row[key]) == Decimal(r["usd_total"])}
            if FX_COLUMN in update:
                imported = update[FX_COLUMN]
                if isinstance(imported, dict):
                    # Editing the USD cell in our own exported CSV supersedes its former conversion.
                    imported = {key: r for key, r in imported.items()
                                if key in receipts or r != conversion_receipts(previous).get(key)}
                receipts = _verify_receipts(imported, row)
            if converted is not None:
                receipts[converted["expense_field"]] = converted
            if receipts:
                row[FX_COLUMN] = receipts
                pending.update({r["sha256"]: json_bytes({k: v for k, v in r.items() if k != "sha256"})
                                for r in receipts.values()})
            rows[month] = row
        if pending:
            directory = private_root(child(root, FX_DIRECTORY))
            for digest, body in pending.items():
                _publish_blob(child(directory, digest), body)
        save_json(child(root, FILENAME), rows)
        return rows
    finally:
        os.close(fd)


def save_month(root, fields):
    """Replace submitted fields in this calendar month's record; blank clears a field."""
    return _save(root, [{k: v for k, v in fields.items() if k in FIELD_LABELS}])[fields["month"]]


def save_converted_expense(root, fields):
    """Replace one category with its complete invoice total at a supplied historical USD fixing."""
    receipt = _currency_receipt(fields)
    month = receipt["month"]
    update = {"month": month, receipt["expense_field"]: receipt["usd_total"]}
    return _save(root, [update], converted=receipt)[month]


def _csv_text(value, *, importing=False):
    # Protect spreadsheet text cells. Double an original leading apostrophe for round trips.
    if importing:
        return value[1:] if value.startswith(("''", "'=", "'+", "'-", "'@")) else value
    return "'" + value if value.startswith(("'", "=", "+", "-", "@")) else value


def export_months(root):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, (*FIELD_LABELS, FX_COLUMN), lineterminator="\n")
    writer.writeheader()
    for _, row in sorted(read_months(root).items()):
        values = {k: _csv_text(row[k]) if k in TEXT_FIELDS else row[k] for k in FIELD_LABELS}
        values[FX_COLUMN] = json.dumps(row[FX_COLUMN], sort_keys=True) if FX_COLUMN in row else ""
        writer.writerow(values)
    return output.getvalue()


def import_months(root, csv_text):
    """Import an entire batch or none. Omitted columns preserve saved values."""
    if isinstance(csv_text, bytes):
        csv_text = csv_text.decode("utf-8-sig")
    check_text(csv_text.encode())
    reader = csv.DictReader(io.StringIO(csv_text.removeprefix("\ufeff"), newline=""), strict=True)
    updates = {}
    try:
        columns = reader.fieldnames or []
        if ("month" not in columns or len(columns) < 2 or set(columns) - {*FIELD_LABELS, FX_COLUMN}
                or len(columns) != len(set(columns))):
            raise InputError("Include month and at least one editable column from the monthly CSV template.")
        for record in reader:
            if None in record or None in record.values():
                raise InputError("The monthly CSV contains a row with the wrong number of columns.")
            month = record["month"].strip()
            if month in updates:
                raise InputError("Use one row per calendar month in the monthly CSV.")
            updates[month] = {k: _csv_text(v, importing=True) if k in TEXT_FIELDS else v
                              for k, v in record.items()}
            updates[month]["month"] = month
            if FX_COLUMN in record:
                updates[month][FX_COLUMN] = json.loads(record[FX_COLUMN] or "{}")
    except csv.Error:
        raise InputError("The monthly CSV contains invalid quoting.") from None
    if not updates:
        raise InputError("The monthly CSV contains no input rows.")
    _save(root, updates.values())
    return len(updates)


def _amount(value):
    return Decimal(value) if value != "" and value is not None else None


def _labor(row, surplus):
    n = {k: _amount(v) for k, v in row.items() if k not in (*TEXT_FIELDS, *FIELD_OPTIONS, "month")}
    weeks = n["weeks_per_year"]
    annual_hours = n["annual_hours"] or n["full_time_hours_week"] * weeks
    extras = n["one_off_hours"] or ZERO
    project = n["project_hours"] or ZERO
    scope = row["project_scope"]
    gaps = []
    if project and (scope == "unclassified" or scope == "validator" and n["project_allocation_pct"] is None):
        extras = None
        gaps.append("Classify the project hours and enter the validator allocation for eligible human work.")
    elif scope == "validator":
        extras += project * (n["project_allocation_pct"] or ZERO) / 100

    hours = {}
    for basis in FIELD_OPTIONS["workload_basis"]:
        recurring = n[basis + "_hours"]
        if recurring is not None and extras is not None:
            hours[basis] = (recurring * weeks / 12 if basis == "weekly" else recurring) + extras
    selected_hours = hours.get(row["workload_basis"])
    if n[row["workload_basis"] + "_hours"] is None:
        gaps.append("Enter the selected recurring workload, including zero when confirmed.")

    basis = row["compensation_basis"]
    salary = BENCHMARKS.get(basis, n["annual_salary_usd"])
    if basis == "hourly":
        rate = n["hourly_usd"]
    elif basis == "day":
        rate = n["day_rate_usd"] / n["hours_per_day"] if n["day_rate_usd"] is not None else None
    else:
        rate = salary / annual_hours if salary is not None else None
    if rate is None and selected_hours != ZERO:
        gaps.append("Enter the rate for the selected compensation basis.")

    # Multiply the selected salary before division to avoid premature rounding of the hourly rate.
    def value(quantity):
        if quantity == ZERO:
            return ZERO
        if quantity is None or rate is None:
            return None
        if basis == "day":
            return quantity * n["day_rate_usd"] / n["hours_per_day"]
        return quantity * rate if basis == "hourly" else quantity * salary / annual_hours

    labor_value = value(selected_hours)
    economic = surplus - labor_value if None not in (surplus, labor_value) else None
    affordable = surplus is not None and surplus >= 0
    limit_hours = None
    if affordable and rate:
        if basis == "day":
            limit_hours = surplus * n["hours_per_day"] / n["day_rate_usd"]
        elif basis == "hourly":
            limit_hours = surplus / rate
        else:
            limit_hours = surplus * annual_hours / salary
    salary_limit = surplus * annual_hours / selected_hours if affordable and selected_hours else None
    sensitivity = []
    for workload, quantity in hours.items():
        for name, annual in BENCHMARKS.items():
            cost = quantity * annual / annual_hours
            sensitivity.append(dict(workload_basis=workload, compensation_basis=name, labor_hours=quantity,
                                    annual_salary_usd=annual, labor_value_usd=cost,
                                    economic_profit_usd=surplus - cost if surplus is not None else None))
    return dict(labor_hours=selected_hours, hourly_rate_usd=rate, labor_value_usd=labor_value,
                economic_profit_usd=economic, break_even_hours_month=limit_hours,
                break_even_hours_week=limit_hours * 12 / weeks if limit_hours is not None else None,
                break_even_annual_usd=salary_limit, sensitivity=sensitivity, gaps=gaps)


def calculate_month(fields, net_usd, *, gross_usd=None):
    """Use complete priced protocol amounts or None. Outputs are unrounded Decimal USD."""
    row = _row(fields)
    net, gross = _amount(net_usd), _amount(gross_usd)
    gaps = []
    expenses = {key: _amount(row[key]) for key in EXPENSE_FIELDS}
    actual = sum((v for v in expenses.values() if v is not None), ZERO)
    pct = _amount(row["management_estimate_pct"])
    management = expenses["management_usd"]
    status = "actual" if management is not None else "unavailable"
    if management is None and pct is not None:
        if pct == 0 or gross is not None and gross >= 0:
            management = ZERO if pct == 0 else gross * pct / 100
            status = "estimated"
        else:
            gaps.append("Management fee estimate needs a complete, nonnegative gross USD valuation.")
    expenses["management_usd"] = management
    missing = [k for k, v in expenses.items() if v is None]
    gaps.extend("Missing " + FIELD_LABELS[key] + "." for key in missing)
    known = sum((v for v in expenses.values() if v is not None), ZERO)
    if net is None:
        gaps.append("Net protocol revenue lacks a complete historical USD valuation.")
    subtotal = net - known if net is not None else None
    surplus = subtotal if not missing else None
    labor = _labor(row, surplus)
    return dict(**{k: v for k, v in labor.items() if k != "gaps"},
                month=row["month"], management_cost_usd=management, management_status=status,
                actual_expenses_usd=actual, known_expenses_usd=known, missing_expenses=missing,
                operating_subtotal_usd=subtotal, operating_surplus_usd=surplus, gaps=gaps + labor["gaps"])
