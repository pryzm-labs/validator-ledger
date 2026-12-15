# Data sources

Validator Ledger reads public data only. It never signs a transaction and never needs a private key. This page lists every service the dashboard calls, what each one supplies, and the limits that matter for your results.

## Keys

Both keys are required. The dashboard won't start without them, and a fetch is refused if one goes missing while it runs.

| Key | Used for |
|---|---|
| `SVT_API_KEY` | The keyed epoch history from SVT, JPool's Smart Validator Toolkit |
| `BIRDEYE_API_KEY` | Hourly market prices |

Set a key as an environment variable, or put it in a `.env` file in the project folder. An environment variable wins. The terminal at startup, the setup page and Settings → API keys say whether each key was found. See [Evidence and privacy](EVIDENCE_AND_PRIVACY.md#credentials) for how keys are handled.

## When the dashboard fetches

- **Fetch new data** reads what is missing for the reporting period and reuses what is already saved.
- **Fetch the period again** rereads the period, so provider corrections are picked up.
- **Refresh wallets** rechecks every registered wallet and the included lending positions.
- **Settings → Validator name and icon → Refresh validator info** rereads the validator's published name and icon. Adding a validator and every data fetch read them too.
- Saving a new wallet checks that wallet straight away.

Every fetch runs in the background. A source that fails or pauses leaves its data missing; the other sources carry on, and earlier saved data stays in use.

## Validator earnings

| Source | What it supplies | Notes |
|---|---|---|
| **SVT** (`api.validators.svt.one`, keyed `api.svt.one`) | Per-epoch inflation commission, MEV commission, block rewards, vote cost compensation, shared rewards, vote fees, admission ticket, active stake and validator identity. Also epoch start times, and the epochs at the start and end of the period. | The main epoch history. Read in batches of up to 100 epochs. If the keyed request fails, the public history is tried. SVT is run by JPool. |
| **Trillium** (`api.trillium.so`) | Per-epoch inflation commission, MEV commission, block rewards after the burn, vote cost compensation and active stake | One request per epoch, from epoch 552. Used when SVT has no figure, and as a comparison. Amounts arrive in SOL decimals and are converted to lamports. |
| **Solana RPC** (`api.mainnet-beta.solana.com`) | Finalized inflation rewards, blocks, block times and transactions | Used when you verify an epoch's commissions. Finalized reads only. A rate-limited request is retried twice, 12 seconds apart. |
| **Jito** (`kobe.mainnet.jito.network`) | The validator's MEV commission entitlement and its claim record | Used with the Solana RPC to verify MEV commission. A verified amount wins over provider figures. |

Verification is done one epoch at a time from Reports & evidence.

### Validator name and icon

| Source | What it provides | How it is used |
|---|---|---|
| **Solana RPC** (`api.mainnet-beta.solana.com`) | The vote account's current identity, then the validator-info record that identity signed: name, website, description and icon link | For labels only; never in a figure. A missing record, or more than one, shows as not published. Name, website and description are shortened to 80, 200 and 300 characters. |
| **The icon link** (whatever site the validator lists) | The icon image | Downloaded only over `https` from a host on the public internet, rechecked after each of up to three redirects. At most 512 KB, and only PNG, JPEG, WebP or GIF, checked from the file's contents. SVG is never accepted. Anything else shows the initials instead. |

Published text that looks like a password or key is not shown. A failed read keeps the name and icon read before; if only the icon download fails and its link hasn't changed, the earlier icon stays. The whole icon download, redirects included, must finish within 30 seconds. None of this ever stops or changes a data fetch.

### Known differences between earnings sources

- **Block rewards can differ between SVT and Trillium.** The app keeps both, uses SVT, and flags the difference when it passes the review threshold. See Reports & evidence → Source comparisons.
- **Trillium's vote cost changes meaning at epoch 1064.** Before it, the field is the vote fee. After it, it also includes the admission ticket, so the app shows it for reference and keeps it out of the totals.
- **Trillium uses SOL decimals**, so small rounding differences from lamport sources are expected.
- **A provider's MEV figure can differ from the signed claim.** When you verify an epoch, only the on-chain amount is counted.
- **Agreement is not proof.** SVT, Trillium and other services may draw on the same chain and Jito data.

## Market prices

**Birdeye** (`public-api.birdeye.so`, needs `BIRDEYE_API_KEY`) supplies hourly USD prices for SOL and for three liquid staking tokens: bSOL, definSOL and vSOL.

- For each asset the app reads hourly price history and hourly trade candles in windows of up to 28 days, starting one day before the period.
- The price history can repeat an old price when nothing traded. The app uses the candles to find the last hour with trading. A price more than six hours after the last trade is stale and is not used.
- Each month-end has a separate timestamp lookup. If it is missing, the hourly close is used and labelled.
- The app waits about 1.2 seconds after each request. A rate limit with a short wait is retried once. A refused key or a second rate limit stops the price fetch for that run, and the rest of the fetch carries on.
- Prices, original responses and request parameters are kept in a local price cache. Only successful responses replace earlier prices.

Birdeye's terms govern how you may keep and use its data.

## Your stake

These sources are used only after you register a wallet, except where noted.

| Source | What it supplies | Notes |
|---|---|---|
| **The Vault** (GitHub `SolanaVault/stakebot-data` and `holdings-data`) | Each epoch's directed stake targets, matching awards and pool stake on your validator, plus daily vSOL holdings by wallet | Read for every completed epoch in the period, registered wallets or not. The app pins one repository revision and uses the latest run of each epoch. A missing daily holdings file falls back to earlier days within the epoch. |
| **JPool delegation** (`api.jpool.one/delegation`) | The groups of stake on your validator in an epoch, such as pools and the Solana Foundation | Read with The Vault data for every epoch. Used for matching estimates. It lists only tagged stake, so groups usually add up to less than the validator total. |
| **JPool allocation** (`api.jpool.one/allocation`) | JPool's whole-pool stake, target and buckets on your validator, by epoch | Checked for every completed epoch. A range request finds the published epochs first, in windows of up to 16 epochs. |
| **JPool wallet** (`api.hc.jpool.one`, `api2.jpool.one`) | A wallet's JSOL holdings, manual assignments, current binding and the pool's SOL per JSOL | Current values only. Manual assignments are reserved first; only the rest follows the binding. |
| **SolBlaze** (`stake.solblaze.org`) | A wallet's current custom liquid staking (CLS) target for your vote | Current only. A successful empty answer means a target of zero. |
| **Definity** (`definity.finance`) | A wallet's directed definSOL, its SOL value and matching, plus the pool's current optimizer snapshot | Current only. A stale optimizer snapshot is not used. |
| **Solana RPC** | Native stake accounts delegated to your vote, and the transaction history of each registered wallet | See below. |
| **LST Radar** (`lstradar.com`) | Historical SOL value of bSOL and definSOL by epoch | Only on-chain, non-stale snapshots are used. Reused for 24 hours. |
| **Kamino** (`api.kamino.finance`) | Lending positions that hold a liquid staking token against SOL debt, and their history | See below. |

Current wallet checks for the directed pools are repeated during a period fetch when the last check is more than 24 hours old.

### JPool pacing

Bursts of requests to `api.jpool.one` can trigger an anti-bot challenge page. The dashboard therefore:

- sends one `api.jpool.one` request at a time, at least one second after the previous response;
- pauses `api.jpool.one` requests for **four hours** after a challenge page, and for **five minutes** after a rate limit or three missing epochs in a row;
- treats a challenge page as missing data, never as zero, and keeps any earlier valid answer;
- picks up skipped epochs on the next fetch. **Fetch the period again** also rechecks epochs that were missing.

### Wallet history on the Solana RPC

- **Native stake.** A finalized list of stake accounts delegated to your vote. Accounts are matched to your wallets on this computer. Only accounts where your wallet is the staking authority count as directed; withdraw authority alone does not.
- **Direction history.** For each wallet, from the start of your declared ownership, the app reads finalized signatures and checks transactions that may be pool deposits or direction requests. Each run reads up to eight pages of 500 signatures and 16 transactions, then saves its place and continues next time. For Definity it also checks the wallet's definSOL token account, even one that has since closed, with up to two more pages and 12 transactions per run.
- The public RPC may not keep old transactions. Gaps stay marked as incomplete.

### Kamino

- **Discovery** reads Kamino's list of supported pairs, the wallet's current positions in each market, and up to four pages of 500 wallet events. Pairs are a liquid staking token supported here against SOL debt.
- **History** for an included position reads three series: cumulative profit and loss now, profit and loss over time, and dated position metrics. A history request that fails on the network or with a server error is retried once.
- Kamino offers two ways to price staking tokens: market price, or the token's staking rate. You choose one in the dashboard and it applies to every position.
- Kamino reports whether its accounting for a position is complete, partial or unavailable, and whether history was cut short. A cut-short history is flagged.
- A position is used only if its metrics show a Multiply position with the expected collateral token and only SOL debt.

## Pool rules worth knowing

- **JPool and Definity** publish validator-wide allocations. A matching figure on a validator-wide allocation can include stake attracted by other wallets, so it is not your matching.
- **Definity's** reported deployed matching is a provider figure; on-chain activation can differ.
- **The Vault** awards extra stake to its top directed-stake validators. For epochs 1001 to 1051 the published flags do not reproduce who got the award, so those epochs need an estimate. See [Stake and matching](STAKE_AND_MATCHING.md#the-vault).
- **Current snapshots are not history.** A current target, binding or balance describes the moment it was fetched. Historical figures need dated evidence.
