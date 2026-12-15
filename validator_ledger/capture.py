"""Freeze a bounded pair of vote-specific SVT observations."""
import hashlib
import json
import re
import shutil
import tempfile
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .onchain import VOTE
from .claims import public_key
from .evidence import screen_evidence

BASE = "https://api.validators.svt.one"
MAX_EPOCHS = 100
BUNDLE_NAME = re.compile(r"m02-svt-[0-9]+-[0-9]+-[a-zA-Z0-9_-]{8}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def urls(first, last, authenticated=False, vote=VOTE):
    public_key(vote)
    if type(first) is not int or type(last) is not int or not 0 <= first <= last < 2**31:
        raise ValueError("Invalid public epoch bounds")
    count = last - first + 1
    if count > MAX_EPOCHS:
        raise ValueError(f"Capture at most {MAX_EPOCHS} epochs at once")
    if authenticated:
        from .svt import ORIGIN
        return {"history.body": f"{ORIGIN}/validators-history/{vote}?network=mainnet&last_epoch={last}&epoch_count={count}",
                "epochs.body": f"{ORIGIN}/epochs/mainnet?epochs={first}-{last + 1}"}
    query = urlencode(dict(network="mainnet", vote_id=vote, epoch_count=count, epoch_from=last))
    return {
        "history.body": f"{BASE}/validators-history/history?{query}",
        "epochs.body": f"{BASE}/epochs/mainnet?epochs={first}-{last + 1}",
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _save_receipt(folder, receipt):
    data = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    pending = folder / "manifest.partial"
    pending.write_bytes(data)
    pending.replace(folder / "manifest.json")
    return data


def capture(root, first_epoch, last_epoch, authenticated=False, vote=VOTE):
    from .providers import _history, _starts

    targets = urls(first_epoch, last_epoch, authenticated, vote)
    if authenticated:
        from .svt import authenticated_get, required_key
        key = required_key()
    root = Path(root).expanduser().resolve()
    if any((p / ".git").exists() for p in (root, *root.parents)):
        raise ValueError("Choose an archive outside Git")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"m02-svt-{first_epoch}-{last_epoch}-", dir=root))
    receipt = {"version": 2 if authenticated else 1, "first_epoch": first_epoch, "last_epoch": last_epoch, "files": {}}
    opener = build_opener(_NoRedirect)
    for name, url in targets.items():
        retrieved = datetime.now(timezone.utc).isoformat()
        record = {"method": "GET", "url": url, "retrieved_utc": retrieved, "http": None}
        receipt["files"][name] = record
        _save_receipt(folder, receipt)
        if authenticated:
            status, body = authenticated_get(url, key)
            if body is None:
                record["http"] = status
                _save_receipt(folder, receipt)
                raise ValueError(f"SVT request failed (HTTP {status})")
        else:
            try:
                response = opener.open(Request(url, headers={"Accept": "application/json"}), timeout=30)
            except HTTPError as exc:
                response = exc
            except (URLError, TimeoutError):
                raise ValueError("Public history request failed.") from None
            with response:
                status = response.status
                if status != 200:
                    record["http"] = status
                    _save_receipt(folder, receipt)
                    raise ValueError(f"Unsuccessful public history request (HTTP {status})")
                try:
                    body = response.read(2_000_001)
                except (OSError, HTTPException):
                    raise ValueError("Incomplete public GET.") from None
                if len(body) > 2_000_000:
                    raise ValueError("Response exceeds bounded capture size")
        try:
            screen_evidence(body)
            if status == 200:
                if name == "history.body":
                    list(_history(body, folder.name + "/" + name, vote, first_epoch, last_epoch))
                else:
                    _starts(body, first_epoch, last_epoch)
        except (ValueError, KeyError, TypeError, OSError, EOFError):
            shutil.rmtree(folder)
            raise ValueError("Historical response failed admission.") from None
        (folder / name).write_bytes(body)
        record.update(http=status, bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
        manifest = _save_receipt(folder, receipt)
    if any(r["http"] != 200 for r in receipt["files"].values()):
        raise ValueError(f"Unsuccessful GET archived in {folder.name}")
    return folder.name, hashlib.sha256(manifest).hexdigest()
