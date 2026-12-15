"""Actual payer charges from frozen finalized transactions and activation-block rewards."""
from collections import defaultdict
import gzip
import json

from . import onchain

from . import account_roles, providers
from .allocation import month_start, next_month, utc
from .commission_capture import SLOTS, VAT_SLOT, event
from .capture_selection import active_sources, effective_observations, pins
from .evidence import REVENUE, checked_blob
from .producer import BLOCKS, Capture
from .amounts import require

VAT_BUNDLE = "m00-source-history-20261202"
VAT_PIN = "dcc73bb1fe0d31b1e9d16805e1cd414b9a8387d4d1180bd83c99ed8d8a8062c5"
VOTE_PROGRAM = "Vote111111111111111111111111111111111111111"
VOTE_TYPES = {"vote","voteswitch","updatevotestate","updatevotestateswitch","compactupdatevotestate",
              "compactupdatevotestateswitch","towersync","towersyncswitch"}


def admission(store, vote):
    ref = VAT_BUNDLE + "/vat-block.body"
    block = json.loads(store.file(VAT_BUNDLE,"vat-block.body",VAT_PIN))["result"]
    require(block["blockhash"] == "62BDsFdQEapKPhHASG6Jv7AqmHMSyuCRJx5WYGFGVsuM", "Unexpected transition block")
    store.meta(ref,dict(url=onchain.RPC,retrieved_utc="2026-12-02T15:29:57.236371+00:00",http="200",
                        request={"jsonrpc":"2.0","id":1,"method":"getBlock","params":[VAT_SLOT,{"commitment":"finalized",
                        "transactionDetails":"none","rewards":True,"maxSupportedTransactionVersion":0}]}))
    rows = [r for r in block["rewards"] if r["pubkey"] == vote]
    debits = [r for r in rows if r["rewardType"] == "VATDebit"]
    rewards = [r for r in rows if r["rewardType"] == "Voting"]
    require(len(debits) <= 1 and len(rewards) <= 1,"Ambiguous boundary postings")
    return onchain.utc(block["blockTime"]), debits, rewards, ref


def finalized_blocks(store):
    """Read selected original responses, including batches, regardless of capture format."""
    for ref, meta in store.used.items():
        if meta.get("url") != onchain.RPC or str(meta.get("http", meta.get("status"))) != "200":
            continue
        requests = meta.get("request")
        requests = requests if isinstance(requests, list) else [requests]
        selected = {}
        for req in requests:
            if not isinstance(req, dict) or req.get("method") != "getBlock":
                continue
            slot, config = req["params"]
            if config.get("commitment") == "finalized" and (config.get("rewards", True) is True
                    or config.get("transactionDetails") == "accounts" or config.get("encoding") == "jsonParsed"):
                require(req.get("jsonrpc") == "2.0" and type(slot) is int and slot >= 0
                        and req["id"] not in selected, "Unexpected finalized block request")
                selected[req["id"]] = slot, config
        if not selected:
            continue
        data = checked_blob(store.raw, None, meta["sha256"])
        reply = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
        for item in reply if isinstance(reply, list) else [reply]:
            if item.get("id") in selected:
                slot, config = selected.pop(item["id"])
                require(item.get("jsonrpc") == "2.0", "Unexpected finalized block response")
                if item.get("result") is not None:
                    require("error" not in item, "Conflicting finalized block response")
                    yield slot, config, item["result"], ref
        require(not selected, "Missing finalized block response")


def finalized_transactions(store):
    for ref, meta in store.used.items():
        req = meta.get("request")
        if (not isinstance(req, dict) or req.get("method") != "getTransaction" or meta.get("http") != "200"
                or req["params"][1].get("encoding") != "jsonParsed" or req["params"][1].get("commitment") != "finalized"
                or meta.get("url") != onchain.RPC):
            continue
        data = checked_blob(store.raw, None, meta["sha256"])
        reply = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
        require(reply.get("id") == req["id"], "Mismatched fee RPC response")
        tx = reply.get("result")
        if tx:
            require(tx["transaction"]["signatures"][0] == req["params"][0], "Fee signature mismatch")
            yield tx, ref


def admission_observation(block, slot, vote, ref, exceptions):
    """A complete reward list also evidences the absence of a debit at this particular slot."""
    rewards = block.get("rewards")
    if not isinstance(rewards, list):
        return None
    debits = []
    for item in rewards:
        if item.get("pubkey") != vote:
            continue
        units, kind = item.get("lamports"), item.get("rewardType")
        if kind == "VATDebit":
            require(type(units) is int and units < 0 and slot >= VAT_SLOT, "Invalid historical admission debit")
            debits.append(-units)
        elif type(units) is int and units < 0:
            exceptions.append(dict(epoch=slot // SLOTS, stream="network debit", units=-units,
                times=[onchain.utc(block["blockTime"])] if type(block.get("blockTime")) is int else [],
                summary=f"Operating classification unresolved for {-units} debit lamports at slot {slot}",
                reason=f"Unsupported reward debit {kind}: {units} lamports from {vote} at slot {slot}; classification unresolved",
                evidence=[ref]))
    require(len(debits) <= 1, "Ambiguous admission debits in one finalized block")
    return block.get("blockhash"), debits[0] if debits else None


def admission_charges(observations, vote, store, periods, basis):
    charges = []
    for slot, group in sorted(observations.items()):
        if not any(units for _, (_, units) in group):
            continue
        epoch = slot // SLOTS
        live = effective_observations(group, store.replacements)
        facts = {value for _, value in live}
        refs = sorted({ref for ref, _ in live})
        instant, dates, time_refs = store.slot_times.resolve(slot)
        for ref, (_, units) in group:
            if ref not in refs or len(facts) != 1:
                status = "superseded" if ref not in refs else "conflicting; withheld"
                store.network_revisions.append(dict(epoch=epoch, stream="validator admission",
                    reason=f"{status}: {units or 0} debit lamports from {vote} at slot {slot}", evidence=[ref]))
        if len(facts) != 1:
            store.network_revisions.append(dict(epoch=epoch, stream="validator admission", service_epoch=epoch+1, units=None,
                times=dates, evidence=refs, summary=f"Conflicting finalized admission evidence at slot {slot}; debit withheld",
                reason=f"Conflicting finalized admission observations for {vote} at slot {slot}; debit withheld"))
            continue
        blockhash, units = facts.pop()
        if units is None:
            continue
        require(blockhash, "Invalid finalized admission block")
        refs = sorted(set(refs + time_refs))
        service_epoch = epoch + 1
        charge = dict(id=f"admission/{slot}/{vote}", category="validator admission", payer=vote,
                      funding="operational account", payer_role="operating account", purpose="validator operation",
                      operator_cost_lamports=units, lamports=units, instant=instant, slot=slot,
                      epoch=epoch, service_epoch=service_epoch, failed=False, evidence=refs)
        charges.append(charge)
        if len(dates) > 1:
            charge["possible_dates"] = dates
        if basis == "earned" and service_epoch not in periods:
            reason = f"{units} lamports paid at slot {slot}; service epoch {service_epoch} boundaries unavailable or conflicting; unallocated"
            store.network_revisions.append(dict(epoch=service_epoch, stream="validator admission", reason=reason, summary=reason,
                service_epoch=service_epoch, units=units, times=dates, evidence=refs))
        if basis == "received" and instant is None:
            issue = "conflicting exact-slot times" if dates else "missing block time"
            reason = f"{units} lamports paid at slot {slot}; {issue}; cash date unallocated"
            store.network_revisions.append(dict(epoch=epoch, stream="validator admission", units=units, times=dates,
                                           reason=reason, summary=reason, evidence=refs))
    return charges


def claim_scope(tx, locator):
    """Instructions attributable to the verified claim invocation, including its own children."""
    parent, *inner = map(int, locator.split("/"))
    nested = next((g["instructions"] for g in tx["meta"].get("innerInstructions") or () if g["index"] == parent), [])
    first, end = 0, len(nested)
    if inner:
        first, = inner
        height = nested[first].get("stackHeight")
        end = first + 1
        while height and end < len(nested) and (nested[end].get("stackHeight") or 0) > height:
            end += 1
    return parent, {f"{parent}/{index}" for index in range(first, end)}, bool(first or end < len(nested))


def transaction_charge(tx, vote, identity, claims, ref, mappings=(), slot_times=None):
    """Extract the payer leg once across RPC encodings, then interpret purpose and responsibility."""
    if tx.get("version", "legacy") not in ("legacy", 0):
        return None
    envelope, meta = tx["transaction"], tx["meta"]
    message = envelope.get("message", envelope)
    keys = message["accountKeys"]
    payer = keys[0]
    signature = envelope["signatures"][0]
    account = payer["pubkey"]
    require(payer["signer"] and payer["writable"] and type(meta["fee"]) is int and meta["fee"] >= 0,
            "Invalid fee payer or fee")
    slot = tx["slot"]
    if slot_times:
        instant, dates, time_refs = slot_times.resolve(slot)
    else:
        stamp = tx.get("blockTime")
        instant = onchain.utc(stamp) if stamp is not None else None
        dates, time_refs = ([instant] if instant else []), []
    declarations = [r for r in mappings if r["role"] == "Operating payer" and r["account"] == account]
    owned = account in (vote, identity) or bool(instant and any(account_roles.effective(r, instant) for r in declarations))
    funding = "operational account" if owned else "other payer; operator liability unverified"
    instructions = message.get("instructions")
    vote_only = len(keys) == 3 and {k["pubkey"] for k in keys} == {account, vote, VOTE_PROGRAM}

    def vote_instruction(ix):
        parsed = ix.get("parsed", {})
        return (ix.get("programId") == VOTE_PROGRAM and parsed.get("type", "").lower() in VOTE_TYPES
                and parsed["info"].get("voteAccount") == vote)

    votes = {i for i, ix in enumerate(instructions or ()) if vote_instruction(ix)}
    is_claim = signature in claims
    if not (owned or declarations or vote_only or votes or is_claim):
        return None
    if instructions is None and vote_only:
        require(meta["preBalances"][0]-meta["postBalances"][0] == meta["fee"], "Unreconciled operating payer debit")
        require(meta["preBalances"][1:] == meta["postBalances"][1:], "Unexplained vote program balance change")
        category = "vote program transaction (opcode unavailable)"
    elif votes:
        category = "vote transaction"
    elif is_claim and instructions is not None:
        category = "claim transaction"
    else:
        category = "other transaction"
    business = votes.copy()
    claim_children, sibling = set(), False
    if is_claim and instructions is not None and isinstance(claims, dict):
        from .claims import claim_instructions
        locator = claims[signature]
        if locator and any(position == locator and ix.get("programId") == onchain.TIP_PROGRAM
                           for position, ix in claim_instructions(tx)):
            parent, claim_children, sibling = claim_scope(tx, locator)
            business.add(parent)
    extra = [ix for i, ix in enumerate(instructions or ()) if i not in business and
             ix.get("programId") != "ComputeBudget111111111111111111111111111111"]
    transfers = []
    if instructions is not None and meta["err"] is None:
        from .claims import claim_instructions
        for position, ix in claim_instructions(tx):
            if position in claim_children:
                continue
            parsed = ix.get("parsed", {})
            if ix.get("programId") != onchain.SYSTEM or parsed.get("type") != "transfer":
                continue
            info = parsed["info"]
            require(type(info["lamports"]) is int and info["lamports"] >= 0, "Invalid system transfer amount")
            if info["source"] == account or info["destination"] == account:
                transfers.append(dict(id=f"tx-transfer/{signature}/{position}", source=info["source"],
                                      destination=info["destination"], lamports=info["lamports"], evidence=[ref]))
    mixed = bool((votes or is_claim) and (extra or transfers or sibling))
    if mixed:
        funding = "mixed-purpose transaction; allocation unresolved"
    elif category == "other transaction" and owned:
        funding = "operational account; purpose unresolved"
    purpose = "mixed" if mixed else "unresolved" if category == "other transaction" else "validator operation"
    row = dict(id="tx-fee/"+signature, category=category, payer=account, funding=funding,
               payer_role="operating account" if owned else "unresolved", purpose=purpose,
               operator_cost_lamports=meta["fee"] if owned and purpose == "validator operation" else None,
               lamports=meta["fee"], instant=instant, slot=slot, epoch=slot//SLOTS, service_epoch=None,
               failed=meta["err"] is not None, evidence=sorted({ref, *time_refs}))
    if instructions is not None:
        row["_parsed"] = True
        row["transfers"] = transfers
    if declarations:
        row["_declared"] = True
    if len(dates) > 1:
        row["possible_dates"] = dates
    return row


def fee_revision(store, row, status):
    store.network_revisions.append(dict(epoch=row["epoch"], stream="transaction fee",
        reason=f'{status}: {row["lamports"]} lamports from {row["payer"]} at slot {row["slot"]}',
        evidence=row["evidence"]))


def selected_charges(store, candidates, covered=None):
    costs = []
    replacements = getattr(store, "replacements", {})
    for key, group in sorted(candidates.items()):
        signature = key.removeprefix("tx-fee/")
        missing = [(ref, None) for slot in {r["slot"] for _, r in group}
                   for ref, signatures in (covered or {}).get(slot, ()) if signature not in signatures]
        live = effective_observations([*group, *missing], replacements)
        observations = [r for _, r in live if r is not None]
        if not observations:
            for _, row in group:
                fee_revision(store, row, "superseded")
            for ref, _ in live:
                store.network_revisions.append(dict(epoch=group[0][1]["epoch"], stream="transaction fee",
                    reason="Fee withdrawn by a selected complete finalized transaction list", evidence=[ref]))
            continue
        # An accounts-only receipt proves the fee but cannot contradict a decoded instruction.
        facts = {(r["slot"], r["payer"], r["lamports"], r["failed"]) for r in observations}
        # A replacement with accounts-only coverage cannot withdraw an instruction it did not decode.
        compatible = [(name, r) for name, r in group if r.get("_parsed") and
                      (r["slot"], r["payer"], r["lamports"], r["failed"]) in facts]
        decoded = [r for _, r in effective_observations(compatible, replacements)]
        detailed = decoded or observations
        interpretations = {(r["category"], r["funding"]) for r in detailed}
        absent_refs = {ref for ref, value in live if value is None}
        refs = sorted(absent_refs | {ref for r in [*observations, *decoded] for ref in r["evidence"]})
        conflict = len(facts) != 1 or bool(absent_refs)
        for name, row in group:
            if (name, row) not in live or conflict:
                fee_revision(store, row, "superseded" if (name, row) not in live else "conflicting; withheld")
        times = sorted({t for r in observations for t in (r.get("possible_dates") or [r["instant"]]) if t})
        if conflict:
            reason = "Conflicting finalized fee observations; payer debit withheld"
            store.network_revisions.append(dict(epoch=observations[0]["epoch"], stream="transaction fee", units=None,
                                                times=times, evidence=refs, summary=reason, reason=reason))
            continue
        row = dict(detailed[0], evidence=refs)
        row.pop("_parsed", None)
        declared = row.pop("_declared", False)
        if len(interpretations) > 1:
            row.update(category="other transaction", funding="conflicting fee purpose or responsibility; purpose unresolved",
                       purpose="unresolved", operator_cost_lamports=None)
        if decoded:
            transfer_facts = {tuple((t["id"], t["source"], t["destination"], t["lamports"]) for t in r["transfers"])
                              for r in decoded}
            row["transfers"] = [dict(t, evidence=sorted({ref for r in decoded for ref in r["evidence"]}))
                                for t in decoded[0]["transfers"]] if len(transfer_facts) == 1 else []
            if not row["transfers"]:
                row.pop("transfers")
        row["instant"] = times[0] if len(times) == 1 else None
        if len(times) > 1:
            row["possible_dates"] = times
        costs.append(row)
        if row["lamports"] and (row["operator_cost_lamports"] is None or not row["instant"]):
            reason = (f'{row["lamports"]} transaction fee lamports; {row["funding"]}' if row["instant"] else
                      f'{row["lamports"]} transaction fee lamports; missing or conflicting cash date; unallocated')
            # A general identity wallet is also used for non-validator activity. Without a verified
            # vote/claim or an operating-payer declaration, this is outside the bounded cost cohort.
            scoped = declared or row["purpose"] == "mixed" or row["operator_cost_lamports"] is not None
            store.network_revisions.append(dict(epoch=row["epoch"], stream="transaction fee", units=row["lamports"],
                times=times, evidence=refs, summary=reason, reason=reason, posting_id=key,
                result_group="Network expenditure" if scoped else "Fees awaiting purpose or allocation evidence",
                affects="operating cost" if scoped else "wallet only"))
    return costs


def account_block_fees(store, vote, identity, slot, block, ref, claims=None):
    for tx in block["transactions"]:
        row = transaction_charge(dict(tx, slot=slot, blockTime=block.get("blockTime")), vote, identity, claims or {}, ref,
                                 getattr(store, "account_mappings", ()), getattr(store, "slot_times", None))
        if row:
            yield row


def network(store, vote, actuals, captures_only, extra, periods, basis):
    # The pinned legacy series identifies the operational identity independently for each epoch.
    ref = providers.SVT + ("/full.body" if vote == onchain.VOTE else "/control.body")
    refs = [] if captures_only else [ref]
    refs.extend(name + "/history.body" for name, _ in pins(extra))
    records = defaultdict(list)
    for source in refs:
        raw = checked_blob(store.raw, None, store.used[source]["sha256"])
        for row in json.loads(raw)["data"]:
            if row["voteId"] == vote:
                records[row["epoch"]].append((source, row))
    history, history_refs = {}, {}
    for epoch, group in records.items():
        history[epoch], history_refs[epoch] = {}, {}
        for field in ("validatorId", "votingFee", "vatDebit", "votingRewardShared"):
            present = [(ref, row[field] if field == "validatorId" else int(row[field]))
                       for ref, row in group if row.get(field) is not None]
            active = active_sources((ref.split("/")[0] for ref, _ in present), getattr(store, "replacements", {}))
            selected = [(ref, value) for ref, value in present if ref.split("/")[0] in active]
            values = {v for _, v in selected}
            if len(values) == 1:
                history[epoch][field] = next(iter(values))
                history_refs[epoch][field] = sorted({ref for ref, _ in selected})
            if len({v for _, v in present}) > 1:
                for ref, value in present:
                    status = ("superseded" if ref.split("/")[0] not in active else
                              "conflicting; withheld" if len(values) > 1 else "active")
                    store.network_revisions.append(dict(epoch=epoch, stream=field, reason=f"{status}: {value}",
                                                        evidence=[ref]))
    claims = {r["reference"]: r.get("instruction") for r in actuals if r["stream"] == "jito"}
    candidates = defaultdict(list)
    for tx, key in finalized_transactions(store):
        epoch = tx["slot"] // SLOTS
        identity = history.get(epoch, {}).get("validatorId")
        row = transaction_charge(tx, vote, identity, claims, key, store.account_mappings, store.slot_times)
        if row:
            if row["payer"] == identity:
                row["evidence"] = sorted(set(row["evidence"] + history_refs[epoch]["validatorId"]))
            candidates[row["id"]].append((key.split("/")[0], row))
    observations = defaultdict(list)
    covered = defaultdict(list)
    for slot, config, block, ref in finalized_blocks(store):
        if config.get("transactionDetails", "full") in {"full", "accounts"} and isinstance(block.get("transactions"), list):
            signatures = {tx["transaction"]["signatures"][0] for tx in block["transactions"]}
            covered[slot].append((ref, signatures))
        epoch = slot // SLOTS
        identity = history.get(epoch, {}).get("validatorId")
        if not isinstance(block.get("transactions"), list):
            fees = ()
        elif config.get("transactionDetails") == "accounts":
            fees = account_block_fees(store, vote, identity, slot, block, ref, claims)
        elif config.get("transactionDetails", "full") == "full" and config.get("encoding") == "jsonParsed":
            fees = (transaction_charge(dict(tx, slot=slot, blockTime=block.get("blockTime")), vote, identity, claims,
                                       ref, store.account_mappings, store.slot_times) for tx in block["transactions"])
        else:
            fees = ()
        for row in fees:
            if row:
                if row["payer"] == identity:
                    row["evidence"].extend(history_refs[epoch]["validatorId"])
                candidates[row["id"]].append((ref.split("/")[0], row))
        if config.get("rewards", True) is True:
            facts = admission_observation(block, slot, vote, ref, store.network_revisions)
            if facts is not None:
                observations[slot].append((ref, facts))
    debits = admission_charges(observations, vote, store, periods, basis)
    return selected_charges(store, candidates, covered) + debits, history, history_refs
