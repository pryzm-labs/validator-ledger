# Validator Ledger · guide for coding agents

Validator Ledger estimates the historical profitability of a Solana validator from its vote account and a reporting period. A local dashboard combines epoch earnings, vote and admission fees, historical prices, monthly costs and optional operator time. It can also show results without the operator's own stake and the pool matching it attracts. Read [README.md](README.md) for what the app does and how to run it. The [accounting methodology](docs/ACCOUNTING_METHODOLOGY.md), [data sources](docs/DATA_SOURCES.md) and [evidence and privacy](docs/EVIDENCE_AND_PRIVACY.md) docs hold the rules the code follows.

## Commands

```sh
uv run --locked validator-ledger-dashboard                 # the dashboard at http://127.0.0.1:8765
uv run --locked --group dev pytest -n auto                 # the whole suite, in parallel (about ten seconds)
python3 -B scripts/check_privacy.py                        # before staging anything
git config --local core.hooksPath hooks                    # once per clone: the pre-commit privacy hook
```

The app runs on the Python standard library plus `python-dotenv`. Ask before adding a dependency.

## Where things are

| Area | Files |
|---|---|
| Revenue per epoch | `practical_revenue_sources.py` captures responses and their parameters. `practical_revenue.py` reconciles commission credits, then SVT fields, then Trillium fields, and keeps conflicting observations. `onchain.py`, `commission_capture.py`, `providers.py` and `network_costs.py` read the chain and the providers. |
| Epoch → month → year | `allocation.py`, `amounts.py`, `practical_market_prices.py`, `practical_finance.py`, `practical_statement.py` |
| Stake, matching and capital | `practical_stake*.py`, `practical_multi_stake.py`, `practical_directed_*.py`, `practical_sfdp.py`, `practical_kamino_*.py`, `practical_position_pnl.py` |
| Server | `dashboard.py` (page shell, CLI), `dashboard_http.py` (loopback HTTP, sign-in, CSP, static files), `keys.py` (the two required API keys: startup and fetch gates) and `validator_info.py` (the validator's published name and icon, with the guarded icon download) |
| Pages | `practical_dashboard.py` (routing and shared helpers), `practical_overview.py`, `practical_monthly.py`, `practical_stake_tabs.py`, `practical_capital_dashboard.py`, `practical_reports.py`, `practical_setup.py` (setup's first step: checking the address and creating the validator) and `practical_setup_steps.py` (its later steps, resuming, and wallets entered while a fetch runs) |
| Saves and jobs | `practical_actions.py` (form saves), `practical_forms.py` (stamps and form homes), `practical_jobs.py` (background fetches) |
| Front end | `dashboard.css` (one stylesheet with light and dark tokens) and small scripts such as `page-swap.js` and `month-picker.js` |
| Tests | `tests/`, with `server.py` (a test server driven through the real forms) and `public_accounts.py` (public example addresses) |

## Rules

**Privacy and safety**
- Develop with synthetic fixtures or unrelated public validators only. Never add real operators' wallets, invoices, contracts or other private records to the repository, tests or docs.
- Call the blockchain and data providers read-only. Never sign transactions or handle private keys.
- Never print, read aloud or copy `.env` or any credential. Keys come from the environment or the ignored `.env`; `SVT_API_KEY` and `BIRDEYE_API_KEY` are both required to run. Tests stub both out and lift the key gate; a test marked `reads_keys` must set both credentials itself, and a socket guard refuses any connection that isn't local.
- `.gitignore` denies everything by default. A new file needs its own `!/path` line, and that line deserves review. Run the privacy check before staging; the pre-commit hook runs it again on what is staged.
- Don't push, publish, upload or turn on telemetry unless a maintainer asks.

**Tests**
- Write the failing test first, then the code. Derive expected figures independently of the code under test.
- Tests never touch the network. Build workspaces inside function-scoped pytest fixtures from synthetic sources. A test server gets credential functions that return nothing.
- Exercise the real entry points: HTTP requests against a test server, the CLI, the exported files.

**Accounting**
- Count amounts in integer base units (lamports) and value them with `Decimal`. Never use floats for money.
- Recognise each economic event once, across sources, accounts and settlement.
- Keep recorded results, estimates, imputed labour, funding and scenario adjustments separate. Label an estimate with its source, period and financial effect, and show missing data as missing rather than zero.
- Record gaps, conflicts and the limits of every cross-check. Keep the original response bytes and retrieval parameters apart from anything derived from them.

**Interface**
- Pages are server-rendered HTML strings. They must also work without JavaScript; scripts only improve them.
- Scripts are pinned by hash in the Content-Security-Policy, and the pins are computed when the server starts. Restart the server after changing a script.
- Use the design tokens in `dashboard.css`: colours from tokens, the `--size-1` to `--size-6` type scale, radii of 6 or 10 px, and weights of 400, 500 or 600. `tests/test_visual_system.py` enforces these.
- Keep each `practical_*.py` under 600 lines; a test checks this.
- Write for validator operators, not developers. Use plain words, short tooltips and provider-neutral wording.

**Changes**
- Read the existing code and docs first. Keep changes small and use the simplest design that works.
- Check visible changes in a browser against a synthetic workspace, in light and dark and at phone width.
- Update the README and the matching doc in `docs/` when behaviour or a rule changes.
