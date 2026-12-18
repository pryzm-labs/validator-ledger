import os
from pathlib import Path

import pytest

from validator_ledger import practical_native_stake, practical_pool_sources, practical_stake_sources
from validator_ledger.evidence import PUBLIC_ARCHIVE


@pytest.fixture(autouse=True)
def no_outside_connections(monkeypatch):
    """Last line of defence: a test may reach the local test server and nothing else."""
    import socket
    connect = socket.socket.connect

    def local_only(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if sock.family in (socket.AF_INET, socket.AF_INET6) and host not in ("127.0.0.1", "::1", "localhost"):
            raise OSError(f"Tests must not reach the network ({host})")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)


@pytest.fixture(autouse=True)
def keys_present(monkeypatch, request):
    """Tests stub both keys out to stay offline, so the keys-required gate is lifted unless a test checks it."""
    from validator_ledger import keys
    if not request.node.get_closest_marker("reads_keys"):
        monkeypatch.setattr(keys, "require", lambda: None)


@pytest.fixture(autouse=True)
def prevent_directed_history_network(monkeypatch):
    from validator_ledger import practical_directed_history

    def offline(body):
        return 200, b'{"jsonrpc":"2.0","id":1,"result":[]}'

    monkeypatch.setattr(practical_directed_history, "_read", offline)


@pytest.fixture(autouse=True)
def prevent_market_price_network(monkeypatch, request):
    from validator_ledger import practical_market_prices

    if request.node.get_closest_marker("reads_keys"):      # it checks key discovery and makes no request
        return
    monkeypatch.setattr(practical_market_prices, "credential", lambda: None)


@pytest.fixture(autouse=True)
def skip_stake_pool_fetch(monkeypatch, request):
    """A fetch's Marinade and liquid staking steps save an auction state per epoch even when the read fails,
    which marks months partial. Tests that don't check those steps skip them, so their figures stay as before."""
    from validator_ledger import practical_capital_dashboard

    if not request.node.get_closest_marker("stake_pool_fetch"):
        monkeypatch.setattr(practical_capital_dashboard, "capture_stake_pools", lambda *args: "")


@pytest.fixture(autouse=True)
def jpool_clock(monkeypatch):
    from validator_ledger import practical_jpool

    now = 0

    def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(practical_jpool, "public_requests", practical_jpool.PublicRequests())
    monkeypatch.setattr(practical_jpool, "monotonic", lambda: now)
    monkeypatch.setattr(practical_jpool, "sleep", advance)
    return advance


@pytest.fixture(autouse=True)
def restore_umask():
    """dashboard.main() sets an owner-only umask for the whole process; later tests must not inherit it."""
    previous = os.umask(0o022)
    os.umask(previous)
    yield
    os.umask(previous)


@pytest.fixture(autouse=True)
def offline_validator_info(monkeypatch):
    """Validator name and icon lookups never leave the machine, not even for a DNS query."""
    from validator_ledger import validator_info

    def offline(*args):
        raise ValueError("Solana RPC could not be reached.")

    def no_dns(host):
        raise OSError("No DNS in tests")
    monkeypatch.setattr(validator_info, "_rpc", offline)
    monkeypatch.setattr(validator_info, "_addresses", no_dns)
    monkeypatch.setattr(validator_info, "_open", lambda *a: (_ for _ in ()).throw(OSError("No downloads in tests")))


@pytest.fixture
def archive():
    path = Path(os.environ.get("VALIDATOR_LEDGER_TEST_ARCHIVE", PUBLIC_ARCHIVE))
    if not path.is_dir():
        pytest.skip("needs the frozen public evidence archive (set VALIDATOR_LEDGER_TEST_ARCHIVE)")
    return path


@pytest.fixture(autouse=True)
def offline_stake_sources(monkeypatch):
    """Wallet and period jobs use frozen or mocked sources in these tests."""
    def offline(*args):
        raise OSError("No live stake sources in tests")

    for source in (practical_native_stake, practical_pool_sources, practical_stake_sources):
        monkeypatch.setattr(source, "build_opener", offline)


def pytest_collection_modifyitems(items):
    if os.name == "nt":
        skip = pytest.mark.skip(reason="Windows keeps folders private with its own permissions, not mode bits")
        for item in items:
            if item.get_closest_marker("unix_modes"):
                item.add_marker(skip)
