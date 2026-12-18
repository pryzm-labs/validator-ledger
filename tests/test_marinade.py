"""Marinade auction results: the bond per epoch and the Stake Matching that depends on the operator, from synthetic files."""
import gzip
import json
import re
from hashlib import sha256

import pytest

from validator_ledger import practical_marinade as marinade
from validator_ledger.practical_multi_stake import COVERAGE

from public_accounts import OLD_WALLET, VOTE

SOL = 10**9
INDEX = marinade.AUCTIONS_INDEX
RESULTS_EXAMPLE = marinade.RESULTS.format(folder="900.10")
CONFIG = {"unprotectedDelegatedStakeDec": "0.1", "unprotectedFoundationStakeDec": "0.3",
          "minUnprotectedStakeToDelegateSol": "1000", "maxUnprotectedStakePerValidatorDec": "0.004"}


def numbers(value):
    """JSON text in the published layout: amounts written "#123.4" become bare JSON numbers."""
    return re.sub(r'"#([-0-9.eE]+)"', r"\1", json.dumps(value, indent=1)).encode()


def entry(vote, *, bond="0", total="30000", self_stake="10000", foundation="0", cap="2000", allocation="0",
          active="0", sam_target="0", mnde_target=None):
    stake = {"externalActivatedSol": "#" + total, "marinadeSamTargetSol": "#" + sam_target}
    if mnde_target is not None:
        stake["marinadeMndeTargetSol"] = "#" + mnde_target
    return {"voteAccount": vote, "clientVersion": "4.5.0", "bondBalanceSol": "#" + bond,
            "claimableBondBalanceSol": "#" + bond, "totalActivatedStakeSol": "#" + total,
            "marinadeActivatedStakeSol": "#" + active, "foundationStakeSol": "#" + foundation,
            "selfStakeSol": "#" + self_stake, "values": {"bondBalanceSol": "#" + bond}, "auctionStake": stake,
            "unprotectedStakeCapSol": "#" + cap, "unprotectedStakeSol": "#" + allocation, "samEligible": True}


def results(epoch, *validators, tvl="5000000.123456789"):
    return numbers({"auctionData": {"epoch": epoch, "validators": list(validators), "rewards": {},
                                    "stakeAmounts": {"networkTotalSol": "#415918092.8516908",
                                                     "marinadeSamTvlSol": "#" + tvl,
                                                     "marinadeRemainingSamSol": "#4.3655745685100555e-11"}},
                    "winningTotalPmpe": "#0.18132550061944339"})


def config_text():
    published = {"rewardsEpochsCount": "#10", "minBondBalanceSol": "#7"}
    published.update({key: "#" + value for key, value in CONFIG.items()})
    return numbers(published)


def index(*names, truncated=False):
    """The auctions folder as the Git Trees API lists it: one row per entry, folders typed "tree"."""
    rows = [{"path": ".gitkeep", "mode": "100644", "type": "blob", "sha": "0" * 40}]
    rows += [{"path": n, "mode": "040000", "type": "tree", "sha": "0" * 40} for n in names]
    return json.dumps({"sha": "0" * 40, "tree": rows, "truncated": truncated}).encode()


def corrupt_gzip(text):
    """A gzip header followed by an invalid deflate block: expanding it raises zlib.error."""
    packed = bytearray(gzip.compress(text))
    packed[10] = 0xFF
    return bytes(packed)


def results_url(name):
    return marinade.RESULTS.format(folder=name)


def config_url(name):
    return marinade.CONFIG.format(folder=name)


class Reader:
    def __init__(self, files):
        self.files, self.urls = files, []

    def __call__(self, url):
        self.urls.append(url)
        answer = self.files.get(url, (404, b"404: Not Found"))
        if isinstance(answer, Exception):
            raise answer
        return answer


def publish(auctions, extra=None):
    """auctions maps a folder name to its results text; every folder gets the current config."""
    files = {INDEX: (200, index(*auctions))}
    for name, body in auctions.items():
        files[results_url(name)] = (200, body)
        files[config_url(name)] = (200, config_text())
    files.update(extra or {})
    return Reader(files)


def test_coverage_words_match_the_stake_model():
    assert {marinade.RECORD, marinade.ABSENT, marinade.MISSING, marinade.FAILED} <= set(COVERAGE)


def test_the_highest_slot_auction_supplies_the_epoch():
    folders = ["900.100", "900.250", "901.5"]
    assert marinade.auction_for_epoch(folders, 900) == "900.250"
    assert marinade.auction_for_epoch(folders, 901) == "901.5"
    assert marinade.auction_for_epoch(folders, 902) is None
    assert marinade.auction_for_epoch([".gitkeep", "900.9", "9000.1"], 900) == "900.9"


def test_sol_amounts_convert_exactly_to_lamports():
    from decimal import Decimal
    assert marinade.sol_lamports("408.545") == 408_545_000_000
    assert marinade.sol_lamports(Decimal("0.687981398")) == 687_981_398
    assert marinade.sol_lamports("0.0000000005") == 1
    assert marinade.sol_lamports("0.0000000004") == 0
    assert marinade.sol_lamports(1000) == 1000 * SOL
    assert marinade.sol_lamports("4.3655745685100555E-11") == 0
    with pytest.raises(TypeError):
        marinade.sol_lamports(0.5)


def test_bond_is_a_record_missing_file_is_missing_and_absent_validator_is_zero(tmp_path):
    read = publish({"900.10": results(900, entry(VOTE, bond="408.545")),
                    "901.10": results(901, entry(OLD_WALLET, bond="12.5"))})
    outcome = marinade.capture_auctions(tmp_path, VOTE, [900, 901, 902], read=read)
    assert outcome == {"saved": 2, "failed": []}
    assert marinade.bond_lamports(tmp_path, VOTE, [900, 901, 902]) == {
        900: ("historical record", 408_545_000_000), 901: ("confirmed absent", 0), 902: ("missing history", None)}
    saved = marinade.auction(tmp_path, VOTE, 900)
    assert saved["present"] is True and saved["validator"]["bondBalanceSol"] == "408.545"
    assert saved["tvl_sol"] == "5000000.123456789" and saved["config"] == CONFIG
    assert marinade.auction(tmp_path, VOTE, 901)["present"] is False
    assert marinade.auction(tmp_path, VOTE, 902) is None
    # Only the validator's own entry is saved beside the frozen file, never the other validators.
    assert "voteAccount" in json.dumps(saved["validator"]) and OLD_WALLET not in json.dumps(
        marinade.auction(tmp_path, VOTE, 901))


def test_a_period_without_any_bond_is_confirmed_absent_throughout(tmp_path):
    read = publish({"900.10": results(900, entry(VOTE, bond="0")), "901.10": results(901, entry(OLD_WALLET))})
    marinade.capture_auctions(tmp_path, VOTE, [900, 901, 902], read=read)
    assert marinade.bond_lamports(tmp_path, VOTE, [900, 901, 902]) == {
        900: ("confirmed absent", 0), 901: ("confirmed absent", 0), 902: ("confirmed absent", 0)}
    # Without a single saved file nothing is confirmed.
    assert marinade.bond_lamports(tmp_path, VOTE, [950]) == {950: ("missing history", None)}


def test_cap_reproduces_the_published_example():
    tvl = 5_000_000 * SOL
    assert marinade.matching_cap(13_943_430_000_000, 10 * SOL, 0, 0, 0, tvl, CONFIG) == 1_393_343_000_000
    assert marinade.matching_cap(9_000 * SOL, 0, 0, 0, 0, tvl, CONFIG) == 0
    # 0.1 x (30,000 - 10,000 - 4,000 - 6,000) + 0.3 x (4,000 - 1,000) = 1,000 + 900
    assert marinade.matching_cap(30_000 * SOL, 10_000 * SOL, 4_000 * SOL, 6_000 * SOL, 1_000 * SOL, tvl,
                                 CONFIG) == 1_900 * SOL
    # Negative terms count as zero, and 0.004 x TVL caps the result.
    assert marinade.matching_cap(10_000 * SOL, 20_000 * SOL, 5_000 * SOL, 0, 9_000 * SOL, tvl, CONFIG) == 0
    assert marinade.matching_cap(10**7 * SOL, 0, 0, 0, 0, 300_000 * SOL, CONFIG) == 1_200 * SOL


def test_dependent_matching_scales_the_previous_allocation(tmp_path):
    read = publish({"900.10": results(900, entry(VOTE, allocation="2000")),
                    "901.10": results(901, entry(VOTE, active="1500", cap="2000"))})
    marinade.capture_auctions(tmp_path, VOTE, [901], read=read)
    # Cap without the operator: 0.1 x (30,000 - 10,000 - 0 - 10,000) = 1,000 SOL.
    found = marinade.dependent_matching(tmp_path, VOTE, 901, 10_000 * SOL, 0)
    assert found == {"lamports": 750 * SOL, "estimated": True, "issues": [], "auction": "901.10"}
    assert marinade.dependent_matching(tmp_path, VOTE, 816, 10_000 * SOL, 0)["lamports"] == 0

    gap = tmp_path / "gap"
    gap.mkdir(mode=0o700)
    marinade.capture_auctions(gap, VOTE, [901], read=publish({"901.10": results(901, entry(VOTE, active="1500"))}))
    missing = marinade.dependent_matching(gap, VOTE, 901, 10_000 * SOL, 0)
    assert missing["lamports"] is None and missing["estimated"] is True and missing["issues"]


@pytest.mark.parametrize("published", ["2500", "1200"])
def test_a_cap_that_disagrees_with_the_formula_is_reported_and_never_counted_as_yours(tmp_path, published):
    read = publish({"900.10": results(900, entry(VOTE, allocation="2000")),
                    "901.10": results(901, entry(VOTE, active="1500", cap=published))})
    marinade.capture_auctions(tmp_path, VOTE, [901], read=read)
    found = marinade.dependent_matching(tmp_path, VOTE, 901, 10_000 * SOL, 0)
    # The rule on both sides: with you 0.1 x (30,000 - 10,000) = 2,000 SOL, without you 1,000 SOL,
    # so 1,500 x (2,000 - 1,000) / 2,000 = 750 SOL whatever cap Marinade published.
    assert found["lamports"] == 750 * SOL
    assert len(found["issues"]) == 1 and f"{int(published):,}.00 SOL" in found["issues"][0]
    assert "2,000.00 SOL" in found["issues"][0]


def test_an_auction_without_matching_settings_gives_no_estimate(tmp_path):
    # Older results carry no epoch, no matching figures and no matching config.
    mine = {k: v for k, v in entry(VOTE, bond="3.5").items() if not k.startswith(("unprotected", "selfStake"))}
    old = numbers({"auctionData": {"validators": [mine], "stakeAmounts": {
        "marinadeSamTvlSol": "#7990176.1179120615", "marinadeMndeTvlSol": "#0"}}})
    read = publish({"900.10": results(900, entry(VOTE, allocation="2000")), "901.10": old},
                   {config_url("901.10"): (404, b"404: Not Found")})
    assert marinade.capture_auctions(tmp_path, VOTE, [901], read=read) == {"saved": 2, "failed": []}
    assert marinade.auction(tmp_path, VOTE, 901)["config"] == {}
    assert marinade.bond_lamports(tmp_path, VOTE, [901]) == {901: ("historical record", 3_500_000_000)}
    found = marinade.dependent_matching(tmp_path, VOTE, 901, 0, 0)
    assert found["lamports"] is None and found["issues"]


def test_a_failed_read_is_listed_and_earlier_files_are_kept(tmp_path):
    first = publish({"900.10": results(900, entry(VOTE, bond="5"))})
    assert marinade.capture_auctions(tmp_path, VOTE, [900], read=first) == {"saved": 1, "failed": []}

    second = publish({"900.10": results(900, entry(VOTE, bond="5")), "901.10": results(901, entry(VOTE))},
                     {results_url("901.10"): (503, b"busy")})
    assert marinade.capture_auctions(tmp_path, VOTE, [900, 901], read=second) == {"saved": 0, "failed": [901]}
    assert results_url("900.10") not in second.urls      # a saved auction is not read again
    assert marinade.bond_lamports(tmp_path, VOTE, [900, 901]) == {
        900: ("historical record", 5 * SOL), 901: ("retrieval failed", None)}

    broken = Reader({INDEX: OSError("offline")})
    assert marinade.capture_auctions(tmp_path, VOTE, [900, 901, 902], read=broken) == {
        "saved": 0, "failed": [901, 902]}
    assert broken.urls == [INDEX]
    # An unread index confirms nothing: 902 is a failed read, never confirmed absent.
    assert marinade.bond_lamports(tmp_path, VOTE, [900, 901, 902]) == {
        900: ("historical record", 5 * SOL), 901: ("retrieval failed", None), 902: ("retrieval failed", None)}



def test_only_a_saved_auction_or_a_complete_listing_index_counts_as_checked(tmp_path):
    roots = {}
    for name in ("offline", "listed", "empty", "saved"):
        roots[name] = tmp_path / name
        roots[name].mkdir(mode=0o700)
    # Failed index reads alone check nothing, however often they happen: offline, then a 403 rate limit.
    for read in (Reader({INDEX: OSError("offline")}), Reader({INDEX: (403, b"rate limit exceeded")})):
        assert marinade.capture_auctions(roots["offline"], VOTE, [900], read=read)["failed"] == [899, 900]
    assert not marinade.auctions_checked(roots["offline"], VOTE)
    # A complete index is a check, even when the auctions it lists then fail to load.
    listed = Reader({INDEX: (200, index("899.10", "900.10"))})
    assert marinade.capture_auctions(roots["listed"], VOTE, [900], read=listed) == {"saved": 0, "failed": [899, 900]}
    assert marinade.auctions_checked(roots["listed"], VOTE)
    # An index listing no auctions at all confirms nothing: a gap named like an unreachable index.
    empty = marinade.capture_auctions(roots["empty"], VOTE, [900], read=Reader({INDEX: (200, index())}))
    assert empty == {"saved": 0, "failed": [899, 900]}
    assert not marinade.auctions_checked(roots["empty"], VOTE)
    assert marinade.bond_lamports(roots["empty"], VOTE, [900]) == {900: ("retrieval failed", None)}
    # Once an auction is saved, a later failed index leaves those epochs failed and named, not unchecked.
    marinade.capture_auctions(roots["saved"], VOTE, [900], read=publish({"900.10": results(900, entry(VOTE))}))
    marinade.capture_auctions(roots["saved"], VOTE, [905], read=Reader({INDEX: OSError("offline")}))
    assert marinade.auctions_checked(roots["saved"], VOTE)
    assert marinade.bond_lamports(roots["saved"], VOTE, [905]) == {905: ("retrieval failed", None)}


def test_the_index_lists_the_auctions_folder_through_the_git_trees_api():
    assert INDEX == "https://api.github.com/repos/marinade-finance/ds-sam-pipeline/git/trees/main:auctions"


def test_an_index_past_1000_folders_is_read_and_a_truncated_one_is_a_failed_read(tmp_path):
    folders = {f"{n}.1": results(n, entry(VOTE, bond="5")) for n in range(1, 1501)}
    read = publish(folders)
    assert marinade.capture_auctions(tmp_path, VOTE, [1400], read=read) == {"saved": 2, "failed": []}
    assert marinade.bond_lamports(tmp_path, VOTE, [1400]) == {1400: ("historical record", 5 * SOL)}
    cut = tmp_path / "cut"
    cut.mkdir(mode=0o700)
    truncated = publish(folders, {INDEX: (200, index(*folders, truncated=True))})
    assert marinade.capture_auctions(cut, VOTE, [1400], read=truncated) == {"saved": 0, "failed": [1399, 1400]}
    assert truncated.urls == [INDEX]


def test_a_corrupt_gzip_response_leaves_a_gap_instead_of_failing_the_fetch(tmp_path):
    good = {"900.10": results(900, entry(VOTE, bond="5"))}
    roots = {}
    for name in ("index", "results", "config"):
        roots[name] = tmp_path / name
        roots[name].mkdir(mode=0o700)
    bad_index = publish(good, {INDEX: (200, corrupt_gzip(index("900.10")))})
    assert marinade.capture_auctions(roots["index"], VOTE, [900], read=bad_index) == {"saved": 0, "failed": [899, 900]}
    bad_results = publish({"900.10": corrupt_gzip(good["900.10"])})
    assert marinade.capture_auctions(roots["results"], VOTE, [900], read=bad_results) == {"saved": 0, "failed": [900]}
    assert marinade.bond_lamports(roots["results"], VOTE, [900]) == {900: ("retrieval failed", None)}
    bad_config = publish(good, {config_url("900.10"): (200, corrupt_gzip(config_text()))})
    assert marinade.capture_auctions(roots["config"], VOTE, [900], read=bad_config) == {"saved": 1, "failed": [900]}
    assert marinade._state(roots["config"], VOTE, 900)["config_status"] == "retrieval failed"


def test_grey_notes_name_auction_and_mnde_stake_with_their_epochs(tmp_path):
    read = publish({"900.10": results(900, entry(VOTE, sam_target="1234.5", mnde_target="0")),
                    "901.10": results(901, entry(VOTE, sam_target="2000", mnde_target="40.25")),
                    "902.10": results(902, entry(VOTE))})
    marinade.capture_auctions(tmp_path, VOTE, [900, 901, 902], read=read)
    notes = marinade.grey_notes(tmp_path, VOTE, [900, 901, 902])
    assert notes == [
        "Marinade auction stake you won by bidding is not removed: up to 2,000.00 SOL in epochs 900 to 901.",
        "MNDE Enhanced Stake is not removed: up to 40.25 SOL in epoch 901."]
    assert marinade.grey_notes(tmp_path, VOTE, [902]) == []


def test_a_gzip_response_is_frozen_as_delivered_and_read_the_same(tmp_path):
    plain = results(900, entry(VOTE, bond="408.545", allocation="2000"))
    packed = gzip.compress(plain)
    read = publish({"900.10": packed, "901.10": gzip.compress(results(901, entry(VOTE, active="1500", cap="2000")))},
                   {INDEX: (200, gzip.compress(index("900.10", "901.10")))})
    assert marinade.capture_auctions(tmp_path, VOTE, [901], read=read) == {"saved": 2, "failed": []}
    record = marinade._state(tmp_path, VOTE, 900)["sources"]["results"]
    assert record["sha256"] == sha256(packed).hexdigest() and record["bytes"] == len(packed)
    frozen = tmp_path / "practical-stake" / VOTE / "raw" / record["sha256"]
    assert frozen.read_bytes() == packed
    assert marinade.bond_lamports(tmp_path, VOTE, [900]) == {900: ("historical record", 408_545_000_000)}
    assert marinade.dependent_matching(tmp_path, VOTE, 901, 10_000 * SOL, 0)["lamports"] == 750 * SOL


def test_the_default_reader_asks_for_gzip():
    request = marinade._request(RESULTS_EXAMPLE)
    assert request.get_header("Accept-encoding") == "gzip" and request.full_url == RESULTS_EXAMPLE


def test_a_body_that_unpacks_past_the_limit_is_a_failed_read(tmp_path, monkeypatch):
    monkeypatch.setattr(marinade, "UNPACKED_LIMIT", 1000)
    huge = gzip.compress(results(900, entry(VOTE, bond="5"), *(entry(OLD_WALLET) for _ in range(5))))
    read = publish({"900.10": huge})
    assert marinade.capture_auctions(tmp_path, VOTE, [900], read=read) == {"saved": 0, "failed": [900]}
    assert marinade.bond_lamports(tmp_path, VOTE, [900]) == {900: ("retrieval failed", None)}


@pytest.mark.stake_pool_fetch
def test_a_failing_marinade_source_leaves_revenue_and_other_stake_saved(tmp_path, monkeypatch):
    from test_lst import FETCH_STEPS, POOL, fetch_example
    from validator_ledger import practical_lst

    broken = Reader({INDEX: OSError("synthetic outage")})
    root, job, labels, _ = fetch_example(tmp_path, monkeypatch, broken)
    assert job["state"] == "Complete"
    assert [label for label in labels if label in FETCH_STEPS] == FETCH_STEPS
    assert broken.urls == [INDEX]
    # Epochs 799 to 801 were needed: none could be read, and none is confirmed absent.
    assert "Marinade auction results: 3 epochs missing." in job["message"]
    assert "Historical revenue updated." in job["message"]
    assert set(marinade.bond_lamports(root, VOTE, [800, 801]).values()) == {("retrieval failed", None)}
    state = practical_lst._pool_state(root, VOTE, POOL)
    assert state["epochs"]["800"]["coverage"] == "historical record"
