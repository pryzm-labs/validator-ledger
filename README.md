<img src="docs/logo.svg" width="56" height="56" alt="">

# Validator Ledger

Validator Ledger works out what a Solana validator earned and what it cost to run, month by month. You give it a vote account and a period of completed months. It fetches the validator's history from public sources and combines it with the costs and working hours you enter. The result is a monthly ledger, period totals and exports you can check line by line.

It runs as a small dashboard on your own computer. Nothing is uploaded: the dashboard reads public data, and keeps your costs, wallets and the original source responses in a private folder.

It can also estimate what the validator would have earned without your own stake and the pool matching that stake attracts. That helps you see how much of the result depends on your own delegation.

> Validator Ledger produces estimates for your own analysis. It is not accounting, tax or investment advice. Check the figures before relying on them.

## What it covers

- **Earnings per epoch:** inflation commission, MEV commission and block fees, cross-checked between sources. Conflicting reports are kept, not silently merged.
- **Network costs:** vote transaction fees and validator admission tickets, counted in the period they serve.
- **Your costs:** infrastructure, RPC and software, other costs and the management fee, entered once as recurring values and adjusted per month where needed.
- **Refundable deposits:** money put up and returned, such as a Phase bond found on chain, which you confirm as yours and which counts in costs.
- **Your time:** optional working hours and an hourly rate, shown separately as economic profit.
- **USD values:** historical SOL prices, with gaps shown as gaps rather than as zero.
- **Your stake:** your own wallets, stake directed through pools, your Marinade bond, single-validator liquid staking tokens, SFDP and Marinade matching, and Kamino positions, each shown with its sources and limits.
- **Your validator's name and icon:** read from its public on-chain validator info, so each validator is easy to recognise. A name you give it yourself always wins.

Amounts are counted in lamports and valued with exact decimals. Every estimate is labelled, and a missing figure is shown as missing.

## Requirements

- macOS, Linux or Windows
- Python 3.9 or later
- [uv](https://docs.astral.sh/uv/getting-started/installation/) to install and run it
- An SVT API key and a Birdeye API key (see [API keys](#api-keys))

## Quick start

```sh
git clone https://github.com/pryzm-labs/validator-ledger.git
cd validator-ledger
cp .env.example .env      # then paste your two keys into .env (on Windows: copy .env.example .env)
uv run --locked validator-ledger-dashboard
```

Then open <http://127.0.0.1:8765>.

The dashboard creates a new password each time it starts. The terminal prints the address to open and the full path of `dashboard-access.txt`, which holds the password. Sign in as `ledger`. By default the file is in `~/Library/Application Support/Validator Ledger/practical-dashboard` on macOS, `~/.local/share/validator-ledger/practical-dashboard` on Linux (or under `$XDG_DATA_HOME` when it is set) and `%LOCALAPPDATA%\Validator Ledger\practical-dashboard` on Windows.

| Option | What it does |
|---|---|
| `--home PATH` | Use another data folder. It must be private to you (`chmod 700`) and outside any Git checkout. |
| `--port NUMBER` | Use another port. The default is 8765. |
| `--no-login` | Turn off the password. Other programs on this computer can then open the dashboard. |

The dashboard only listens on this computer. Press Ctrl-C to stop it. Once dependencies are installed, `uv run --locked --offline validator-ledger-dashboard` starts it without checking for packages. Fetching validator history still needs a network connection.

### API keys

The dashboard needs two keys and won't start without both:

| Key | Used for |
|---|---|
| `SVT_API_KEY` | Epoch revenue history from SVT, JPool's Smart Validator Toolkit |
| `BIRDEYE_API_KEY` | Historical SOL, bSOL, definSOL and vSOL prices in USD from Birdeye |

To add them:

1. Copy the template: `cp .env.example .env`. The `.env` file stays on your computer; Git ignores it.
2. Paste each key straight after its `=`, with no quotes or spaces.
3. Start the dashboard. Its first lines say whether it found both keys, and **Settings → API keys** shows the same. Values are never shown.

Keys can also come from environment variables of the same names, which take precedence over `.env`.

**Getting a Birdeye key:** create an account at [bds.birdeye.so](https://bds.birdeye.so/auth/sign-up), open the **Security** tab of the dashboard and choose **Generate key** ([Birdeye's guide](https://docs.birdeye.so/docs/authentication-api-keys)). Your Birdeye plan must allow storing prices locally and replaying them in reports; check [Birdeye's terms](https://birdeye.so/data-api/terms-of-service).

**Getting an SVT key:** SVT is run by JPool at [svt.one](https://svt.one/). JPool's public documentation doesn't describe how API keys are issued, so ask the JPool team for one. JPool's own stake data, which the dashboard also reads, needs no key.

If a key is missing or not valid, the dashboard stops at startup and says in the terminal which key to fix, for example:

```text
Validator Ledger needs both API keys to run.
No Birdeye key (BIRDEYE_API_KEY).
Add keys to .env in the project folder. The README explains how to get them.
```

If a key is removed or broken while the dashboard is running, every fetch is refused with the same explanation until it is fixed. Figures already saved stay visible.

## Using the dashboard

1. **Add a validator.** Setup has four steps:
   - **Validator.** Enter a vote account and choose last month, the last 12 months or your own months. **Check validator** looks the address up and shows the validator's published name before anything is saved. **Fetch history** then finds the epochs in the period and saves the original source responses.
   - **Costs and time**, while the history is fetched.
   - **Your stake (optional).** Paste up to 50 wallet addresses that share an ownership date.
   - **First result.** Revenue and profit for the period, and what is still missing.

   Every step after the first can be skipped, and setup resumes where you left it. If the first fetch stops, you can try again, or change the validator or the period. You can add more validators later and switch between them from the sidebar. **Remove from list** never deletes data.
2. **Monthly ledger.** Under **Recurring costs and time**, enter what is the same most months: mainnet and testnet servers, RPC and software, other costs, the management fee (a percentage of gross revenue or a fixed amount) and your weekly or monthly hours with their rate. Open a month to change it:
   - a blank field uses the recurring value;
   - `0` confirms there was no expense;
   - a management invoice replaces the recurring fee.

   Each month shows whether it is complete, and what is missing if it isn't. The page leads with the results: the **Months** table, then **Earned revenue** in SOL by source. The expense breakdown, break-even workload and Phase bonds fold away below. Recurring costs sit above the months while a month still has nothing entered, and at the end of the page once every month is covered.
3. **Your stake.** Register your public wallets and their ownership dates under **Wallets**. Stake isn't counted for a wallet without an **Owned from** date. You can also add any liquid staking token whose pool stakes only with your validator. **Summary** shows what your stake accounts for over the period, **By epoch** shows the detail behind each estimate, and **Kamino** covers lending positions. To see Overview and Monthly ledger results without your stake and matching, tick the setting under **Scenarios**.
4. **Overview.** **Needs attention** lists what is still missing, with a link to where you fix it. The period cards and the monthly chart show net revenue, operating surplus and profit after your time.
5. **Reports & evidence.** Download monthly and annual CSV files, a printable statement and the evidence behind them. **Source comparisons** shows where sources agree and differ. **Market prices** shows price coverage.
6. **Settings.** Change the reporting period, fetch new data or check for corrections, and choose a light, dark or system appearance.

Saves happen in place. If a save is refused, the form comes back with what you typed and a message next to the field. While a fetch runs, the pages stay open with the last saved figures.

### Reading the figures

Four labels mark a figure that isn't simply recorded:

| Label | Meaning |
|---|---|
| **Estimated** | Modelled, not observed |
| **Partial** | Covers only part of the period |
| **Missing** | Not available yet. You can usually supply it. |
| **Not counted** | Left out of the total, with the reason shown |

On screen, SOL amounts show two decimals; hover for the exact value. `<0.01` marks a small non-zero amount. CSV files and the printable statement keep full precision, down to one lamport; a Kamino figure worked out from USD that is smaller than that shows as `<0.000000001`.

### Where your data lives

Each validator has its own private folder: inside the data folder under `validators/` by default, or the folder you chose. It holds the original source responses (`archive`), stake and Kamino evidence (`practical-stake`), the statements built from them (`practical-statements`), the validator's published name and icon (`validator-info`), and a local price cache.

The dashboard writes unexpected errors and slow pages to `problems.jsonl` in the data folder. Entries leave out amounts, typed values, keys, paths and addresses, so you can share the file when reporting a problem. **Settings → Problems** shows how many entries there are.

## How it works

- [Accounting methodology](docs/ACCOUNTING_METHODOLOGY.md): how earnings, costs, prices and results are calculated.
- [Data sources](docs/DATA_SOURCES.md): what each provider supplies, and its limits.
- [Stake and matching](docs/STAKE_AND_MATCHING.md): your stake, pools, SFDP matching and the "without your stake" estimate.
- [Evidence and privacy](docs/EVIDENCE_AND_PRIVACY.md): what is stored, where, and how it is protected.

## Development

```sh
uv run --locked --group dev pytest -n auto   # the test suite, in parallel
python3 -B scripts/check_privacy.py          # before staging any change
git config --local core.hooksPath hooks      # once per clone: run the privacy check on every commit
```

The app uses the Python standard library plus `python-dotenv`. Tests never touch the network. GitHub runs the test suite (Linux and Windows with Python 3.9 and 3.13, macOS with Python 3.13) and the privacy check on every push to `main` and every pull request. [AGENTS.md](AGENTS.md) has the project rules for contributors and coding agents.

`.gitignore` blocks every file by default. A new file needs its own `!/path` line, which should be reviewed before staging.

## License

Validator Ledger is licensed under the [Apache License 2.0](LICENSE). The bundled Inter and IBM Plex Mono fonts are under the SIL Open Font License; see `validator_ledger/fonts/`.
