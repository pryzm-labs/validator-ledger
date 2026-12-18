"""Private folders, screened evidence files and the pinned public captures the dashboard replays."""
from contextlib import contextmanager
from contextvars import ContextVar
import gzip
import io
import json
import os
import posixpath
import re
import sys
import tempfile
import time
import zlib
from pathlib import Path

from . import onchain



def app_data(platform=sys.platform, env=os.environ, home=None):
    """The app's own data folder: Application Support on macOS, local AppData on Windows, the XDG data folder elsewhere."""
    home = home or Path.home()
    if platform == "darwin":
        return home / "Library/Application Support/Validator Ledger"
    if platform == "win32":   # local, not roaming: the workspace stays on this computer
        return Path(env.get("LOCALAPPDATA") or home / "AppData/Local") / "Validator Ledger"
    xdg = env.get("XDG_DATA_HOME", "")
    return (Path(xdg) if posixpath.isabs(xdg) else home / ".local/share") / "validator-ledger"


WINDOWS = os.name == "nt"
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)   # Windows has no symlink flag; ``child`` still refuses a symlink
FOLDER_LOCK = ".dashboard.lock"           # Windows only: a folder can't be locked there, so a file in it is locked instead
LOCKED_BYTE = 2 ** 30


@contextmanager
def file_lock(path, *, wait=True):
    """Hold an exclusive lock on the file at ``path``, made if missing. Without ``wait`` a held lock raises
    BlockingIOError at once."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | NOFOLLOW, 0o600)
    try:
        if WINDOWS:
            import msvcrt
            while True:
                try:
                    # Windows refuses reads of a locked range, so lock one byte far past the end of a file that
                    # is never written: copying or reading it still works while the lock is held.
                    os.lseek(fd, LOCKED_BYTE, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if not wait:
                        raise BlockingIOError("The file is locked") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                os.lseek(fd, LOCKED_BYTE, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            yield
    finally:
        os.close(fd)


def owner_only(folder):
    """True unless others can open ``folder``. On Windows a user's local AppData is private by the system's own
    permissions, which mode bits don't show, so the check is left to them."""
    return WINDOWS or not Path(folder).stat().st_mode & 0o077


def empty_folder(folder):
    """True when ``folder`` holds nothing, or only a lock file a Windows dashboard left when it stopped abruptly."""
    return all(entry.name == FOLDER_LOCK for entry in Path(folder).iterdir())


@contextmanager
def folder_lock(folder):
    """Hold ``folder`` for one dashboard, or raise BlockingIOError when another holds it. On macOS and Linux the
    folder itself is locked; on Windows a lock file in it, removed again so a folder made for nothing stays empty."""
    if WINDOWS:
        path = Path(folder) / FOLDER_LOCK
        with file_lock(path, wait=False):
            yield
        try:
            path.unlink()
        except OSError:   # another dashboard has it open and is about to hold it
            pass
        return
    import fcntl
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


PUBLIC_ARCHIVE = app_data() / "public-research"
REVENUE = "revenue-20261202b"
BOUNDARIES = "independent-commission-review-20261202/earned-utc"
PINS = {
    REVENUE: "79977da3e4abab7165f9063ce5cb53e739985d97e98879068613d46a5de732bc",
    BOUNDARIES: "2f884c27ae581359356f99b2a26c7f7e7de650766e2679441aaae88150f1ae8d",
}


# Scan the raw bytes of each input, including plain text embedded in PDFs.
CREDENTIAL_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    rb"""(?:SVT_API_KEY|x-api-key)["']?\s*[:=]\s*["']?[^\s"'\x60{},#]+""",
    rb"""authorization["']?\s*:\s*["']?(?:bearer|basic)\s+""",
    rb"[?&](?:api[_-]?key|access_token|auth_token)=[^\s&<>]+",
    rb"https?://[^/\s@]+:[^/\s@]+@",
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    rb"\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+",
    rb"""(?:mnemonic|seed phrase)\s*[:=]\s*["']?(?:[a-z]{3,8} ){11}[a-z]{3,8}\b""",
    rb"\[(?:\s*\d{1,3}\s*,){63}\s*\d{1,3}\s*\]",
))

_API_CREDENTIAL = re.compile(
    rb"""(?ix)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|client_secret)
    ["']?\s*[:=]\s*["']?[^\s"'{`},#]+|\bBearer\s+[-a-z0-9._~+/=]{6,}"""
)


class AdmissionError(ValueError):
    """Fixed diagnostic safe for a rejected source or upload."""


def check_text(body):
    lower = body.lower()
    # Fast literal gates keep multi-megabyte public block records inexpensive.
    markers = (b"api_key", b"api-key", b"apikey", b"access_token", b"access-token", b"accesstoken",
               b"refresh_token", b"refresh-token", b"refreshtoken", b"password", b"client_secret", b"bearer")
    gates = ((b"svt_api_key", b"x-api-key"), (b"authorization",), (b"?api", b"&api", b"access_token", b"auth_token"),
             (b"http://", b"https://"), (b"private key",), (b"eyj",), (b"mnemonic", b"seed phrase"), (b"[",))
    if (any(k in lower for k in markers) and _API_CREDENTIAL.search(body)) or any(
            any(k in lower for k in keys) and pattern.search(body)
            for pattern, keys in zip(CREDENTIAL_PATTERNS, gates)):
        raise AdmissionError("Credential-like material detected. Its contents were withheld.")


def screen_evidence(data):
    check_text(data)
    if data.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                content = stream.read(32_000_001)
        except (OSError, EOFError, zlib.error) as exc:   # corrupt or cut short: refused like any bad evidence
            raise AdmissionError("Unreadable compressed evidence") from exc
        if len(content) > 32_000_000:
            raise AdmissionError("Oversized compressed evidence")
        check_text(content)


_pending = ContextVar("pending_admission", default=None)


@contextmanager
def admission():
    """Publish a validated input set only when the complete admission succeeds."""
    if _pending.get() is not None:
        yield
        return
    pending = {}
    token = _pending.set(pending)
    try:
        yield
        for path, data in pending.items():
            _publish_blob(path, data)
    finally:
        _pending.reset(token)


def private_root(path):
    root = path.expanduser().resolve()
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Choose a private root outside Git")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not owner_only(root):
        raise ValueError("Choose a dedicated owner-only private root (mode 0700)")
    return root


def child(parent, name):
    if not name or Path(name).name != name or name in {".", ".."} or "\\" in name:
        raise ValueError("Unexpected private file path")
    path = parent / name
    if path.is_symlink():
        raise ValueError("Unexpected symlink in private output")
    return path


def checked_blob(raw, source, expected):
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("Invalid evidence digest")
    target = child(raw, expected)
    pending = _pending.get()
    if source is None and pending is not None and target in pending:
        return pending[target]
    data = (source if source is not None else target).read_bytes()
    if onchain.digest(data) != expected:
        raise ValueError("Frozen evidence digest mismatch: " + expected)
    if expected not in _screened:
        screen_evidence(data)
        if len(_screened) >= 4096:
            _screened.clear()
        _screened.add(expected)
    if target.exists():
        if source is not None and onchain.digest(target.read_bytes()) != expected:
            raise ValueError("Stored evidence digest mismatch: " + expected)
    elif pending is None:
        _publish_blob(target, data)
    else:
        pending[target] = data
    return data


# Digests are checked against the bytes on every read. Cache only the screening verdict.
_screened = set()


def _publish_blob(target, data):
    """Write ``data`` once at ``target`` and make it read-only. An existing file must already hold the same bytes."""
    fd, name = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(data)
        try:
            os.link(name, target)   # never replaces a file already there
        except FileExistsError:
            if target.is_symlink() or target.read_bytes() != data:
                raise ValueError("Conflicting evidence at frozen digest")
            return
    finally:
        os.unlink(name)   # before the file is read-only, which Windows wouldn't delete
    os.chmod(target, 0o400)


class FrozenEvidence:
    rpc = onchain.Archive.rpc

    def __init__(self, root, archive, *, pins=PINS):
        self.raw = child(root, "raw")
        self.raw.mkdir(mode=0o700, exist_ok=True)
        self.archive = archive
        self.records = {}
        self.used = {}
        for bundle, pin in pins.items():
            body = self.read_blob(bundle, "manifest.jsonl", pin)
            for line in body.splitlines():
                record = json.loads(line)
                name = record.get("name", Path(record["file"]).stem)
                self.records[name] = (bundle, record)

    def read_blob(self, bundle, filename, digest):
        source = None
        if self.archive is not None:
            path = Path(bundle) / filename
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unexpected archive path")
            source = self.archive
            for name in path.parts:
                source = child(source, name)
        return checked_blob(self.raw, source, digest)

    def read(self, name):
        bundle, record = self.records[name]
        data = self.read_blob(bundle, record["file"], record["sha256"])
        onchain.require(len(data) == record["bytes"] and record["http"] == "200"
                    and record.get("curl_exit", 0) == 0, "Incomplete frozen record")
        self.used[name] = {"bundle": bundle, **record}
        if data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)
        return json.loads(data)

    def fetch(self, name, url, payload=None):
        _, record = self.records[name]
        onchain.require((record["url"], record["request"]) == (url, payload), "Unexpected frozen request")
        return self.read(name)

    def boundary(self, slot):
        name = str(slot)
        _, record = self.records[name]
        req = json.loads(record["request_body"])
        onchain.require(record["url"] == onchain.RPC and req["method"] == "getBlockTime"
                    and req["params"] == [slot], "Unexpected boundary request")
        return onchain.utc(self.read(name)["result"])
