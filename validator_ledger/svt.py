"""Small read-only qualification of SVT's documented Bearer API."""
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from http.client import HTTPException

from dotenv import dotenv_values

from .capture import _NoRedirect, _save_receipt
from .evidence import private_root, screen_evidence

ORIGIN = "https://api.svt.one"


def credential(project=None):
    if "SVT_API_KEY" in os.environ:
        value = os.environ["SVT_API_KEY"]
    else:
        if project is None:
            # Editable installs and a wheel invoked from this project both work.
            candidates = (Path(__file__).resolve().parents[1], Path.cwd(), *Path.cwd().parents)
            project = next((p for p in candidates if (p / "validator_ledger/dashboard.py").is_file()
                            and (p / "pyproject.toml").is_file()), None)
            if project is None:
                return None
        path = project / ".env"
        if path.is_symlink():
            raise ValueError("Unexpected environment file symlink")
        value = dotenv_values(path, interpolate=False).get("SVT_API_KEY")
    if value and not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", value):
        raise ValueError("Invalid SVT authentication configuration")
    return value


def authenticated_get(url, key):
    """The sole transport for credentials. Never follow redirects or use proxy settings."""
    if not url.startswith(ORIGIN + "/"):
        raise ValueError("Unexpected authenticated origin")
    opener = build_opener(ProxyHandler({}), _NoRedirect)
    req = Request(url, headers={"Accept": "application/json", "User-Agent": "ValidatorLedger/0.1 (public historical research)"})
    req.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with opener.open(req, timeout=25) as response:
            status = response.status
            body = response.read(2_000_001)
        if status != 200 or len(body) > 2_000_000 or key.encode() in body or re.search(
                rb'(?i)authorization|bearer\s+|access_token|api[_-]?key', body):
            raise ValueError("Response withheld")
        screen_evidence(body)
        decoded = json.loads(body)
        if key in json.dumps(decoded) or not isinstance(decoded.get("data"), list):
            raise ValueError("Invalid response")
    except HTTPError as exc:
        status = exc.code
        exc.close()
        return status, None
    except (URLError, OSError, AttributeError, ValueError, HTTPException):
        raise ValueError("SVT request failed or response withheld") from None
    return status, body


def required_key():
    key = credential()
    if not key:
        raise ValueError("SVT authentication is not configured")
    return key


