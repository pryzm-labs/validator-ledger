"""Reconcile the frozen, unrelated public block controls to finalized Fee rewards."""
import gzip
import json
from decimal import Decimal

from . import onchain
from validator_ledger.evidence import PINS as COMMISSION_PINS, REVENUE

BLOCKS = "independent-blocks-20261202"
PRODUCTION = "independent-commission-review-20261202/production-sources"
PINS = {
    BLOCKS: "85928684e1ef10337ef2bd0f64da72d91fc71fbdf3518a1875f31a9d882642d4",
    PRODUCTION: "c8194fc7087d6524978606317b70321081be450ddc7b27db8e6008059b3b333c",
    REVENUE: COMMISSION_PINS[REVENUE],
}
KURASH = "6ZDsQFqdBNmcLho9KLv4M3ggzHxAh8G1EdR6DCjajPvK"
SLOTS = 432000
UNIT = 10**9
require = onchain.require


class Capture:
    def __init__(self, store, bundle):
        self.store = store
        self.bundle = bundle
        self.rpc_evidence = []
        filename = "manifest.json" if bundle == BLOCKS else "manifest.jsonl"
        raw = store.file(bundle, filename, PINS[bundle])
        if bundle == BLOCKS:
            records = json.loads(raw)["retrievals"]
        else:
            records = [json.loads(line) for line in raw.splitlines()]
        self.records = {r.get("file") or r["name"] + ".body": r for r in records}
        require(len(self.records) == len(records), "Duplicate capture filename")

    def read(self, filename):
        record = self.records[filename]
        key = self.bundle + "/" + filename
        raw = self.store.file(self.bundle, filename, record["sha256"])
        require(len(raw) == record["bytes"] and record.get("curl_exit", 0) == 0,
                "Incomplete archived response")
        self.store.meta(key, record)
        if raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
        return json.loads(raw, parse_float=Decimal), key

    def get(self, filename, url):
        record = self.records[filename]
        require(record["url"] == url and not record.get("request") and
                int(record["http"]) == 200, "Unexpected archived GET")
        return self.read(filename)

    def rpc(self, name, method, params):
        # The M00 precompile decoder uses this interface for its transaction checks.
        matches = [f for f, r in self.records.items() if r.get("name") == name
                   and int(r["http"]) == 200]
        filename = onchain.one(matches)
        response, key = self.read(filename)
        request = self.records[filename]["request"]
        require(self.records[filename]["url"] == onchain.RPC and request["method"] == method
                and request["params"] == params and response["id"] == request["id"]
                and response.get("result") is not None, "Unexpected archived RPC")
        self.rpc_evidence.append(key)
        return response["result"]


def _lamports(sol):
    scaled = Decimal(sol) * UNIT
    require(scaled >= 0 and scaled == int(scaled), "Invalid producer fee in SOL")
    return int(scaled)


def _headers(capture, filenames, epoch):
    """Match batch replies by JSON-RPC ID even when responses arrive out of order."""
    for filename in filenames:
        body, key = capture.read(filename)
        record = capture.records[filename]
        require(record["url"] == onchain.RPC, "Unexpected block endpoint")
        requests = record["request"]
        if not isinstance(requests, list):
            requests = [requests]
        if not isinstance(body, list):
            body = [body]
        by_id = {r["id"]: r for r in requests}
        require(len(by_id) == len(requests) == len(body) and
                set(by_id) == {r["id"] for r in body}, "Incomplete block batch")
        for reply in body:
            req = by_id[reply["id"]]
            slot, config = req["params"]
            require(req["method"] == "getBlock" and slot // SLOTS == epoch and
                    config.get("commitment") == "finalized" and config.get("rewards") is True,
                    "Unexpected block request")
            block = reply.get("result")
            if int(record["http"]) != 200 or "error" in reply:
                require(block is None, "Conflicting RPC error and block")
            yield slot, block, key


def _credit(credits, epoch, vote, account, slot, block, evidence):
    """A dated collector and a finalized Fee row must both identify the recipient."""
    require(slot // SLOTS == epoch, "Block outside collector epoch")
    fees = [r for r in block["rewards"] if r["rewardType"] == "Fee" and r["pubkey"] == account]
    if not fees:
        return None  # Another producer may have made this candidate block.
    fee = onchain.one(fees)["lamports"]
    require(type(fee) is int and fee >= 0 and block["blockhash"] and
            type(block["blockTime"]) is int, "Invalid finalized credit")
    row = dict(epoch=epoch, vote=vote, account=account, slot=slot, blockhash=block["blockhash"],
               utc=onchain.utc(block["blockTime"]), lamports=fee)
    if slot in credits:
        require(all(credits[slot][k] == v for k, v in row.items()), "Conflicting finalized credit")
    else:
        credits[slot] = {**row, "evidence": []}
    refs = credits[slot]["evidence"]
    refs.extend(k for k in evidence if k not in refs)
    return credits[slot]


def _verify_fee_rule(capture, epoch, slot, block, credit):
    txs = block["transactions"]
    require(all(t["version"] in ("legacy", 0) for t in txs), "Unsupported fee transaction version")
    charged = sum(t["meta"]["fee"] for t in txs)
    if slot < 320112000:
        rule = "pre-SIMD-0096"
        retained = charged - charged // 2
    else:
        # SIMD-0096 was active at the 741 and 742 sample slots.
        rule = "SIMD-0096"
        capture.rpc_evidence = []
        extra = onchain.precompile_signatures(capture, f"{epoch}-", slot, txs)
        base = 5000 * (sum(len(t["transaction"]["signatures"]) for t in txs) + sum(extra))
        require(base <= charged, "Base fees exceed total fees")
        retained = charged - base // 2
        credit["evidence"].extend(capture.rpc_evidence)
    require(credit["lamports"] == retained, "Producer credit differs from reconstructed fees")
    credit.update(fee_rule=rule, charged_lamports=charged)


def _historical(capture, prefix, epoch, vote, account, refs, credits):
    parents, missed = {}, set()
    filenames = [f for f in capture.records if f.startswith(prefix)]
    for slot, block, key in _headers(capture, filenames, epoch):
        refs.append(key)
        if block is None:
            missed.add(slot)
            continue
        parent = block["parentSlot"]
        require(type(parent) is int and parent < slot and parents.get(slot, parent) == parent,
                "Conflicting finalized parent slot")
        parents[slot] = parent
        credit = _credit(credits, epoch, vote, account, slot, block, [key, refs[0]])
        if credit is not None and "transactions" in block:
            _verify_fee_rule(capture, epoch, slot, block, credit)
    return parents, missed


def _candidate_gaps(parents, missed):
    """A finalized child links past absent slots. A missing RPC body alone proves no skip."""
    unresolved = missed.difference(parents)
    skipped = {s for s in unresolved if any(parent < s < child for child, parent in parents.items())}
    return sorted(skipped), sorted(unresolved - skipped)


def _modern(capture, account, assigned, credits, role_key):
    epoch = 1102
    start = epoch * SLOTS
    capture.rpc_evidence = []
    schedule = capture.rpc("schedule-1102", "getLeaderSchedule",
                           [start, {"commitment": "finalized", "identity": account}])[account]
    scheduled = {start + offset for offset in schedule}
    require(len(scheduled) == len(schedule) == assigned, "Inconsistent scheduled slot count")
    refs = list(capture.rpc_evidence)
    fees = {}
    page_count = (assigned + 99) // 100
    for page in range(1, page_count + 1):
        url = f"https://dash.validblocks.com/api/blocks-live?epoch={epoch}&identity={account}&page={page}&limit=100"
        body, key = capture.get(f"validblocks-1102-page{page}.body", url)
        require(body["epoch"] == epoch and body["epochStartSlot"] == start and
                body["page"] == page and body["totalPages"] == page_count and
                body["totalBlocks"] == assigned and body["isLive"] is False, "Incomplete index page")
        refs.append(key)
        for row in body["blocks"]:
            slot = row["slot"]
            require(slot in scheduled and slot not in fees and row["identity"] == account,
                    "Duplicate or unexpected indexed slot")
            fee = _lamports(row["fee"])
            require(fee == _lamports(row["priorityFee"]) + _lamports(row["baseFee"]),
                    "Indexed fee components disagree")
            fees[slot] = fee
    require(set(fees) == scheduled, "Incomplete finalized-schedule index coverage")
    samples = sorted(fees)
    expected_checks = {samples[0], samples[len(samples) // 2], samples[-1]}
    verified = set()
    filenames = [f for f in capture.records if f.startswith("validblocks-check-")]
    for slot, block, key in _headers(capture, filenames, epoch):
        refs.append(key)
        if block is not None:
            credit = _credit(credits, epoch, onchain.VOTE, account, slot, block, [key, role_key])
            require(credit and credit["lamports"] == fees[slot], "Indexed fee differs from finalized credit")
            verified.add(slot)
    require(verified == expected_checks, "Missing first, middle or last index check")
    return fees, refs


def _observation(epoch, vote, source, value, refs):
    return dict(epoch=epoch, vote=vote, stream="leader", source=source, source_family=source,
                value=str(value), lamports=_lamports(value), evidence=refs)


def load(store):
    from validator_ledger.providers import trillium_observations

    blocks, production, revenue = (Capture(store, b) for b in (BLOCKS, PRODUCTION, REVENUE))
    filename = "marinade-auction-741.35336-validators.body"
    marinade, count_key = production.get(filename,
        "https://raw.githubusercontent.com/marinade-finance/ds-sam-pipeline/"
        "df9c2b5146d4fef0a1aa86a2d7ce9dee1c276317/auctions/741.35336/inputs/validators.json")
    credits, coverage, observations = {}, [], []
    for epoch in (740, 741, 742, 1102):
        source, filename = ((blocks, "trillium-1102.body") if epoch == 1102 else
                            (revenue, f"{epoch}-trillium-0.body"))
        validators, role_key = source.get(filename, f"https://api.trillium.so/validator_rewards/{epoch}")
        for vote in ((KURASH, onchain.VOTE) if epoch == 740 else (onchain.VOTE,)):
            validator = onchain.one(v for v in validators if v["vote_account_pubkey"] == vote and v["epoch"] == epoch)
            account = validator["identity_pubkey"]
            assigned, produced = validator["leader_slots"], validator["blocks_produced"]
            estimate = _observation(epoch, vote, "Trillium", validator["total_block_rewards_after_burn"], [role_key])
            observations.append(estimate)
            observations.extend(trillium_observations(validator, role_key))
            refs = [role_key]
            parents, missed = {}, set()
            indexed, difference = None, None
            if epoch == 740:
                role = onchain.one(v for v in marinade["validators"] if v["vote_account"] == vote)
                stats = onchain.one(r for r in role["epoch_stats"] if r["epoch"] == epoch)
                require(role["identity"] == account and stats["epoch_end_at"] and
                        (assigned, produced) == (stats["leader_slots"], stats["blocks_produced"]),
                        "Independent dated production counts or collector disagree")
                refs.append(count_key)
                prefix = ("small-block-", "control-tx-") if vote == KURASH else ("window-", "chorus-four-headers")
                parents, missed = _historical(blocks, prefix, epoch, vote, account, refs, credits)
            if vote == onchain.VOTE and epoch in onchain.EPOCHS:
                good, failed = _historical(revenue, f"{epoch}-block-", epoch, vote, account, refs, credits)
                require(all(parents.get(slot, parent) == parent for slot, parent in good.items()),
                        "Conflicting finalized parent slot across captures")
                parents.update(good)
                missed.update(failed)
            if epoch == 1102:
                fees, index_keys = _modern(blocks, account, assigned, credits, role_key)
                indexed = len(fees)
                index = _observation(epoch, vote, "ValidBlocks", Decimal(sum(fees.values())) / UNIT, index_keys)
                observations.append(index)
                difference = estimate["lamports"] - index["lamports"]
                refs.extend(index_keys)
            checked = [r for r in credits.values() if (r["epoch"], r["vote"]) == (epoch, vote)]
            require(len(checked) <= produced <= assigned, "Credits exceed historical production counts")
            skipped_candidates, unavailable_candidates = _candidate_gaps(parents, missed)
            coverage.append(dict(epoch=epoch, vote=vote, account=account,
                status="complete" if len(checked) == produced else "partial",
                assigned=assigned, produced=produced, checked=len(checked), skipped=assigned-produced,
                unverified=produced-len(checked), indexed=indexed, observed_lamports=sum(r["lamports"] for r in checked),
                skipped_candidate_slots=skipped_candidates, unavailable_candidates=len(unavailable_candidates),
                unavailable_candidate_slots=unavailable_candidates,
                trillium_minus_index_lamports=difference, evidence=list(dict.fromkeys(refs))))
    return sorted(credits.values(), key=lambda r: r["slot"]), coverage, observations
