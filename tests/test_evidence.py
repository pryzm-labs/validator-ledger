import gzip
from hashlib import sha256

import pytest

from validator_ledger.evidence import checked_blob


def test_a_compressed_body_is_screened_before_it_reaches_the_archive(tmp_path):
    source = tmp_path / "response"
    source.write_bytes(gzip.compress(b"password" + b"=synthetic-admission-control"))
    raw = tmp_path / "raw"
    raw.mkdir()
    with pytest.raises(ValueError):
        checked_blob(raw, source, sha256(source.read_bytes()).hexdigest())
    assert not list(raw.iterdir())


@pytest.mark.parametrize("platform, env, expected", [
    ("darwin", {}, "/home/op/Library/Application Support/Validator Ledger"),
    ("linux", {}, "/home/op/.local/share/validator-ledger"),
    ("linux", {"XDG_DATA_HOME": "/data/op"}, "/data/op/validator-ledger"),
    ("linux", {"XDG_DATA_HOME": "relative/ignored"}, "/home/op/.local/share/validator-ledger"),
])
def test_the_data_folder_follows_the_platform(platform, env, expected):
    from pathlib import Path
    from validator_ledger.evidence import app_data
    assert app_data(platform, env, Path("/home/op")) == Path(expected)


def test_tests_cannot_reach_the_network():
    import socket
    with pytest.raises(OSError, match="Tests must not reach the network"):
        socket.create_connection(("192.0.2.1", 443), timeout=1)      # reserved documentation address
