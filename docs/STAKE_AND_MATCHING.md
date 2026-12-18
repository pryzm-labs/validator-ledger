# Stake and matching

Many operators delegate their own SOL to their validator. That stake earns the validator commission, and it can attract more stake: a pool may add matching stake for validators whose operators direct stake to it, and the Solana Foundation Delegation Program (SFDP) and Marinade both match outside stake. This page explains how Validator Ledger estimates what the validator would have earned without your stake and the matching it brought.

Everything here is an estimate. Recorded results never change; the estimate is shown beside them or, when you choose, in their place.

## Terms

| Term | Meaning |
|---|---|
| Direct stake | SOL you delegated or directed to your validator, through a pool or a native stake account |
| Pool matching | Extra stake a pool gave your validator because of your direct stake |
| SFDP matching | Foundation stake that matches outside stake on your validator |
| Marinade matching | Marinade stake that matches outside stake on your validator |
| Marinade bond | SOL you lock with Marinade as a bond, staked to your validator |
| Liquid staking token (LST) | A token for your share of a stake pool; a single-validator pool stakes only with your validator |
| Active stake | Stake that actually earned rewards in an epoch, after warm-up |
| Target | Stake a pool or the Foundation planned to give; it can take epochs to become active |

## Your wallets

Register each wallet on **Your stake → Wallets** with a label, how you know it is yours, and the dates you owned it. The end date is exclusive. Ownership is your declaration; the app does not prove it.

For each epoch a wallet is either:

- **owned for the whole epoch**, and counted;
- **owned for part of the epoch, or with unknown dates**, which leaves that provider's coverage incomplete; or
- **outside your ownership dates**, and ignored.

## Supported stake

The app understands seven kinds of stake: native stake accounts, four directed-stake pools (The Vault, SolBlaze, JPool and Definity), your Marinade bond, and single-validator liquid staking tokens (Validator LST). For each wallet, provider and epoch it tracks five amounts: exposure, direct active stake, the pool's whole stake on your validator, the matching target, and active matching. Native stake, the Marinade bond and Validator LST have no pool matching.

You can enter a dated record for any wallet, provider and epoch on **Your stake → By epoch**. A record says whether the amount is a historical record, a manual estimate, confirmed absent, missing, failed to load or not supported, and lists the stake accounts or positions behind it. One position can belong to only one wallet and provider, so nothing is counted twice. A saved record always wins over an automatic estimate. A Marinade bond record belongs to the validator, so choose **This validator (Marinade bond only)** as its wallet.

### The Vault

The Vault publishes each epoch's directed stake targets, so the app can work from history:

- **Your share of direct stake** is your wallets' directed weight ÷ all directed weight, applied to the pool's active direct stake.
- **Active direct stake** comes from your manual input or from the Vault target estimate: total directed weight × the smaller of the pool's active stake and its total target, ÷ the total target. You can turn the estimate on for one epoch or month (Reports & evidence, historical review) or for the whole period (**Your stake → Summary**, shown when Vault is a selected provider or the estimate is already on). It assumes the recorded targets had time to activate.
- **Matching.** The Vault awards extra stake to its top 100 directed-stake validators. The app re-ranks the epoch without your directed stake. If your validator would lose the award, that award is the **matching target that depends on you**. Active matching needs a manual input or the period estimate, which scales the target the same way as direct stake and caps it at the pool's remaining active stake.
- **Epochs 1001 to 1051.** The published flags do not reproduce who received the award in these epochs. With gap estimates on, the app carries the rank and matching forward from the nearest epochs on both sides when they agree and cover the same wallets.

A manual amount that exceeds the pool's active stake on your validator is refused, and an estimate that would exceed it is left open.

### SolBlaze, JPool and Definity

These pools publish only current wallet values and validator-wide totals, so a past epoch needs a saved record or the gap estimates below.

### Marinade bond

A Marinade bond is SOL you lock with Marinade as a guarantee. It is staked to your validator, so it is your stake, but its stake accounts belong to Marinade's bond program rather than your wallet. The app never counts them as native stake.

- **Source.** Marinade publishes the results of its stake auction for every epoch, and each result lists your validator's bond. Each epoch uses the last auction run for that epoch. The amount is shown as a historical record with the source "Marinade auction results".
- **Owner.** The bond belongs to the validator, not a wallet. It needs no registered wallet, and it counts as yours for the whole period.
- **Not checked.** Until a fetch has read Marinade's list of auctions, the bond is **Not checked**. It counts as zero, the month is not marked partial, **By epoch** shows it as not counted and not checked, with no amount, and a note says "Marinade bond not checked yet: fetch historical data to check it." A fetch that can't reach the list, or finds no auctions in it, leaves the bond not checked and names the missing epochs in its message.
- **After the list has been read.** A saved auction that doesn't list your validator, or lists no bond, means no bond in that epoch. An epoch with no published auction is missing history, and an auction that couldn't be read is a failed fetch. Either one leaves the bond unknown and the month partial. If every saved auction in the period shows no bond, epochs without an auction count as no bond too, so an operator without a bond never gets partial months.
- **Switches and records.** The bond is direct stake: it drops out when direct stake is not selected. A saved record on **By epoch** wins over Marinade's figure.

### Phase bond

A Phase bond's SOL is staked through jphaseLST with another validator. It is not stake on your validator, and it is not removed in the results without your stake. It is handled as a refundable deposit in your costs. See [Accounting methodology](ACCOUNTING_METHODOLOGY.md#refundable-deposits).

### Validator LST

A validator LST is the token of a stake pool that stakes only with your validator. Tokens in your registered wallets count as your stake.

**Adding a pool.** On **Your stake → Wallets → Liquid staking tokens**, pick a pool listed for your validator or paste a pool address. The list comes from the public Sanctum LST list and appears after the first fetch. The app reads the pool on chain, which can take up to half a minute, and accepts it only if the pool stakes with this validator alone. A pool that stakes with several validators is refused: it stakes on merit, not because of you, and bSOL, JSOL and vSOL are already covered by SolBlaze, JPool and The Vault. **Remove** takes a pool off the list and keeps its saved evidence.

**Each epoch, for each registered wallet:**

1. **Tokens held.** The lowest balance across the epoch in the wallet's token account for the pool's token, traced from its transaction history. Ownership dates apply as for the other providers. If a transaction can't be read, the balance from it to the next readable transaction is unknown, so those epochs are left open.
2. **SOL per token.** Today's exact rate comes from the pool account. Past exact rates come from withdrawals of SOL from the pool. Between two such points the rate is interpolated by epoch; before the oldest point or after the newest, the nearest point's rate is used. **By epoch** says which: exact, interpolated, or extended from the nearest point.
3. **Your stake** is tokens × rate, rounded to the lamport and capped at the pool's stake on your validator in that epoch.

**The pool's stake on your validator** comes from the reward balance of the pool's stake account for your validator, every epoch. An epoch before that account was activated counts as zero, and so does the epoch it was activated in, because stake is still activating then and earns nothing. An epoch with no reward record after it is missing, never zero. If the pool's stake is unknown, your amount is left open.

LST amounts are estimates. They appear only when **Estimate historical stake gaps** is on; otherwise the provider is missing, as SolBlaze, JPool and Definity are without records. A saved record on **By epoch** still wins. If you have added no pool, the provider is confirmed absent and never makes a month partial. A pool that later adds validators keeps its earlier epochs; later epochs show as not supported.

### Estimate historical stake gaps

This option is on **Your stake → Summary → Providers and matching**. It is off by default. When it is on:

- **Tagged deposits.** For SolBlaze and Definity, the app finds your tagged pool deposits in your wallet history. It follows the token balance and counts the lowest balance held across the whole epoch. Where a dated SOL-per-token rate exists it values the tokens at that rate; otherwise it uses the SOL you deposited.
- **Kamino collateral.** bSOL held as collateral in an included Kamino position counts towards SolBlaze, up to your wallet's current SolBlaze target.
- **Pool cap.** A deposit estimate is used only when the pool's stake on your validator is known for that epoch, and is capped at it.
- **Confirmed zero.** A wallet with no current SolBlaze target or JPool direction, and no direction event in fully checked history, counts as zero. A fully checked Definity wallet counts as zero before its first tagged deposit.
- **Native.** Stake accounts you control as staking authority today count from the epoch after activation through the deactivation epoch, at today's amount. Earlier epochs therefore include later rewards, and accounts closed earlier are not seen.
- **Single gaps.** One missing epoch can reuse the previous epoch's pool total or your stake when the next epoch also has it and the same wallets are covered.

- **Validator LST.** Your liquid staking tokens are valued as described under [Validator LST](#validator-lst).
- **Marinade matching.** The estimate described under [Marinade matching](#marinade-matching) is used.

Each estimate is labelled where it is used. Deposits made before the checked history are not seen.

## SFDP matching

The Foundation matches a share of eligible outside stake, up to a cap. The app uses this schedule:

| Allocation epochs | Share of eligible outside stake | Matching cap |
|---|---:|---:|
| 578–864 | 100% | 100,000 SOL |
| 865–871 | 90% | 90,000 SOL |
| 872–878 | 80% | 80,000 SOL |
| 879–885 | 70% | 70,000 SOL |
| 886–892 | 60% | 60,000 SOL |
| From 893 | 50% | 50,000 SOL |

Before epoch 578 there is no calculation.

**Targets.** The target is the smaller of the cap and eligible outside stake × the share, rounded down to the lamport. The app works it out twice: with all eligible stake, and without your direct stake and pool matching. The difference is the matching target that depends on you.

**Active matching.** Matching usually takes two to three epochs to activate. The app takes the matching target from an earlier epoch and applies its dependent fraction to the Foundation's matching stake now: the smaller of current matching and the earlier target, × dependent target ÷ earlier target, rounded to the nearest lamport. Current matching is the Foundation's stake on your validator less its residual, which is the leftover stake the Foundation shares among participants.

**Example.** 113,862.88 SOL eligible, your 50,000 SOL removed, 50% share, 50,000 SOL cap. The full target is 50,000 SOL. Without you it is 63,862.88 × 50% = 31,931.44 SOL. The dependent target is 18,068.56 SOL. If 25,000 SOL of matching is active later, the dependent active matching is 25,000 × 18,068.56 ÷ 50,000 = 9,034.28 SOL.

**Inputs.** You can enter, per epoch, the validator's eligibility, the cap type, the eligible outside stake, the Foundation's active stake and residual, and the earlier epoch to use. Each save keeps a dated revision. An ineligible epoch has a zero target. Unknown eligibility leaves it open. From epoch 1078 the cap type needs a policy reference, because the programme's terms changed then.

**Automatic estimate.** With gap estimates on, an epoch without your input uses the saved JPool breakdown: the Foundation group is Foundation stake and everything else on the validator counts as eligible outside stake. The residual is assumed to be zero, the earlier epoch is two epochs back (one near the period start), and from epoch 1078 the cap is assumed to be the matching cap plus residual. A breakdown that exceeds the validator total by more than 1 SOL or 0.01% is rejected. With no Foundation stake there is no matching.

If eligible outside stake and Foundation stake together exceed the validator total, both are left open.

Your Marinade bond and LST stake count as removed stake in the SFDP calculation, like native and pool stake. Removed Marinade matching does not: see [Marinade matching](#marinade-matching).

## Marinade matching

Marinade gives some validators extra stake in proportion to the stake they get from outside. Stake you route through pools and LSTs counts as outside stake, so it raises this matching, and so does the SFDP matching it attracts. The app estimates the Marinade matching that depends on you.

Turn it on with **Marinade matching** on **Your stake → Summary → Providers and matching**, next to SFDP. The card **Your Marinade matching** then shows on Summary and By epoch.

**Inputs.** All come from Marinade's auction results for the epoch: the validator's total active stake (T), its self-stake (S), its Foundation stake (F), Marinade's total stake in the auction (TVL), the matching cap Marinade published for the validator, and the stake Marinade allocated (A). The rule's settings come from the same auction. Today they are 10% of outside stake, 30% of Foundation stake, at most 0.4% of TVL, and nothing below 1,000 SOL.

**Your stake in the calculation.**

- **R**, your stake Marinade counts as outside stake: the selected direct stake and pool matching of every selected provider except native stake and the Marinade bond, plus part of your native stake. Marinade counts your bond and some of your stake accounts as your self-stake. Your native stake counts only where Marinade does not already treat it as your self-stake: the part above Marinade's self-stake for the validator less its bond, in the same auction. If the auction doesn't list your validator, all of it counts. An unknown amount is left out, so the figure is a minimum.
- **D**, the Foundation stake you caused: the SFDP matching that depends on you in the epoch, counted only when SFDP matching is selected. An unknown amount counts as zero, which also gives a minimum.

**Steps.**

1. **Cap with you** = the smaller of 10% × (T − S − F) + 30% × F and 0.4% × TVL, and zero below 1,000 SOL. The app compares it with the cap Marinade published and notes a difference of more than 1 SOL. The rule's figure is used, so a published cap that differs from the rule never counts as matching that depends on you.
2. **Cap without you** = the smaller of 10% × (T − S − F − R) + 30% × (F − D) and 0.4% × TVL. A bracket below zero counts as zero, and a cap below 1,000 SOL is zero.
3. **Matching that depends on you** = the smaller of the allocation from the previous epoch's auction and Marinade's active stake on your validator now, × (cap with you − cap without you) ÷ cap with you, rounded to the nearest lamport.

**Example.** T = 120,000 SOL, S = 5,000 SOL, F = 5,000 SOL, a TVL large enough not to limit the cap, R = 30,000 SOL and D = 2,000 SOL. Cap with you: 10% × 110,000 + 30% × 5,000 = 12,500 SOL. Without you: 10% × 80,000 + 30% × 3,000 = 8,900 SOL. If 10,000 SOL was allocated in the previous auction and 8,000 SOL is active now, the matching that depends on you is 8,000 × 3,600 ÷ 12,500 = 2,304 SOL.

**Rules.**

- **Timing.** Matching activates over an epoch boundary, so the allocation from epoch N − 1's auction is compared with Marinade's active stake in epoch N.
- **Period.** Marinade allocated matching from auction 817. Earlier epochs have none.
- **Zero.** The figure is zero when nothing of yours is removed, when the auction doesn't list your validator, when the cap with you is zero, or when Marinade allocated or activated nothing for your validator. "Nothing of yours is removed" needs every amount known: if one is unknown, the auctions decide, and a missing auction leaves the figure unknown.
- **An estimate.** Like SFDP matching, Marinade matching is always modelled and labelled **Estimated**, whether or not **Estimate historical stake gaps** is on. An epoch where Marinade matched nothing is zero.
- **Not checked.** Until a fetch has read Marinade's list of auctions, it counts as zero, and the card shows **Not checked** with the note "Marinade matching not checked yet: fetch historical data to check it." After that, a missing auction for the epoch or the one before leaves the figure unknown and the month partial.
- **No feedback into SFDP.** Removed Marinade matching does not lower the SFDP figure. That would be circular, and the effect is at most half the Marinade figure.
- **Labels.** The card labels a figure above zero as Estimated. Whenever it shows a figure, it notes that Marinade's allocation rules do not fully match its documentation. It also shows any note or issue for the epoch, such as a missing auction or a published cap that differs from the rule.

## Grey areas

Marinade also gives stake that the app does not remove, because it depends on your bid and bond rather than on stake you placed. When the auction results show it for your validator, Summary notes it with the largest amount in any one epoch:

- "Marinade auction stake you won by bidding is not removed: up to {amount} SOL in epochs {first} to {last}."
- "MNDE Enhanced Stake is not removed: up to {amount} SOL in epochs {first} to {last}."

When the stake appears in one epoch only, the note ends "in epoch {n}" instead.

## Results without your stake

Each epoch, the app adds up the active stake to remove and divides it by the validator's active stake. It takes that share off:

- inflation commission;
- MEV commission;
- block rewards, after any shared rewards.

Each reduction is rounded to the nearest lamport. The remainder is split into UTC months and valued at the same prices as the recorded results. Vote cost compensation, network costs, your invoices and operator time do not change. See [Accounting methodology](ACCOUNTING_METHODOLOGY.md).

**Overview and Monthly ledger.** Tick **Show Overview and Monthly ledger results without my stake and matching** on **Your stake → Scenarios**. This view always removes direct stake, pool matching, SFDP matching and Marinade matching for all seven providers.

- An amount that is unknown is left out, so the deduction is a minimum. The month is marked as a partial adjustment and names the missing sources.
- A month with missing coverage and no supported deduction has no adjusted figure. The recorded net stays visible in its own column.
- If no month in the period can be adjusted, the recorded results are shown with a note.

**Scenarios.** **Your stake → Scenarios** compares four views for the providers you selected:

| View | Removes |
|---|---|
| A | Nothing: the recorded results |
| B | Your direct stake |
| C | Your direct stake and the pool matching it attracts |
| D | Whole pools you name, as a separate what-if |

**Summary.** **Your stake → Summary** shows the period effect of your selected stake. The percentage appears only when every month has a full adjustment and the recorded total is above zero. Otherwise the amount is labelled a minimum, the sentence says in how many months it is complete, and it names any month without recorded revenue.

## Kamino positions

Leveraged staking positions on Kamino are tracked on **Your stake → Kamino**, separately from validator results.

- **Discovery** finds Multiply positions for your registered wallets. **Include & load history** includes a position at a 100% share for the dates you owned the wallet. Advanced settings can limit the share by date or add a position that was not found.
- **Monthly profit and loss** is the change in Kamino's cumulative figure between UTC month ends. Each boundary uses the last observation within one day before it. A transaction exactly at midnight belongs to the new month. A missing mark leaves the month open; you can enter a supported amount for the interval instead.
- **Pricing.** Kamino values staking tokens at market price or at their staking rate. Your choice applies to every position.
- **Capital analysis** is optional. It shows validator results in SOL, converting costs and operator time at the month-end SOL/USD price, and adds your allocated Kamino result once. A deposit taken from a confirmed Phase bond counts the bond's own SOL instead, so a bond refunded at another price costs only its fees; a deposit you type converts at the month-end price like other costs. A "without capital" comparison removes your stake's estimated earnings and adds back any costs you record as ones that would stop.

## Limits

- Ownership is declared by you. The chain shows who signed, not who owns.
- Current snapshots from pools describe the day they were fetched, not the past.
- Activation timing is modelled. Targets can take several epochs to become active, and a change within an epoch is not seen.
- Validator-wide pool figures cannot show which wallet attracted the stake.
- The Foundation does not publish per-validator matching or residual amounts, so SFDP figures are always modelled.
- The share is applied evenly across the epoch's rewards. Commission changes or uneven block production within an epoch are not modelled.
- LST amounts are modelled. The rate between readable points is interpolated, and tokens outside your wallets' own token accounts, for example in lending or other DeFi, are not seen.
- A pool's stake moving within an epoch, and stake the pool is still moving (transient stake), are not seen. The pool's stake on your validator is a minimum, so the cap on your LST stake can be slightly low.
- Only single-validator LSTs are supported. Your stake in pools that stake with several validators is not removed, unless the pool is one of the four directed-stake pools above.
- The bond figure is Marinade's published one.
- Marinade matching is modelled from Marinade's results. Its allocation rules do not fully match its documentation.
- Your native stake counts in Marinade matching only where Marinade does not already treat it as your self-stake. Marinade doesn't say which stake accounts it counts, so the app assumes your native stake fills its self-stake first. If Marinade's self-stake includes stake that isn't in your native stake, your share of Marinade matching can be higher than shown, so treat it as a minimum.
- Foundation matching that the removed Marinade matching would have attracted is not removed.
