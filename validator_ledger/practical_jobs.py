"""Background fetch jobs: one at a time, saving only what they changed, logging failures."""
from copy import deepcopy
from datetime import timedelta
from functools import cache
from threading import Thread
from time import time
from uuid import uuid4

from . import dashboard_problems as problems
from . import practical_statement as model, validator_info
from .allocation import utc
from .dashboard_profile import InputError, read_profile, write_profile
from .practical_dashboard import check_completed_month


def job(app, profile, kind, message, work, total=None):
    from .keys import require
    require()
    root = app.root
    if profile.get("job", {}).get("state") == "Running":
        raise InputError("A fetch is running. This can be started when it finishes.")
    initial = dict(id=uuid4().hex, kind=kind, state="Running", message=message, started=int(time()),
                   completed=0, total=total, gaps=0)
    profile["job"] = initial
    write_profile(root, profile)
    app.retrieval_progress = initial
    snapshot = deepcopy(profile)

    def store(candidate, outcome=None):
        """Save what the job changed and nothing else, so inputs saved while it ran are kept. Call under app.lock."""
        saved = read_profile(root)
        for key in set(candidate) | set(snapshot):
            if key not in ("job", "revision") and candidate.get(key) != snapshot.get(key):
                if key in candidate:
                    saved[key] = candidate[key]
                else:
                    saved.pop(key, None)
        if outcome is not None:
            saved["job"] = outcome
        write_profile(root, saved)

    def progress(activity, completed=None, total=None, gaps=0):
        # Live updates stay in memory. Only the start and outcome change the saved workspace revision.
        with app.lock:
            update = dict(app.retrieval_progress, message=activity)
            if completed is not None:
                update.update(completed=completed, total=total, gaps=gaps)
            app.retrieval_progress = update

    progress.store = store

    def run():
        try:
            candidate = dict(profile)
            outcome = work(candidate, progress)
            status = dict(state="Complete", message=outcome or "Historical revenue updated.")
        except Exception as exc:
            candidate = dict(profile)
            status = dict(state="Failed", message=f'Retrieval stopped. Last step: {app.retrieval_progress["message"]}.')
            problems.record(app.home, "fetch", method="FETCH", job=kind, error=exc, step=app.retrieval_progress["message"])
        with app.lock:
            try:
                store(candidate, dict(app.retrieval_progress, **status))
            except Exception as exc:
                # Any failure to save ends the fetch, so it never shows as running forever.
                problems.record(app.home, "fetch", method="FETCH", job=kind, error=exc, step=app.retrieval_progress["message"])
                app.retrieval_progress = dict(initial, state="Failed", message="The dashboard could not save the retrieval result. Check the workspace directory and retry.")
                return
            app.retrieval_progress = None
            settle_waiting_wallets(app, root, check=status["state"] == "Complete")
    app.worker = Thread(target=run, daemon=True)
    app.worker.start()


def settle_waiting_wallets(app, root, *, check):
    """Register wallets entered in setup while a fetch ran and, once there is a statement, check them together.
    Call under app.lock with no fetch running. A failure is logged and leaves them waiting; it never undoes the fetch."""
    from .practical_setup_steps import register_waiting
    try:
        profile = read_profile(root)
        saved = register_waiting(root, profile)
        if saved and check and profile.get("revenue_digest"):
            refresh_wallets(app, profile, saved, refresh=False)
    except InputError:
        pass        # a key was removed meanwhile: the wallets are registered, and the next fetch reads them
    except Exception as exc:
        problems.record(app.home, "fetch", method="FETCH", job="wallets", error=exc, step="Registering setup wallets")


def capture_delegation(root, vote, epochs, progress, *, reingest=False):
    from . import practical_stake as stake
    from .practical_stake_sources import jpool_composition_needs_retry, retry_jpool_composition
    requested = []
    for e in epochs:
        prior = {} if reingest else stake.read_capture(root, vote, e["epoch"])[0]
        if not prior or jpool_composition_needs_retry(root, vote, prior):
            requested.append((e, prior))
    if not requested:
        return "Reused saved delegation records."
    saved = gaps = 0
    total = len(requested)
    index_data = None
    if any(not prior for _, prior in requested):
        progress("Reading the public Vault snapshot index", 0, total)
        index_data = stake.vault_index(root, vote)
    for index, (e, prior) in enumerate(requested):
        epoch = e["epoch"]
        day = (utc(e["end"]) - timedelta(microseconds=1)).date().isoformat()

        def activity(label):
            progress(f"{label} · epoch {epoch}", index, total, gaps)

        try:
            if prior:
                activity("Retrying JPool delegation")
                result = retry_jpool_composition(root, vote, epoch, prior)
            else:
                activity("Fetching historical delegation")
                result = stake.capture_vault(root, vote, epoch, day, index=index_data, on_progress=activity,
                                             start_day=utc(e["start"]).date().isoformat())
            saved += 1
            gaps += bool(result.get("issues"))
        except (ValueError, KeyError, OSError):
            gaps += 1
        progress(f"Checked historical delegation for epoch {epoch}", index + 1, total, gaps)
    message = f"Saved historical delegation records for {saved} of {total} epochs."
    if gaps:
        message += f" {gaps} {'epoch has' if gaps == 1 else 'epochs have'} coverage gaps."
    return message


def retrieve(app, p, verify_epochs=(), *, reingest=False, include_stake=False):
    from .practical_revenue import capture_history
    from .practical_market_prices import backfill
    check_completed_month(p["end_month"])
    root = app.root
    def work(candidate, progress):
        if not candidate.get("public_example"):
            progress("Reading the validator's name and icon")
            validator_info.refresh(root, candidate["vote"])      # never raises; a failed read keeps the earlier cache
        if not candidate.get("public_example") or verify_epochs:
            saved = candidate.get("captures", [])
            pins = capture_history(root, candidate["vote"], candidate["start_month"], candidate["end_month"],
                                   captures=saved, reingest=reingest, verify_epochs=verify_epochs, on_progress=progress,
                                   include_prices=False)
            candidate["captures"] = saved + list(pins)
        price_notice = ""
        if include_stake and not candidate.get("public_example"):
            price_notice = backfill(root, candidate["start_month"], candidate["end_month"], progress, reingest=reingest)
        progress("Building the monthly statement from saved evidence")
        model.publish(root, candidate)
        if not include_stake:
            return None
        message = " ".join(filter(None, ("Historical revenue updated.", price_notice)))
        if not candidate.get("public_example"):
            # Keep the new statement usable if an optional stake source fails.
            with app.lock:
                progress.store(candidate)
                p.update(candidate)
                app.retrieval_progress = dict(app.retrieval_progress, revenue_ready=True)
            from .practical_capital_dashboard import capture_personal_sources
            message += " " + capture_personal_sources(root, candidate, model.revenue(root, candidate), progress, reingest=reingest)
        return message
    kind = "verification" if verify_epochs else "revenue"
    job(app, p, kind, "Preparing the reporting period", work)


def refresh_validator_info(app, profile):
    root, vote = app.root, profile["vote"]

    def work(candidate, progress):
        progress("Reading the validator's name and icon")
        return validator_info.refresh(root, vote).get("refresh_problem") or "Validator name and icon updated."

    job(app, profile, "validator-info", "Reading the validator's name and icon", work)
    return profile["job"]["id"]


def refresh_wallets(app, profile, registry, *, refresh):
    from .practical_capital_dashboard import capture_directed_history, capture_kamino_history, capture_wallet_sources
    from .practical_kamino_positions import positions

    root = app.root
    vote = profile["vote"]

    def work(candidate, progress):
        notice = capture_wallet_sources(root, vote, registry, progress, refresh=refresh)
        if not candidate.get("public_example"):
            @cache
            def earning_epochs():
                return model.revenue(root, candidate)["epochs"]

            directed = capture_directed_history(root, candidate, registry, progress, get_epochs=earning_epochs)
            if directed:
                notice += " " + directed
        if refresh:
            history = capture_kamino_history(root, candidate, positions(root, vote), progress, refresh=True)
            if history:
                notice += " " + history
        return notice

    job(app, profile, "wallets", "Preparing wallet checks", work)
    return profile["job"]["id"]
