# Accounting methodology

This page explains how Validator Ledger turns epoch records into monthly and yearly results. Every figure is an estimate built from the sources in [Data sources](DATA_SOURCES.md). The dashboard says where an estimate comes from and leaves an amount blank when it is missing.

## Basic rules

- **Earned basis.** Income and network costs belong to the epoch in which they were earned, not the day they reached a wallet.
- **Whole lamports.** SOL amounts are counted in lamports (1 SOL = 1,000,000,000 lamports) and never as floating-point numbers. USD amounts use exact decimal arithmetic.
- **Missing is not zero.** A stream that no source reports stays blank. A month whose costs or prices are incomplete shows the known part and lists what is missing.
- **Recorded figures stay apart from estimates.** Recorded revenue, your cost inputs, imputed operator time and stake scenarios are separate columns. Nothing is netted away silently.

## Revenue per epoch

Each epoch has up to eight streams.

| Stream | What it is | Direction |
|---|---|---|
| Inflation commission | Your commission on staking rewards | Income |
| MEV commission | Your commission on Jito tips | Income |
| Block rewards | Fees from blocks you produced, after the burn, including priority fees | Income |
| Vote cost compensation | Vote-cost support paid to programme participants | Income |
| Shared rewards | Rewards the provider reports as passed on to others | Deducted from income |
| Vote fees | Fees for vote transactions | Network cost |
| Admission ticket | The per-epoch validator admission charge | Network cost |
| Claim fees | Transaction fees for claiming MEV commission, when traced | Network cost |

**Gross revenue** is income less shared rewards. **Network costs** are the three cost streams. **Net protocol revenue** is gross revenue less network costs.

### Which source wins

For each stream the app lists every observation it has, then picks one in this order:

1. **Verified on-chain records.** When you verify an epoch's commissions (Reports & evidence, historical review), the app reads the finalized reward and the Jito claim directly from the chain. A verified amount always wins.
2. **The main epoch history.** Integer lamport amounts from the validator analytics service.
3. **A second provider.** The matching field from a second rewards provider, used when the first has nothing.

The other observations are kept as comparisons, never added. If a later fetch covers the same epoch, the newer capture replaces the older one, and the older one is listed as a revision.

### Comparisons between sources

Where two sources report the same stream for the same epochs, the app shows the difference in SOL, as a percentage of the comparison, of gross and of net, and in USD. A difference is flagged for review when it is above **5%** or above **USD 250**. You can change both thresholds in Reports & evidence. Two sources agreeing does not prove an amount, because they may share upstream data.

### Rewards paid to another account

If a verified commission was paid to an account that is neither the vote account nor the validator identity, the amount is withheld, because it may not be yours. MEV commission is counted again once you declare that account as your reward recipient for the whole epoch, and it is labelled as conditional. Inflation commission paid to another account stays withheld.

## Vote fees and the admission ticket

- Vote fees are treated as an operator cost unless you record who paid them.
- The admission ticket started at epoch 1064. Epochs up to 1064 have no ticket. From epoch 1065 on, the ticket debited in one epoch is charged to the **next** epoch, the one it pays for. That is why a fetch also reads the epoch before the period starts.
- For each epoch you can record that a third party paid a charge (it then counts as zero) or that the payer is unknown (the charge is left out and the month notes the gap).
- One provider reports vote fees and the ticket as a single figure after epoch 1064. That combined figure is shown for reference and kept out of the totals.
- Claim fees are counted only when the claim transaction is traced and the vote account or validator identity paid it, or you declared the paying account as yours. They are kept on the day they happened.

## From epochs to UTC months

An epoch lasts about two days and often crosses a month boundary. The app uses each epoch's start time and the next epoch's start time, then splits every stream by elapsed time.

- The split is done in whole lamports. Leftover lamports go to the parts with the largest remainders, and a tie goes to the earlier part. A negative amount is split the same way and keeps its sign.
- A month is complete only when its epochs cover every moment of it. An epoch without both boundary times is listed as unallocated and contributes nothing.
- Years are the sum of their months. A year is complete only with twelve complete months.

## Prices and valuation

USD values use hourly SOL/USD prices.

- Each slice of an epoch is valued at the hourly prices it overlaps, weighted by the seconds in each hour.
- An hourly price is used when a trade happened in the last six hours. An older price is marked **stale**, and a price with no known trade is marked **unknown**. Neither is used.
- If any hour in a slice has no usable price, the full USD figure for that month is left blank. The priced part is still shown separately as a known subtotal.
- Claim fees are valued at the hour they were paid.
- Prices come from Birdeye, so the Birdeye key is required. See [Data sources](DATA_SOURCES.md#market-prices).

The month-end price for each asset is a single lookup at the last second of the month, or the hourly close when that lookup is missing.

## Monthly costs

You enter costs in USD on the Monthly ledger:

| Input | Notes |
|---|---|
| Mainnet infrastructure | |
| Testnet infrastructure | |
| Management fee | An actual invoice, or a fallback percentage of gross revenue |
| RPC and software | |
| Other operating expenses | |
| Refundable deposits | Money put up that comes back later, such as a Phase bond. See [Refundable deposits](#refundable-deposits) |

A blank cost is unknown. Enter `0` when there was none. A month with any unknown cost has no operating result, though the known subtotal is still shown.

**Non-USD invoices.** You can enter an invoice in EUR, GBP, CHF, CAD, AUD or JPY with its date and a USD rate. The app rounds the USD total to the cent and keeps a receipt of the conversion with the month.

### The fallback management fee

When there is no invoice, you can enter the fee as a percentage of **gross revenue in USD**. It needs a complete, non-negative gross value for the month; otherwise the fee stays unknown. An actual invoice always wins, even an invoice of `0`. The percentage is always charged on recorded gross revenue, including in the results without your stake, so the fee does not change between views.

### Refundable deposits

Refundable deposits (USD) is a monthly cost with its own rules.

- Enter a positive figure for money put up and a negative one, with a minus sign, for money returned.
- A blank means none. It never makes a month's costs unknown, unlike the other costs.
- It is never a recurring value. It belongs to the month you enter it in.
- A month's own entry, including `0`, replaces a Phase bond's figure for that month.
- It counts in Expenses, Operating PnL and PnL after operator time in every view.
- It is not counted in the break-even figures, or in the invoice total the Capital page uses. The Capital page's SOL results count a Phase bond's own SOL in its months, not its USD figure converted at the month's price.
- The expense breakdown shows a Refundable deposits column only when a month has one, and the monthly and annual downloads and the printable statement's operating inputs include it.

**Phase bonds.** Each fetch looks for Phase Delegation bonds registered to any identity your validator used in the period. A found bond appears as a notice above the Months table on the Monthly ledger, and in **Needs attention** on the Overview, asking "Count it as a refundable deposit?". It counts only once you choose "It's mine", or when its funding wallet is registered on **Your stake → Wallets** with ownership dates that cover every posting, in every round. Every found bond is listed under **Phase bonds**, folded below the results, where its choice can be changed. An unconfirmed bond changes no result; its months carry the note "Phase bond found, not confirmed", except a month with its own Refundable deposits entry, which the bond can't change.

Everything about Phase bonds sits in one area above the Months table. Its folded **Phase bonds** list shows each found bond's wallet, posting date, amount and status: "Counted", "Not counted", or "Counted: wallet registered as yours". Each bond has a button for the opposite choice, so a choice can be changed later, and a bond counted from a registered wallet can be marked "Not mine". The area also says "Phase bond not checked." when the last check failed, even before any bond was saved, and names a saved bond file that can't be read.

The amount of a posting or refund is the funding wallet's whole SOL change in that transaction, network fee included, plus the jphaseLST it paid in or got back, valued at the pool's SOL per token for that epoch. The list shows a bond paid in jphaseLST as "paid as … jphaseLST". A transaction in which the bond program lowers the wallet's SOL or jphaseLST is a posting, and one that raises either is a refund.

A bond can be dissolved and posted again at the same address, so its transactions are counted in rounds: a posting opens a round and a refund closes it. The list and the notice show the latest round's posting. A posting is valued at the SOL/USD hourly close for its hour. A refund is valued at its round's posting price up to the amount posted, and any excess at the price for the refund's hour. Whatever a round didn't get back stays spent when the next round starts. If a price is missing, that month's deposit, and so its operating result, is unknown and the missing price is named.

Limits:

- A bond that was dissolved and closed before the app first saw it can't be found, because the chain lists only open bonds. Enter it by hand in that month's Refundable deposits.
- A refund paid to a wallet other than the one that posted the bond isn't counted automatically, and the bond still counts as held. The Phase bonds area says so, the refund's month carries the note "Refund paid to another wallet, not counted", and you can enter it by hand.
- The rule for spotting such a refund comes from how the program is designed, not from a large sample of real refunds.
- A transaction that lowers the funding wallet's SOL by more than its fee while a round is still open, or without the bond program, is not recognised. It is never counted as a second posting. For a confirmed bond it leaves its month unknown, with the note "Phase bond transaction not recognised"; enter that month by hand if you know the figure.
- A jphaseLST amount whose epoch has no known pool rate nearby uses the nearest known rate, which can differ from the real one by the pool's staking yield since then.
- These rules were checked in December 2026 against every public bond on the chain: 151 bonds with 159 postings, 34 refunds and 35 unbond requests. Each read as a posting, a refund or nothing, and none was left unrecognised.
- A refund not yet read, or a transaction that can't be read after three tries, leaves its month unknown, not zero.

### Recurring values

You can save one set of recurring values: the four infrastructure costs, a management fee (a fixed amount or a percentage, not both) and the operator time block. A month without its own entry uses them. A month's own entry, including `0`, always wins.

| Input | A month uses |
|---|---|
| Infrastructure, RPC and software, other | Its own entry, then the recurring value, otherwise unknown |
| Management fee | Its own invoice, then its own percentage, then the recurring amount, then the recurring percentage |
| Operator time | Its own time block, or the whole recurring block; the two are never mixed |

Recurring values are not copied into months, so changing one changes every month that relies on it, including earlier months. Months that used them are labelled.

## Operating PnL and PnL after operator time

| Result | Calculation |
|---|---|
| Operating PnL (operating surplus) | Net protocol revenue in USD less all monthly costs, including refundable deposits |
| PnL after operator time (economic profit) | Operating PnL less the imputed value of your time |

Imputed time is not a payment. It shows what the work would have cost at a market rate.

### Valuing operator time

You enter recurring hours per working week or per month, plus any one-off hours. Project hours count only once you classify them; validator project hours need the share that belongs to this validator. Weekly hours become monthly hours as hours × working weeks ÷ 12.

| Pay basis | Hourly rate |
|---|---|
| Benchmark salaries | USD 100,000, 150,000 (default) or 200,000 a year ÷ annual paid hours |
| Your own annual salary | Salary ÷ annual paid hours |
| Hourly rate | As entered |
| Contractor day rate | Day rate ÷ hours per day (default 8) |

Annual paid hours default to 40 hours × 52 weeks = 2,080. The app multiplies by the salary before dividing, so the rate is not rounded early. It also shows break-even hours and a break-even salary for months whose operating result is zero or more, and a table of all three benchmarks.

### Worked example

Recurring values: Mainnet 1,000, Testnet 200, RPC and software 0, Other 50, management 20% of gross, and 10 hours a week at USD 150,000 a year. Time is 10 × 52 ÷ 12 × 150,000 ÷ 2,080 = USD 3,125.00 a month.

| Month | Own entries | Gross | Net | Costs | Operating PnL | Time | After time |
|---|---|---:|---:|---:|---:|---:|---:|
| A | none | 10,000 | 9,000 | 3,250 | 5,750 | 3,125 | 2,625 |
| B | invoice 1,500, Mainnet 1,200 | 8,000 | 7,200 | 2,950 | 4,250 | 3,125 | 1,125 |
| C | Testnet 0, 60 hours at USD 50 | 12,000 | 10,800 | 3,450 | 7,350 | 3,000 | 4,350 |

## Results without your stake

The Overview and Monthly ledger can show results without your own stake and the matching it attracts. The app removes your share of inflation commission, MEV commission and block rewards in each epoch, then values the remainder with the same prices. Costs, compensation, invoices and operator time stay the same. [Stake and matching](STAKE_AND_MATCHING.md) explains how your share is estimated.

## Labels and gaps

Each month is marked **Estimate**, or **Conditional estimate** when it has gaps or warnings. Typical warnings are:

- a provider difference above the review threshold;
- reward sharing that no source reports;
- a charge whose payer is unknown;
- possible token incentives that need their own evidence (shown from epoch 990);
- a provider difference larger than the PnL after operator time, which could change its sign.

The basis and limits of the period are listed under Reports & evidence → Reporting basis and limitations.
