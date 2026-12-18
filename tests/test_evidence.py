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
    ("win32", {"LOCALAPPDATA": "C:\\Users\\op\\AppData\\Local"}, "C:\\Users\\op\\AppData\\Local/Validator Ledger"),
    ("win32", {}, "/home/op/AppData/Local/Validator Ledger"),
])
def test_the_data_folder_follows_the_platform(platform, env, expected):
    from pathlib import Path
    from validator_ledger.evidence import app_data
    assert app_data(platform, env, Path("/home/op")) == Path(expected)


def test_tests_cannot_reach_the_network():
    import socket
    with pytest.raises(OSError, match="Tests must not reach the network"):
        socket.create_connection(("192.0.2.1", 443), timeout=1)      # reserved documentation address


def test_a_folder_lock_refuses_a_second_holder_and_leaves_the_folder_as_it_was(tmp_path):
    from validator_ledger.evidence import folder_lock
    with folder_lock(tmp_path):
        with pytest.raises(BlockingIOError):
            with folder_lock(tmp_path):
                pass
    with folder_lock(tmp_path):      # free again once released
        pass
    assert not any(tmp_path.iterdir())


def test_a_file_lock_waits_for_the_holder(tmp_path):
    import threading
    from validator_ledger.evidence import file_lock
    path = tmp_path / "save.lock"
    taken = threading.Event()

    def second():
        with file_lock(path):
            taken.set()

    with file_lock(path):
        worker = threading.Thread(target=second)
        worker.start()
        assert not taken.wait(0.3)
    worker.join(5)
    assert taken.is_set()


def test_a_folder_left_with_only_a_stale_lock_file_still_counts_as_empty(tmp_path):
    from validator_ledger.dashboard_profile import workspace
    from validator_ledger.dashboard_validators import default_directory
    from validator_ledger.evidence import FOLDER_LOCK
    folder = tmp_path / "workspace"
    folder.mkdir(mode=0o700)
    (folder / FOLDER_LOCK).write_bytes(b"")      # what a Windows dashboard that stopped abruptly leaves
    assert workspace(str(folder)) == folder.resolve()
    home = tmp_path / "home"
    (home / "validators" / "Vote1111").mkdir(parents=True)
    (home / "validators" / "Vote1111" / FOLDER_LOCK).write_bytes(b"")
    assert default_directory(home, "Vote11112222").name == "Vote1111"


@pytest.mark.parametrize("windows", [False, True])
def test_only_windows_skips_the_owner_only_folder_check(tmp_path, monkeypatch, windows):
    # Windows keeps a user's local AppData private with its own permissions, which the mode bits don't show.
    from validator_ledger import evidence
    from validator_ledger.dashboard_validators import describe
    monkeypatch.setattr(evidence, "WINDOWS", windows)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    if windows:
        assert evidence.private_root(shared) == shared.resolve()
    else:
        with pytest.raises(ValueError, match="owner-only"):
            evidence.private_root(shared)
    reason = describe(dict(id="x", directory=str(shared)), None)["reason"]
    assert (reason == "Folder is not owner-only") is not windows


def test_frozen_evidence_is_read_only_written_once_and_needs_no_fchmod(tmp_path, monkeypatch):
    # Windows with Python 3.9 has no os.fchmod, and can't delete a read-only file.
    import os
    from validator_ledger.evidence import _publish_blob
    monkeypatch.delattr(os, "fchmod", raising=False)
    target = tmp_path / "blob"
    _publish_blob(target, b"synthetic evidence")
    _publish_blob(target, b"synthetic evidence")          # the same bytes again change nothing
    with pytest.raises(ValueError, match="Conflicting evidence"):
        _publish_blob(target, b"different bytes")
    assert target.read_bytes() == b"synthetic evidence" and not os.access(target, os.W_OK)
    assert [p.name for p in tmp_path.iterdir()] == ["blob"]   # no temporary file left behind


def test_every_text_file_is_read_and_written_as_utf8():
    # Windows' default text encoding isn't UTF-8: names and paths with accents would read back wrong.
    import re
    from pathlib import Path
    package = Path(__file__).parents[1] / "validator_ledger"
    calls = re.compile(r"\.(read_text|write_text)\(([^()]*)\)|\.open\((\"[rwax]t?\+?\")\)|\bopen\(([^()]*?), \"[rwax]t?\+?\"\)")
    unnamed = [f"{path.name}: {m.group(0)}" for path in sorted(package.glob("*.py"))
               for m in calls.finditer(path.read_text(encoding="utf-8")) if "encoding=" not in m.group(0)]
    assert unnamed == []


def test_utc_needs_no_timezone_database(monkeypatch):
    # Windows has no timezone database of its own; the app's period is always in UTC.
    from zoneinfo import ZoneInfoNotFoundError
    from validator_ledger import dashboard_profile
    from validator_ledger.dashboard_profile import InputError, reporting

    def missing(key):
        raise ZoneInfoNotFoundError(key)

    monkeypatch.setattr(dashboard_profile, "ZoneInfo", missing)
    fields = dict(start_month="2025-01", end_month="2025-02", currency="USD", basis="earned", period_name="Period")
    assert reporting(dict(fields, timezone="UTC"))["timezone"] == "UTC"
    with pytest.raises(InputError, match="IANA timezone"):
        reporting(dict(fields, timezone="Europe/Madrid"))


def test_a_windows_lock_leaves_the_file_readable(tmp_path, monkeypatch):
    # Windows refuses reads of a locked byte range, so the lock must sit past anything a reader asks for:
    # otherwise a backup copy of the workspace, or a test snapshot, fails while the dashboard runs.
    import os
    import sys
    import types
    from validator_ledger import evidence
    calls = []

    def locking(fd, mode, nbytes):
        calls.append((mode, os.lseek(fd, 0, os.SEEK_CUR), nbytes))

    fake = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(evidence, "WINDOWS", True)
    with evidence.file_lock(tmp_path / "a.lock"):
        pass
    assert [mode for mode, _, _ in calls] == [fake.LK_NBLCK, fake.LK_UNLCK]
    assert all(at >= 2 ** 30 and nbytes == 1 for _, at, nbytes in calls)
