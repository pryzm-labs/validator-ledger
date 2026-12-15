import io
import json
import secrets
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler

import pytest

from scripts.check_privacy import inspect_body
from validator_ledger import svt


def test_configuration_precedence(tmp_path, monkeypatch):
    file_value, process_value = secrets.token_urlsafe(), secrets.token_urlsafe()
    name = "SVT_API_KEY"
    monkeypatch.delenv(name, raising=False)
    assert svt.credential(tmp_path) is None
    (tmp_path/".env").write_text(f"{name}={file_value}\n")
    assert svt.credential(tmp_path) == file_value
    monkeypatch.setenv(name, process_value)
    assert svt.credential(tmp_path) == process_value
    monkeypatch.setenv(name, "")
    assert not svt.credential(tmp_path)
    for data in (f"{name}={file_value}", json.dumps({"Authorization": "Bearer " + process_value})):
        with pytest.raises(SystemExit) as exc:
            inspect_body("synthetic", data.encode())
        assert file_value not in str(exc.value) and process_value not in str(exc.value)


@pytest.mark.parametrize("behavior", ["ok", "echo", "transport"])
def test_the_key_goes_only_to_the_svt_origin_and_never_into_results(monkeypatch, capsys, behavior):
    key = secrets.token_urlsafe()
    urls = []

    class Response(io.BytesIO):
        status = 200

    class Opener:
        def open(self, request, timeout):
            assert request.get_header("Authorization") == "Bearer " + key
            assert key not in request.full_url and "Authorization" not in request.headers
            urls.append(request.full_url)
            if behavior == "transport":
                raise URLError(key)
            return Response(json.dumps({"data": [key] if behavior == "echo" else []}).encode())

    def opener(proxy, handler):
        assert issubclass(handler, HTTPRedirectHandler)
        assert handler().redirect_request(None, None, 302, None, None, "https://example.invalid") is None
        return Opener()

    monkeypatch.setattr(svt, "build_opener", opener)
    with pytest.raises(ValueError):
        svt.authenticated_get("https://api.svt.one.example.invalid/", key)
    assert not urls                       # another host is refused before any request
    url = svt.ORIGIN + "/validators-history/example"
    if behavior == "ok":
        status, body = svt.authenticated_get(url, key)
        assert status == 200 and key.encode() not in body
    else:
        with pytest.raises(ValueError) as exc:
            svt.authenticated_get(url, key)
        assert key not in str(exc.value)
    assert urls == [url]
    assert key not in str(capsys.readouterr())


@pytest.mark.reads_keys
@pytest.mark.parametrize("name", ["SVT_API_KEY", "BIRDEYE_API_KEY"])
def test_keys_are_read_from_the_project_env_file(tmp_path, monkeypatch, name):
    from validator_ledger import practical_market_prices
    project = tmp_path / "checkout"
    (project / "validator_ledger").mkdir(parents=True)
    (project / "pyproject.toml").write_text("")
    for module in ("svt", "practical_market_prices", "dashboard"):
        (project / "validator_ledger" / f"{module}.py").write_text("")
    value = secrets.token_urlsafe()
    (project / ".env").write_text(f"{name}={value}\n")
    for key in ("SVT_API_KEY", "BIRDEYE_API_KEY", "BIRD_EYE_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    # The lookup starts from the installed package, which here is the stand-in checkout.
    monkeypatch.setattr(svt, "__file__", str(project / "validator_ledger" / "svt.py"))
    monkeypatch.setattr(practical_market_prices, "__file__", str(project / "validator_ledger" / "practical_market_prices.py"))
    read = svt.credential if name == "SVT_API_KEY" else practical_market_prices.credential
    assert read() == value


def _history_run(tmp_path, monkeypatch, key, keyed_capture_fails):
    """Run the real revenue fetch for one epoch with every request stubbed; return the capture calls."""
    from validator_ledger import capture, practical_revenue_sources as source
    from tests.public_accounts import VOTE

    lookup = json.dumps({"data": [{"epoch": 800, "startTime": "2000-01-01T00:00:00Z",
                                   "endTime": "2100-01-01T00:00:00Z"}]}).encode()
    monkeypatch.setattr(source, "_get", lambda url: (200, lookup) if "epoch-by-timestamp" in url else (404, None))
    monkeypatch.setattr(svt, "credential", lambda *a: key)
    calls = []

    def fake_capture(root, low, high, authenticated=False, vote=None):
        calls.append(authenticated)
        if authenticated and keyed_capture_fails:
            raise ValueError("SVT request failed (HTTP 401)")
        return None

    monkeypatch.setattr(capture, "capture", fake_capture)
    source.capture_history(tmp_path, VOTE, "2025-03", "2025-03")
    return calls


def test_a_missing_svt_key_never_falls_back_to_the_public_history(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="SVT authentication is not configured"):
        _history_run(tmp_path, monkeypatch, None, keyed_capture_fails=False)


def test_a_failed_keyed_request_retries_the_public_history(tmp_path, monkeypatch):
    assert _history_run(tmp_path, monkeypatch, "stand-in", keyed_capture_fails=True) == [True, False]
