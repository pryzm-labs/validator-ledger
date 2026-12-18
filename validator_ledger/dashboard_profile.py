"""One validator workspace at a time. Profile revisions are published by atomic rename."""
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .onchain import VOTE as CHORUS

from .allocation import month_start
from .claims import public_key
from .evidence import check_text, child, empty_folder, private_root
from .producer import KURASH

PROFILE_FILE = "dashboard-profile.json"
# The two public validators keep their own case names; any other vote is named after its account.
VOTES = {"public-chorus": CHORUS, "public-kurash": KURASH}


def case_for_vote(vote):
    public_key(vote)
    return next((name for name, key in VOTES.items() if key == vote), "vote-" + vote)


class InputError(ValueError):
    """Fixed, operator-facing validation messages."""

    def __init__(self, message="", field=""):
        super().__init__(message)
        self.field = field


class OtherWorkspace(InputError):
    """A form that was rendered for a workspace other than the open one."""


def save_json(path, data):
    check_text(json.dumps(data, ensure_ascii=False).encode())
    child(path.parent, path.name)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        pending = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, sort_keys=True, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def workspace(path):
    if not path or not Path(path).expanduser().is_absolute():
        raise InputError("Enter an absolute path for the private local directory.")
    folder = Path(path).expanduser()
    if folder.is_symlink():
        raise InputError("Choose a directory directly, without a symlink.")
    try:
        folder = private_root(folder)
    except ValueError as exc:
        raise InputError(str(exc)) from None
    if not child(folder, PROFILE_FILE).exists() and not empty_folder(folder):
        raise InputError("Choose an empty owner-only directory or an existing dashboard case.")
    return folder


def read_profile(root):
    body = child(root, PROFILE_FILE).read_bytes()
    check_text(body)
    data = json.loads(body)
    if not isinstance(data, dict) or data.get("version") != 1 or not data.get("revision"):
        raise InputError("This directory does not contain a compatible dashboard case.")
    if data.get("workflow") != "practical":
        raise InputError("This folder was made by an older version of Validator Ledger and can't be opened.")
    if data["case"] != case_for_vote(data["vote"]):
        raise InputError("The stored vote does not match the case identifier.")
    return data


def write_profile(root, profile):
    profile["revision"] = uuid4().hex
    save_json(child(root, PROFILE_FILE), profile)


def text_field(fields, name, max_length=120):
    value = fields.get(name, "").strip()
    if not value or len(value) > max_length or any(ord(char) < 32 for char in value):
        raise InputError("Supply the required text fields using a single line.")
    return value


def reporting(fields):
    start, end = fields.get("start_month", ""), fields.get("end_month", "")
    try:
        first, last = month_start(start), month_start(end)
        if last < first or last.year >= 9999:
            raise ValueError()
    except (ValueError, OverflowError):
        raise InputError("Select valid calendar months in chronological order.") from None
    if fields.get("currency") not in {"USD", "EUR", "SOL"} or fields.get("basis") not in {"earned", "received"}:
        raise InputError("Choose a supported currency and recognition basis.")
    zone = fields.get("timezone", "UTC").strip()
    try:
        if zone != "UTC":   # UTC needs no timezone database, which Windows doesn't have
            ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        raise InputError("Enter a valid IANA timezone, such as UTC or Europe/Madrid.") from None
    return dict(start_month=start, end_month=end, currency=fields["currency"], basis=fields["basis"],
                period_name=text_field(fields, "period_name"), timezone=zone)


def new_profile(fields):
    vote = fields.get("vote", "").strip()
    try:
        case = case_for_vote(vote)
    except ValueError:
        raise InputError("Enter a valid 32-byte Solana vote account in base58.") from None
    return dict(version=1, name=text_field(fields, "name"), vote=vote, case=case, synthetic=fields.get("synthetic") == "yes",
                mappings=[], periods=[], **reporting(fields))


def add_mapping(profile, fields):
    from .account_roles import validate
    try:
        row = validate(fields, profile["mappings"])
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InputError(str(exc) if isinstance(exc, ValueError) else "Incomplete account mapping.") from None
    profile["mappings"].append(dict(id=uuid4().hex, **row))
