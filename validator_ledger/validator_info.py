"""Each validator's public name, website and icon, read from its signed on-chain info. Presentation only:
nothing here feeds a figure. Public Solana RPC, read-only, no key. A problem never raises into the caller."""
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import ipaddress
import json
from pathlib import Path
import shutil
import socket
import tempfile
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .capture import _NoRedirect
from .claims import public_key
from .evidence import check_text, child

RPC = "https://api.mainnet-beta.solana.com"
CONFIG = "Config1111111111111111111111111111111111111"
VOTE_PROGRAM = "Vote111111111111111111111111111111111111111"
INFO_KEY = "Va1idator1nfo111111111111111111111111111111"
USER_AGENT = "ValidatorLedger/0.1 (validator name and icon)"
LIMIT = 2_000_000
CAPS = dict(name=80, website=200, details=300, iconUrl=500)
ICON_LIMIT = 512 * 1024
REDIRECTS = 3
ICON_SECONDS = 30      # for the whole download, redirects included
CHUNK = 16384
FOLDER = "validator-info"
ICON_FILES = {"icon.png": "image/png", "icon.jpg": "image/jpeg", "icon.webp": "image/webp", "icon.gif": "image/gif"}
FIELDS = ("vote", "identity", "name", "website", "details", "icon_url", "icon", "problem", "icon_problem", "read_utc")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _rpc(method, params):
    """One bounded JSON-RPC call. Return (result, raw bytes, request record) or raise ValueError."""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    record = dict(url=RPC, method="POST", params=[method, params], retrieved_utc=_now(), http=None)
    request = Request(RPC, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with build_opener(ProxyHandler({}), _NoRedirect).open(request, timeout=25) as response:
            record["http"] = response.status
            raw = response.read(LIMIT + 1)
    except HTTPError as exc:
        exc.close()
        raise ValueError(f"Solana RPC answered HTTP {exc.code}.") from None
    except (URLError, OSError, HTTPException):
        raise ValueError("Solana RPC could not be reached.") from None
    if len(raw) > LIMIT:
        raise ValueError("Solana RPC sent more data than expected.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError("Solana RPC sent an unreadable answer.") from None
    if not isinstance(data, dict) or "result" not in data or data.get("error"):
        raise ValueError("Solana RPC returned an error.")
    record.update(bytes=len(raw), sha256=sha256(raw).hexdigest())
    return data["result"], raw, record


def _text(config, key):
    value = config.get(key)
    if not isinstance(value, str):
        return None
    value = "".join(c for c in value if c.isprintable()).strip()[:CAPS[key]]
    return value or None


def _shown(value):
    """Published text that the page screen would refuse as credential-like is not shown at all."""
    if not isinstance(value, str):
        return None
    try:
        check_text(value.encode())
    except ValueError:
        return None
    return value


def _signed_by(entry, identity):
    try:
        parsed = entry["account"]["data"]["parsed"]
        keys = parsed["info"]["keys"]
        return (parsed["type"] == "validatorInfo" and len(keys) == 2
                and keys[0] == {"pubkey": INFO_KEY, "signer": False}
                and keys[1] == {"pubkey": identity, "signer": True}
                and isinstance(parsed["info"]["configData"], dict))
    except (KeyError, TypeError):
        return False


NOT_PUBLISHED = "This validator has not published its name or icon."


def lookup(vote):
    """The vote account's current identity and that identity's validator-info record.
    account says what the address is: "vote", "other", "missing", or None when that could not be read."""
    found = dict(account=None, identity=None, name=None, website=None, details=None, icon_url=None,
                 problem=None, failed=False, responses=[])

    def call(name, method, params):
        result, raw, record = _rpc(method, params)
        found["responses"].append((name, raw, record))
        return result

    try:
        account = call("vote-account.json", "getAccountInfo", [vote, {"encoding": "jsonParsed", "commitment": "finalized"}])
        value = account["value"]
        if value is None:
            found["account"] = "missing"
        elif value.get("owner", VOTE_PROGRAM) != VOTE_PROGRAM:
            found["account"] = "other"
            raise TypeError
        identity = public_key(value["data"]["parsed"]["info"]["nodePubkey"])
        found.update(account="vote", identity=identity)
        records = call("validator-info.json", "getProgramAccounts", [CONFIG, {
            "encoding": "jsonParsed", "commitment": "finalized",
            "filters": [{"memcmp": {"offset": 1, "bytes": INFO_KEY}}, {"memcmp": {"offset": 34, "bytes": identity}}]}])
        if not isinstance(records, list):
            raise TypeError
    except ValueError as exc:
        message = str(exc) if str(exc).startswith("Solana RPC") else "Solana RPC returned an unexpected answer."
        return dict(found, problem=message, failed=True)
    except (KeyError, TypeError, AttributeError):
        return dict(found, problem="Solana RPC returned an unexpected answer.", failed=True)
    signed = [entry for entry in records if _signed_by(entry, identity)]
    if not signed:
        return dict(found, problem=NOT_PUBLISHED)
    if len(signed) > 1:
        return dict(found, problem="More than one validator info record names this identity, so none is shown.")
    config = signed[0]["account"]["data"]["parsed"]["info"]["configData"]
    published = dict(name=_text(config, "name"), website=_text(config, "website"),
                     details=_text(config, "details"), icon_url=_text(config, "iconUrl"))
    shown = {key: _shown(value) for key, value in published.items()}
    if shown != published:
        found["problem"] = "Some published text looks like a password or key, so it is not shown."
    return dict(found, **shown)


def check(vote):
    """What an address is, before a validator is added: "vote", "other", "missing" or "unreachable".
    name_read is False when the published name could not be read, which is not the same as having none."""
    found = lookup(vote)
    return dict(state=found["account"] or "unreachable", name=_shown(found["name"]), identity=found["identity"],
                name_read=not found["failed"] and found["problem"] in (None, NOT_PUBLISHED))


def _addresses(host):
    return [info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)]


def _public(host):
    """Every address the host resolves to is on the public internet."""
    try:
        addresses = _addresses(host)
        return bool(addresses) and all(ipaddress.ip_address(a.split("%", 1)[0]).is_global for a in addresses)
    except (OSError, ValueError, UnicodeError):
        return False


def _read_bounded(response, deadline):
    """Read in chunks until the end, just past ICON_LIMIT, or the deadline (then TimeoutError).
    A socket timeout alone would let a server that trickles bytes hold the fetch open for days."""
    chunks, total = [], 0
    while total <= ICON_LIMIT:
        if monotonic() > deadline:
            raise TimeoutError("Icon download deadline passed")
        chunk = response.read(CHUNK)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _open(url, deadline):
    """One GET without following redirects. Return (status, headers, body cut just past ICON_LIMIT)."""
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Icon download deadline passed")
    request = Request(url, headers={"Accept": "image/png,image/jpeg,image/webp,image/gif", "User-Agent": USER_AGENT})
    try:
        with build_opener(ProxyHandler({}), _NoRedirect).open(request, timeout=min(20, remaining)) as response:
            return response.status, dict(response.headers), _read_bounded(response, deadline)
    except HTTPError as exc:
        headers = dict(exc.headers or {})
        exc.close()
        return exc.code, headers, b""


def _image_type(body):
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if body.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def fetch_icon(url):
    """Return (image bytes, type) or (None, a short reason). Only https, public hosts, up to three redirects."""
    deadline = monotonic() + ICON_SECONDS
    for _ in range(REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return None, "The icon link is not an https address."
        if not _public(parts.hostname):
            return None, "The icon is on a private or unknown address."
        try:
            status, headers, body = _open(url, deadline)
        except TimeoutError:
            return None, "The icon download took too long."
        except (URLError, OSError, HTTPException, ValueError):
            return None, "The icon could not be downloaded."
        if status in (301, 302, 303, 307, 308):
            location = {k.lower(): v for k, v in headers.items()}.get("location")
            if not location:
                return None, "The icon could not be downloaded."
            url = urljoin(url, location)
            continue
        if status != 200:
            return None, f"The icon site answered HTTP {status}."
        if len(body) > ICON_LIMIT:
            return None, "The icon is larger than 512 KB."
        mime = _image_type(body)
        if not mime:
            return None, "The icon is not a PNG, JPEG, WebP or GIF image."
        return body, mime
    return None, "The icon link redirects too many times."


def _write(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def _tidy(root, target):
    """Clear what an interrupted save left behind; an earlier cache moved aside comes back if none is in place."""
    for folder in sorted(root.glob(".validator-info-*")):
        if folder.is_symlink() or not folder.is_dir():
            continue
        aside = folder / FOLDER
        if folder.name.startswith(".validator-info-old-") and aside.is_dir() and not target.exists():
            aside.rename(target)
        shutil.rmtree(folder, ignore_errors=True)


def _save(root, vote, found, icon, mime, icon_problem):
    """Write the new cache beside the old one, then swap them, so a reader never sees half of either."""
    target = child(root, FOLDER)
    _tidy(root, target)
    staging = Path(tempfile.mkdtemp(prefix=".validator-info-", dir=root))
    previous = None
    try:
        raw = staging / "raw"
        raw.mkdir(mode=0o700)
        for name, body, request in found["responses"]:
            _write(raw / name, body)
        _write(raw / "requests.json", (json.dumps({name: request for name, _, request in found["responses"]},
                                                  sort_keys=True, indent=2) + "\n").encode())
        icon_name = next((name for name, kind in ICON_FILES.items() if kind == mime), None) if icon else None
        if icon_name:
            _write(staging / icon_name, icon)
        saved = dict(vote=vote, identity=found["identity"], name=found["name"], website=found["website"],
                     details=found["details"], icon_url=found["icon_url"], icon=icon_name, problem=found["problem"],
                     icon_problem=icon_problem, read_utc=_now())
        _write(staging / "info.json", (json.dumps(saved, sort_keys=True, indent=2) + "\n").encode())
        if target.exists():
            previous = Path(tempfile.mkdtemp(prefix=".validator-info-old-", dir=root))
            target.rename(previous / FOLDER)
        staging.rename(target)
        if previous:
            shutil.rmtree(previous)
        return saved
    except BaseException:
        if previous and not target.exists() and (previous / FOLDER).is_dir():
            (previous / FOLDER).rename(target)          # put the earlier cache back
        for folder in (staging, previous):
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
        raise


def refresh(root, vote):
    """Read the validator's info and icon and cache them in its folder. Never raises.
    On failure the previous cache stays and the answer carries refresh_problem."""
    root = Path(root)
    try:
        found = lookup(vote)
        if found["failed"]:
            return dict(read(root, vote=vote) or {}, refresh_problem=found["problem"])
        icon, mime, icon_problem = None, None, None
        if found["icon_url"]:
            icon, detail = fetch_icon(found["icon_url"])
            mime, icon_problem = (detail, None) if icon else (None, detail)
            if not icon:
                # The same link failed this time: keep the icon it gave before.
                previous = read(root, vote=vote)
                if previous and previous["icon_url"] == found["icon_url"]:
                    icon, mime = icon_file(root, vote=vote) or (None, None)
        return _save(root, vote, found, icon, mime, icon_problem)
    except Exception:
        try:
            previous = read(root, vote=vote)
        except Exception:
            previous = None
        return dict(previous or {}, refresh_problem="The validator info could not be read.")


def read(root, *, vote=None):
    """The cached info, or None. With vote, only a cache made for that vote account."""
    try:
        saved = json.loads(child(child(Path(root), FOLDER), "info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict) or set(saved) != set(FIELDS) or (vote and saved["vote"] != vote):
        return None
    if saved["icon"] not in (None, *ICON_FILES):
        return None
    return dict(saved, **{key: _shown(saved[key]) for key in ("name", "website", "details", "icon_url")})


def icon_file(root, *, vote=None):
    """The cached icon as (bytes, type), or None."""
    saved = read(root, vote=vote)
    if not saved or not saved["icon"]:
        return None
    try:
        return child(child(Path(root), FOLDER), saved["icon"]).read_bytes(), ICON_FILES[saved["icon"]]
    except (OSError, ValueError):
        return None
