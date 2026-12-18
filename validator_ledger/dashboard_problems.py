"""A private log of unexpected failures and slow requests, kept in the dashboard home and safe to share.

Entries hold the page or action, the kind of error and where in the code it happened. Values are redacted by
shape, form fields are never read, and nothing here can stop a page: every failure to write or read is swallowed.
"""
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from threading import Lock
import traceback

from .evidence import child

FILE = "problems.jsonl"
OLDER = "problems.1.jsonl"
LIMIT = 1_000_000
SLOW_SECONDS = 1.0
TIME = "%Y-%m-%dT%H:%M:%SZ"
# The summary for the Settings panel while that page is drawn; None when the log could not be read.
problems_summary = ContextVar("problems_summary", default=None)
_lock = Lock()

# Python quotes the value it could not use (a typed entry, a file name), so anything quoted goes whole.
_QUOTED = re.compile(r"'[^'\n]*'|\"[^\"\n]*\"")
_URL = re.compile(r"\b(https?|file)://(?:[^/\s'\"?#@]*@)?([^/\s'\"?#@]*)[^\s'\"]*")
# A path runs to the end of its clause, because folder names can hold spaces.
_PATH = re.compile(r"(?<![:/\w.])~?/[^\s'\"/]+/[^'\"\n,;)]*")
_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")
_BASE58 = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,}")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d{7,}")


def redact(text):
    text = _QUOTED.sub(lambda m: f"{m.group(0)[0]}[value]{m.group(0)[0]}", str(text))
    text = _URL.sub(lambda m: f"{m.group(1)}://{m.group(2)}/…" if m.group(2) else f"{m.group(1)}://…", text)
    text = _PATH.sub("[path]", text)
    text = _HEX.sub("[digest]", text)
    text = _BASE58.sub("[address]", text)
    text = _EMAIL.sub("[email]", text)
    return _NUMBER.sub("[number]", text)


def frames(exc):
    """The innermost eight frames inside the package, as `module.py:line function`."""
    kept = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(exc.__traceback__)
            if "validator_ledger" in Path(f.filename).parts[:-1]]
    return kept[-8:]


def entry(kind, *, method, page=None, action=None, job=None, status=None, seconds=None, error=None, step=None):
    found = dict(time=datetime.now(timezone.utc).strftime(TIME), kind=kind, method=method)
    optional = dict(page=page and redact(page), action=action and redact(action)[:64], job=job, status=status,
                    seconds=None if seconds is None else round(seconds, 1), step=step and redact(step)[:300])
    found.update({key: value for key, value in optional.items() if value is not None})
    if error is not None:
        found.update(error=type(error).__name__, message=redact(error)[:300], where=frames(error))
    return found


def record(home, kind, **details):
    """Append one entry. Never raises: a log that cannot be written must not stop a page or a save."""
    try:
        line = json.dumps(entry(kind, **details), sort_keys=True) + "\n"
        with _lock:
            path = child(home, FILE)
            if path.exists() and path.stat().st_size + len(line.encode()) > LIMIT:
                os.replace(path, child(home, OLDER))
            with open(path, "a", encoding="utf-8") as file:
                file.write(line)
    except Exception:
        return None


def summary(home):
    """Counts and first and last times across both files; None when they cannot be read."""
    found = dict(errors=0, slow=0, first=None, last=None)
    try:
        for name in (OLDER, FILE):
            path = child(home, name)
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                    when = datetime.strptime(item["time"], TIME).replace(tzinfo=timezone.utc)
                    kind = item["kind"]
                except (ValueError, KeyError, TypeError):
                    continue
                found["slow" if kind == "slow" else "errors"] += 1
                found["first"] = min(filter(None, (found["first"], when)))
                found["last"] = max(filter(None, (found["last"], when)))
    except Exception:
        return None
    return found
