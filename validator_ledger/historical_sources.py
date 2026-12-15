"""Frozen historical sources supplementing the original six commission credits."""
import re
from pathlib import Path

from . import onchain

from . import claims, producer
from .evidence import FrozenEvidence


class HistoricalEvidence(FrozenEvidence):
    def file(self, bundle, filename, digest):
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid source digest")
        key = bundle + "/" + filename
        if Path(key).is_absolute() or ".." in Path(key).parts or Path(filename).name != filename:
            raise ValueError("Unexpected archive path")
        data = self.read_blob(bundle, filename, digest)
        meta = self.used.setdefault(key, {"bundle": bundle, "file": filename, "sha256": digest})
        onchain.require(meta["sha256"] == digest, "Conflicting evidence digest")
        return data

    def meta(self, key, record):
        current = self.used[key]
        onchain.require(record.get("sha256", current["sha256"]) == current["sha256"], "Conflicting metadata")
        current.update(record)


