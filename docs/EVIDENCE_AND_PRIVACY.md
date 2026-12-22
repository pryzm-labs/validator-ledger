# Evidence and privacy

Validator Ledger runs on your computer and keeps your data there. This page explains what it stores, how it keeps original data apart from its own figures, and how the local server, keys and chain access are protected.

## Where your data lives

The dashboard keeps everything in a **dashboard home**. By default this is:

```text
~/Library/Application Support/Validator Ledger/practical-dashboard   # macOS
~/.local/share/validator-ledger/practical-dashboard                  # Linux, or $XDG_DATA_HOME/validator-ledger/…
%LOCALAPPDATA%\Validator Ledger\practical-dashboard                 # Windows
```

Start the dashboard with `--home <folder>` to use another folder. Each validator gets its own **workspace**, either inside the home under `validators/` or in a folder you choose when you set it up.

The app refuses a home or workspace that:

- anyone other than you can read (it must be mode 700); or
- is inside a Git checkout.

On Windows the first check doesn't run: Windows controls access with its own permissions, which the app can't read without extra software. By default only your account and the computer's administrators can open your local AppData folder, so keep the dashboard home and workspaces inside your own user folder, not in a shared or synced one.

A workspace folder must also be given as a full path, must not be a symbolic link, and must be empty or an existing workspace.

Files it writes can be read by you only (on Windows, by your account's default permissions). Nothing is uploaded, and the app sends no usage data.

### What is stored

| Where | What |
|---|---|
| Dashboard home | The list of workspaces, the active workspace, your theme, a problem log, and the access password file while the dashboard runs |
| Workspace profile | Vote account, reporting period, saved source captures and settings |
| Monthly inputs | Your monthly costs, operator time, recurring values and currency conversion receipts |
| Source archive | Original responses for epoch earnings, prices and verified commissions, each with its retrieval record |
| Stake folder | Registered wallets, your stake records, SFDP inputs, pool and wallet checks, lending positions and their original responses |
| Statements | Each built statement, saved under its own SHA-256 digest |
| Price cache | Hourly and month-end market prices with the original responses |
| Validator info | The validator's published name, website, description and icon, with the original RPC responses and their request records |

Monthly inputs are entered on the **Monthly ledger** page, one month at a time or as recurring values. To keep a copy, back up the workspace folder.

## Original data and derived figures

The app keeps what a source said apart from what the app worked out.

- **Original responses** are saved byte for byte, named by their SHA-256 digest, and made read-only. A digest that is already present is never overwritten.
- **Retrieval records** sit beside them: the address, method, request body for chain reads, HTTP status, UTC time, size and digest.
- **Failed requests are kept too**, with their status, so a failure is never mistaken for an empty answer.
- **Derived figures**, such as a statement or a parsed stake record, are separate files that point to the responses they used.
- **Every read checks the digest.** If a file no longer matches, the app stops rather than using it.
- **A failed refresh keeps the earlier data.** A new capture replaces an old one only when it succeeds.
- **Manual inputs are dated.** Stake records, SFDP inputs and Kamino amounts you enter are saved as dated revisions with your stated source.

Every saved response and every text you enter is screened for things that look like keys, passwords, private keys or seed phrases. Anything that matches is refused and its content is not shown.

## Exports

Reports & evidence offers:

| Export | Contents |
|---|---|
| Monthly and annual statements | CSV of the recorded or selected view |
| Printable financial statement | HTML for printing or saving as PDF |
| Monthly scenario comparison | CSV of every view, A to E |
| Source comparisons | CSV of differences between providers |
| Local revenue evidence index | The statement with its source references |
| Private personal contribution report | Your stake by epoch, wallet records and the reductions they cause |

Each statement export names a local input receipt, saved under its SHA-256 digest in the workspace. It lists the inputs behind the figures, including the saved Phase bond evidence and your choices about found bonds, so a changed choice gives a new receipt.

The evidence index and the contribution report name your vote account, wallets and sources. Treat them as private. CSV cells that start with `=`, `+`, `-` or `@` and are not numbers are prefixed so spreadsheets do not run them as formulas.

## The local server

- The dashboard listens on `127.0.0.1` only, port 8765 by default (`--port` to change). Other computers cannot reach it.
- Each start creates a new random password and writes it to `dashboard-access.txt` in the dashboard home. Sign in as `ledger` with that password. The file is deleted when the dashboard stops.
- `--no-login` turns the password off. Use it only on a computer no one else uses.
- Requests must name `127.0.0.1` or `localhost` with the right port, and a form must come from the same page. Every form carries a token.
- Pages are never cached. Scripts run only if their hash is pinned in the page's security policy, which is computed when the server starts. Pages also work without scripts.
- The server writes no request log. A small problem log in the home records unexpected errors and slow pages, with addresses, paths, numbers and quoted values removed.

## Credentials

The two required keys, `SVT_API_KEY` and `BIRDEYE_API_KEY`, are read from the environment or from a `.env` file in the project folder. An environment variable wins. See [Data sources](DATA_SOURCES.md#keys).

- A key is sent only to its own service, in a request header, never in an address.
- Requests that carry a key do not follow redirects or use proxy settings, so the key cannot be passed on.
- A response that contains the key is thrown away.
- The key is never written to the workspace, a retrieval record, an export or the problem log.

Keep `.env` out of backups you share. Git ignores it.

## Read-only chain access

- The app only reads from the Solana RPC: rewards, blocks, block times, transactions, signatures, stake accounts and epoch information.
- It never signs a transaction and never asks for a private key or seed phrase.
- Each request carries only what that lookup needs: your vote account, one wallet address, an epoch or a position. Wallets are looked up one at a time, and the link between wallets and you stays on this computer.
- Ownership of a wallet is your declaration. The chain shows who signed, not who owns.
- **Check validator** in setup sends the vote account you typed to the public Solana RPC, before you confirm it. Nothing is saved and no icon is downloaded at that point.
- Wallets you enter in setup while a fetch runs wait in the validator's own folder on this computer, and are registered when the fetch ends.
- The validator's icon is downloaded from the site its on-chain info names. That site sees your IP address and which icon you asked for. The dashboard then serves the saved copy itself, so pages never load images from elsewhere.

## The privacy check

Before you stage anything for Git, run:

```sh
python3 -B scripts/check_privacy.py
```

It checks that private paths such as `.env`, wallet files, receipts, databases and reports are ignored by Git. It then scans every file Git can see, and every staged file, for key assignments, authorization headers, private keys, tokens and seed phrases. It names a file to review without printing what it found.

To run the check on every commit, turn on the project's hook once per clone:

```sh
git config --local core.hooksPath hooks
```

The check catches common mistakes only. Review screenshots, sample data and free text yourself before sharing them. Use synthetic data or unrelated public validators when you report a problem or contribute.
