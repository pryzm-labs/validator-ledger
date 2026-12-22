"""Each validator's public name, website and icon, from its signed on-chain info. Every request is stubbed."""
import hashlib
import json
import os

import pytest

from tests.public_accounts import VOTE, WALLET
from validator_ledger import validator_info as info

IDENTITY = WALLET          # any public address stands in for the identity
INFO_KEY = "Va1idator1nfo111111111111111111111111111111"
CONFIG = "Config1111111111111111111111111111111111111"


def record(identity=IDENTITY, **config):
    data = dict(name="Example validator", website="https://example.org", details="Runs nodes.",
                iconUrl="https://images.example.org/v.png")
    data.update(config)
    return {"pubkey": "x", "account": {"data": {"parsed": {"type": "validatorInfo", "info": {
        "configData": {k: v for k, v in data.items() if v is not None},
        "keys": [{"pubkey": INFO_KEY, "signer": False}, {"pubkey": identity, "signer": True}]}}}}}


def answers(monkeypatch, records, calls=None):
    vote_account = {"value": {"data": {"parsed": {"info": {"nodePubkey": IDENTITY}}}}}

    def rpc(method, params):
        if calls is not None:
            calls.append((method, params))
        result = vote_account if method == "getAccountInfo" else records
        if isinstance(result, Exception):
            raise result
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
        return result, raw, dict(url=info.RPC, method="POST", params=[method, params], http=200,
                                 bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(info, "_rpc", rpc)


def test_lookup_reads_identity_then_its_info(monkeypatch):
    calls = []
    answers(monkeypatch, [record()], calls)
    found = info.lookup(VOTE)
    assert (found["identity"], found["name"], found["website"], found["details"], found["icon_url"], found["problem"]) == (
        IDENTITY, "Example validator", "https://example.org", "Runs nodes.", "https://images.example.org/v.png", None)
    assert [c[0] for c in calls] == ["getAccountInfo", "getProgramAccounts"] and calls[0][1][0] == VOTE
    program, options = calls[1][1]
    assert program == CONFIG and options["filters"] == [{"memcmp": {"offset": 1, "bytes": INFO_KEY}},
                                                         {"memcmp": {"offset": 34, "bytes": IDENTITY}}]
    assert [name for name, _, _ in found["responses"]] == ["vote-account.json", "validator-info.json"]


def test_no_info_record_is_missing_not_an_error(monkeypatch):
    answers(monkeypatch, [])
    found = info.lookup(VOTE)
    assert found["identity"] == IDENTITY and found["name"] is None and not found["failed"]
    assert found["problem"] == "This validator has not published its name or icon."


def test_two_records_are_a_conflict(monkeypatch):
    answers(monkeypatch, [record(), record(name="Other")])
    found = info.lookup(VOTE)
    assert found["name"] is None and found["icon_url"] is None and not found["failed"]
    assert found["problem"] == "More than one validator info record names this identity, so none is shown."


def test_a_record_not_signed_by_the_identity_is_ignored(monkeypatch):
    unsigned = record()
    unsigned["account"]["data"]["parsed"]["info"]["keys"][1]["signer"] = False
    answers(monkeypatch, [unsigned])
    assert info.lookup(VOTE)["name"] is None


def test_name_and_details_are_capped_and_cleaned(monkeypatch):
    answers(monkeypatch, [record(name="N" * 81, details="d\u0000" * 200, website=12)])
    found = info.lookup(VOTE)
    assert found["name"] == "N" * 80 and found["details"] == "d" * 200 and found["website"] is None


def test_an_unreachable_rpc_is_a_failure(monkeypatch):
    answers(monkeypatch, ValueError("Solana RPC could not be reached."))
    found = info.lookup(VOTE)
    assert found["failed"] and found["problem"] == "Solana RPC could not be reached."


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
PUBLIC = {"images.example.org": ["93.184.215.14"], "cdn.example.net": ["2606:4700::6810:84e5"],
          "loopback.example": ["127.0.0.1"], "lan.example": ["10.0.0.1"], "metadata.example": ["169.254.169.254"],
          "v6-loopback.example": ["::1"], "mixed.example": ["93.184.215.14", "192.168.1.2"]}


def serve(monkeypatch, pages):
    """pages: url -> (status, headers, body). Unknown hosts don't resolve."""
    opened = []

    def addresses(host):
        if host not in PUBLIC:
            raise OSError("unknown host")
        return PUBLIC[host]

    def open_url(url, deadline):
        opened.append(url)
        return pages[url]
    monkeypatch.setattr(info, "_addresses", addresses)
    monkeypatch.setattr(info, "_open", open_url)
    return opened


def test_a_png_from_a_public_https_host_is_accepted(monkeypatch):
    serve(monkeypatch, {"https://images.example.org/v.png": (200, {}, PNG)})
    assert info.fetch_icon("https://images.example.org/v.png") == (PNG, "image/png")


@pytest.mark.parametrize("body, mime", [
    (b"\xff\xd8\xff\xe0" + b"\x00" * 20, "image/jpeg"),
    (b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 20, "image/webp"),
    (b"GIF89a" + b"\x00" * 20, "image/gif")], ids=["jpeg", "webp", "gif"])
def test_jpeg_webp_and_gif_are_accepted(monkeypatch, body, mime):
    serve(monkeypatch, {"https://cdn.example.net/v": (200, {}, body)})
    assert info.fetch_icon("https://cdn.example.net/v") == (body, mime)


@pytest.mark.parametrize("url, reason", [
    ("http://images.example.org/v.png", "The icon link is not an https address."),
    ("ftp://images.example.org/v.png", "The icon link is not an https address."),
    ("https://loopback.example/v.png", "The icon is on a private or unknown address."),
    ("https://lan.example/v.png", "The icon is on a private or unknown address."),
    ("https://metadata.example/v.png", "The icon is on a private or unknown address."),
    ("https://v6-loopback.example/v.png", "The icon is on a private or unknown address."),
    ("https://mixed.example/v.png", "The icon is on a private or unknown address."),
    ("https://nowhere.example/v.png", "The icon is on a private or unknown address."),
    ("https://127.0.0.1/v.png", "The icon is on a private or unknown address.")])
def test_unsafe_links_are_refused_before_any_request(monkeypatch, url, reason):
    opened = serve(monkeypatch, {})
    monkeypatch.setitem(PUBLIC, "127.0.0.1", ["127.0.0.1"])
    assert info.fetch_icon(url) == (None, reason) and opened == []


def test_a_redirect_to_a_private_address_is_refused(monkeypatch):
    opened = serve(monkeypatch, {"https://images.example.org/v.png": (302, {"Location": "https://metadata.example/x"}, b"")})
    assert info.fetch_icon("https://images.example.org/v.png") == (None, "The icon is on a private or unknown address.")
    assert opened == ["https://images.example.org/v.png"]


def test_up_to_three_redirects_are_followed(monkeypatch):
    hop = "https://images.example.org/{}"
    pages = {hop.format(n): (301, {"location": hop.format(n + 1)}, b"") for n in range(3)}
    pages[hop.format(3)] = (200, {}, PNG)
    serve(monkeypatch, pages)
    assert info.fetch_icon(hop.format(0)) == (PNG, "image/png")
    pages[hop.format(3)] = (302, {"Location": hop.format(4)}, b"")
    pages[hop.format(4)] = (200, {}, PNG)
    assert info.fetch_icon(hop.format(0)) == (None, "The icon link redirects too many times.")


@pytest.mark.parametrize("body, reason", [
    (b'<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>', "The icon is not a PNG, JPEG, WebP or GIF image."),
    (b"<!doctype html><title>x</title>", "The icon is not a PNG, JPEG, WebP or GIF image."),
    (b"\x89PNG\r\n\x1a\n" + b"\x00" * (512 * 1024 - 7), "The icon is larger than 512 KB.")], ids=["svg", "html", "oversized"])
def test_svg_html_and_oversized_files_are_refused(monkeypatch, body, reason):
    serve(monkeypatch, {"https://images.example.org/v.png": (200, {}, body)})
    assert info.fetch_icon("https://images.example.org/v.png") == (None, reason)


def test_an_error_status_is_reported(monkeypatch):
    serve(monkeypatch, {"https://images.example.org/v.png": (404, {}, b"")})
    assert info.fetch_icon("https://images.example.org/v.png") == (None, "The icon site answered HTTP 404.")


def ready(monkeypatch, records, icon=(200, {}, PNG)):
    answers(monkeypatch, records)
    serve(monkeypatch, {"https://images.example.org/v.png": icon})


def test_refresh_caches_the_info_icon_and_original_responses(tmp_path, monkeypatch):
    ready(monkeypatch, [record()])
    saved = info.refresh(tmp_path, VOTE)
    assert saved == info.read(tmp_path)
    assert (saved["vote"], saved["identity"], saved["name"], saved["icon"], saved["problem"], saved["icon_problem"]) == (
        VOTE, IDENTITY, "Example validator", "icon.png", None, None)
    assert saved["read_utc"] and info.icon_file(tmp_path) == (PNG, "image/png")
    folder = tmp_path / "validator-info"
    requests = json.loads((folder / "raw" / "requests.json").read_text())
    for name in ("vote-account.json", "validator-info.json"):
        raw = (folder / "raw" / name).read_bytes()
        assert requests[name]["sha256"] == hashlib.sha256(raw).hexdigest()
        assert requests[name]["url"] == info.RPC
    if os.name != "nt":   # mode bits mean nothing on Windows
        assert oct(folder.stat().st_mode & 0o777) == "0o700"


def test_a_refused_icon_is_recorded_as_missing(tmp_path, monkeypatch):
    ready(monkeypatch, [record()], icon=(200, {}, b"<svg/>"))
    saved = info.refresh(tmp_path, VOTE)
    assert saved["name"] == "Example validator" and saved["icon"] is None and info.icon_file(tmp_path) is None
    assert saved["icon_problem"] == "The icon is not a PNG, JPEG, WebP or GIF image."


def test_a_failed_refresh_keeps_the_previous_cache(tmp_path, monkeypatch):
    ready(monkeypatch, [record()])
    first = info.refresh(tmp_path, VOTE)
    answers(monkeypatch, ValueError("Solana RPC could not be reached."))
    again = info.refresh(tmp_path, VOTE)
    assert again == dict(first, refresh_problem="Solana RPC could not be reached.")
    assert info.read(tmp_path) == first and info.icon_file(tmp_path) == (PNG, "image/png")


def test_a_failed_first_refresh_saves_nothing(tmp_path, monkeypatch):
    answers(monkeypatch, ValueError("Solana RPC could not be reached."))
    assert info.refresh(tmp_path, VOTE)["refresh_problem"] == "Solana RPC could not be reached."
    assert info.read(tmp_path) is None


def test_refresh_never_raises(tmp_path, monkeypatch):
    def broken(*a):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(info, "lookup", broken)
    assert info.refresh(tmp_path, VOTE)["refresh_problem"] == "The validator info could not be read."


def test_a_cache_for_another_validator_is_not_read(tmp_path, monkeypatch):
    ready(monkeypatch, [record()])
    info.refresh(tmp_path, VOTE)
    assert info.read(tmp_path, vote=WALLET) is None and info.read(tmp_path, vote=VOTE)["name"]


def test_text_that_looks_like_a_credential_is_dropped(monkeypatch):
    answers(monkeypatch, [record(name="Bearer Validators", details="password: hunter22",
                                 website="https://user:pass@example.org")])
    found = info.lookup(VOTE)
    assert (found["name"], found["details"], found["website"]) == (None, None, None)
    assert found["icon_url"] == "https://images.example.org/v.png" and not found["failed"]
    assert found["problem"] == "Some published text looks like a password or key, so it is not shown."


def test_a_cache_with_credential_like_text_is_screened_on_read(tmp_path, monkeypatch):
    ready(monkeypatch, [record()])
    info.refresh(tmp_path, VOTE)
    path = tmp_path / "validator-info" / "info.json"
    saved = json.loads(path.read_text())
    path.write_text(json.dumps(dict(saved, name="Bearer Validators")))
    assert info.read(tmp_path)["name"] is None


class Trickle:
    """A response that sends one chunk per read while a fake clock moves on."""
    def __init__(self, clock, chunk, step):
        self.clock, self.chunk, self.step = clock, chunk, step

    def read(self, size):
        self.clock[0] += self.step
        return self.chunk[:size]


def test_a_slow_icon_server_is_cut_off_at_the_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(info, "monotonic", lambda: clock[0])
    with pytest.raises(TimeoutError):
        info._read_bounded(Trickle(clock, b"x", 19), deadline=info.ICON_SECONDS)
    assert clock[0] <= info.ICON_SECONDS + 19


def test_reading_stops_just_past_the_size_limit(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(info, "monotonic", lambda: clock[0])
    body = info._read_bounded(Trickle(clock, b"x" * 65536, 0), deadline=1)
    assert info.ICON_LIMIT < len(body) <= info.ICON_LIMIT + 65536


def test_every_hop_shares_one_deadline_and_a_timeout_is_reported(monkeypatch):
    monkeypatch.setattr(info, "monotonic", lambda: 100.0)
    deadlines = []

    def open_url(url, deadline):
        deadlines.append(deadline)
        if url.endswith("/0"):
            return 302, {"Location": "https://images.example.org/1"}, b""
        raise TimeoutError
    serve(monkeypatch, {})
    monkeypatch.setattr(info, "_open", open_url)
    assert info.fetch_icon("https://images.example.org/0") == (None, "The icon download took too long.")
    assert deadlines == [100.0 + info.ICON_SECONDS] * 2


def test_a_failed_icon_download_keeps_the_earlier_icon(tmp_path, monkeypatch):
    ready(monkeypatch, [record()])
    info.refresh(tmp_path, VOTE)
    ready(monkeypatch, [record(name="Renamed")], icon=(503, {}, b""))
    saved = info.refresh(tmp_path, VOTE)
    assert saved["name"] == "Renamed" and saved["icon"] == "icon.png" and info.icon_file(tmp_path) == (PNG, "image/png")
    assert saved["icon_problem"] == "The icon site answered HTTP 503."


def test_a_new_icon_link_that_fails_drops_the_old_icon(tmp_path, monkeypatch):
    ready(monkeypatch, [record()])
    info.refresh(tmp_path, VOTE)
    answers(monkeypatch, [record(iconUrl="https://cdn.example.net/new.png")])
    serve(monkeypatch, {"https://cdn.example.net/new.png": (404, {}, b"")})
    saved = info.refresh(tmp_path, VOTE)
    assert saved["icon"] is None and info.icon_file(tmp_path) is None


def test_a_failed_swap_puts_the_earlier_cache_back(tmp_path, monkeypatch):
    from pathlib import Path
    ready(monkeypatch, [record()])
    first = info.refresh(tmp_path, VOTE)
    rename = Path.rename

    def failing(self, target):
        if self.name.startswith(".validator-info-") and Path(target).name == "validator-info":
            raise OSError("disk full")
        return rename(self, target)
    monkeypatch.setattr(Path, "rename", failing)
    ready(monkeypatch, [record(name="Renamed")])
    assert info.refresh(tmp_path, VOTE)["refresh_problem"] == "The validator info could not be read."
    assert info.read(tmp_path) == first and info.icon_file(tmp_path) == (PNG, "image/png")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["validator-info"]


def test_leftovers_from_an_interrupted_save_are_cleared(tmp_path, monkeypatch):
    (tmp_path / ".validator-info-abc123").mkdir()
    (tmp_path / ".validator-info-old-def456" / "validator-info").mkdir(parents=True)
    ready(monkeypatch, [record()])
    info.refresh(tmp_path, VOTE)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["validator-info"]


# The real request code, against a server on this computer: no stub between the app and the socket.

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

REAL = dict(_rpc=info._rpc, _open=info._open, _addresses=info._addresses)   # before conftest swaps them out


@pytest.fixture
def real_requests(monkeypatch):
    """The real request functions. conftest's socket guard still refuses anything but this computer."""
    for name, function in REAL.items():
        monkeypatch.setattr(info, name, function)


@contextmanager
def local_site(reply):
    """reply(path, body) -> (status, headers, bytes). Yields the server's http://127.0.0.1:port address."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def answer(self, body):
            seen.append((self.command, self.path, dict(self.headers), body))
            status, headers, data = reply(self.path, body)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.answer(b"")

        def do_POST(self):
            self.answer(self.rfile.read(int(self.headers["Content-Length"])))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()


def rpc_against(monkeypatch, status=200, headers=None, data=b""):
    site = local_site(lambda path, body: (status, headers or {}, data))
    url, seen = site.__enter__()
    monkeypatch.setattr(info, "RPC", url)
    return site, seen


def test_the_rpc_call_posts_json_and_records_what_came_back(real_requests, monkeypatch):
    answer = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"value": 7}}).encode()
    site, seen = rpc_against(monkeypatch, data=answer)
    try:
        result, raw, record = info._rpc("getAccountInfo", [VOTE])
    finally:
        site.__exit__(None, None, None)
    assert result == {"value": 7} and raw == answer
    assert record["http"] == 200 and record["bytes"] == len(answer)
    assert record["sha256"] == hashlib.sha256(answer).hexdigest()
    assert record["params"] == ["getAccountInfo", [VOTE]]
    method, path, headers, body = seen[0]
    assert method == "POST" and headers["Content-Type"] == "application/json"
    assert headers["User-Agent"] == info.USER_AGENT and "Authorization" not in headers
    assert json.loads(body) == {"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": [VOTE]}


@pytest.mark.parametrize("status, headers, data, message", [
    (500, {}, b"busy", "Solana RPC answered HTTP 500."),
    (302, {"Location": "https://elsewhere.example/"}, b"", "Solana RPC answered HTTP 302."),
    (200, {}, b"<html>not json</html>", "Solana RPC sent an unreadable answer."),
    (200, {}, b'{"jsonrpc":"2.0","id":1,"error":{"code":-32600}}', "Solana RPC returned an error."),
    (200, {}, b'["a list"]', "Solana RPC returned an error."),
])
def test_a_bad_rpc_answer_becomes_a_short_problem(real_requests, monkeypatch, status, headers, data, message):
    site, _ = rpc_against(monkeypatch, status, headers, data)
    try:
        with pytest.raises(ValueError) as caught:
            info._rpc("getAccountInfo", [VOTE])
    finally:
        site.__exit__(None, None, None)
    assert str(caught.value) == message


def test_an_oversized_rpc_answer_is_refused(real_requests, monkeypatch):
    monkeypatch.setattr(info, "LIMIT", 64)
    site, _ = rpc_against(monkeypatch, data=json.dumps({"result": "x" * 100}).encode())
    try:
        with pytest.raises(ValueError, match="more data than expected"):
            info._rpc("getAccountInfo", [VOTE])
    finally:
        site.__exit__(None, None, None)


def test_an_rpc_nobody_answers_is_unreachable(real_requests, monkeypatch):
    with local_site(lambda *_: (200, {}, b"")) as (url, _):
        pass                                     # the port is closed again
    monkeypatch.setattr(info, "RPC", url)
    with pytest.raises(ValueError, match="could not be reached"):
        info._rpc("getAccountInfo", [VOTE])


def test_the_icon_request_returns_the_body_and_never_follows_a_redirect(real_requests):
    pages = {"/v.png": (200, {"Content-Type": "image/png"}, PNG),
             "/moved": (302, {"Location": "/v.png"}, b""),
             "/gone": (404, {}, b"not here")}
    with local_site(lambda path, body: pages[path]) as (url, seen):
        deadline = info.monotonic() + 10
        assert info._open(url + "/v.png", deadline)[::2] == (200, PNG)
        status, headers, body = info._open(url + "/moved", deadline)
        assert (status, headers["Location"], body) == (302, "/v.png", b"")
        assert info._open(url + "/gone", deadline)[::2] == (404, b"")
    assert [path for _, path, _, _ in seen] == ["/v.png", "/moved", "/gone"]
    assert seen[0][2]["Accept"].startswith("image/png") and seen[0][2]["User-Agent"] == info.USER_AGENT


def test_an_icon_request_after_the_deadline_is_not_sent(real_requests):
    with local_site(lambda *_: (200, {}, PNG)) as (url, seen):
        with pytest.raises(TimeoutError):
            info._open(url + "/v.png", info.monotonic() - 1)
    assert seen == []


def test_this_computer_is_not_a_public_host(real_requests):
    assert {address.split("%")[0] for address in info._addresses("localhost")} <= {"127.0.0.1", "::1"}
    assert info._public("localhost") is False
    assert info._public("") is False


SYSTEM = "11111111111111111111111111111111"
VOTE_PROGRAM = "Vote111111111111111111111111111111111111111"
VOTE_ACCOUNT = {"owner": VOTE_PROGRAM, "data": {"parsed": {"info": {"nodePubkey": IDENTITY}}}}
UNREACHABLE = ValueError("Solana RPC could not be reached.")


@pytest.mark.parametrize("account, records, state, name, name_read", [
    (VOTE_ACCOUNT, [record()], "vote", "Example validator", True),
    (VOTE_ACCOUNT, [], "vote", None, True),
    (VOTE_ACCOUNT, UNREACHABLE, "vote", None, False),
    ({"owner": SYSTEM, "data": ["", "base64"]}, AssertionError("not asked"), "other", None, False),
    (None, AssertionError("not asked"), "missing", None, False),
    (UNREACHABLE, AssertionError("not asked"), "unreachable", None, False),
    ({"owner": VOTE_PROGRAM, "data": ["AAAA", "base64"]}, AssertionError("not asked"), "unreachable", None, False),
])
def test_check_tells_a_vote_account_from_everything_else(monkeypatch, account, records, state, name, name_read):
    def rpc(method, params):
        result = account if method == "getAccountInfo" else records
        if isinstance(result, Exception):
            raise result
        return ({"value": account} if method == "getAccountInfo" else records), b"{}", {}

    monkeypatch.setattr(info, "_rpc", rpc)
    assert info.check(VOTE) == dict(state=state, name=name, name_read=name_read,
                                    identity=IDENTITY if state == "vote" else None)
