# Stake and matching

Many operators delegate their own SOL to their validator. That stake earns the validator commission, and it can attract more stake: a pool may add matching stake for validators whose operators direct stake to it, and the Solana Foundation Delegation Program (SFDP) matches outside stake. This page explains how Validator Ledger estimates what the validator would have earned without your stake and the matching it brought.

Everything here is an estimate. Recorded results never change; the estimate is shown beside them or, when you choose, in their place.

## Terms

| Term | Meaning |
|---|---|
| Direct stake | SOL you delegated or directed to your validator, through a pool or a native stake account |
| Pool matching | Extra stake a pool gave your validator because of your direct stake |
| SFDP matching | Foundation stake that matches outside stake on your validator |
| Active stake | Stake that actually earned rewards in an epoch, after warm-up |
| Target | Stake a pool or the Foundation planned to give; it can take epochs to become active |

## Your wallets

Register each wallet on **Your stake → Wallets** with a label, how you know it is yours, and the dates you owned it. The end date is exclusive. Ownership is your declaration; the app does not prove it.

For each epoch a wallet is either:

- **owned for the whole epoch**, and counted;
- **owned for part of the epoch, or with unknown dates**, which leaves that provider's coverage incomplete; or
- **outside your ownership dates**, and ignored.

## Supported stake

The app understands five kinds of stake: native stake accounts and four directed-stake pools (The Vault, SolBlaze, JPool and Definity). For each wallet, provider and epoch it tracks five amounts: exposure, direct active stake, the pool's whole stake on your validator, the matching target, and active matching. Native stake has no pool matching.

You can enter a dated record for any wallet, provider and epoch on **Your stake → By epoch**. A record says whether the amount is a historical record, a manual estimate, confirmed absent, missing, failed to load or not supported, and lists the stake accounts or positions behind it. One position can belong to only one wallet and provider, so nothing is counted twice. A saved record always wins over an automatic estimate.

### The Vault

The Vault publishes each epoch's directed stake targets, so the app can work from history:

- **Your share of direct stake** is your wallets' directed weight ÷ all directed weight, applied to the pool's active direct stake.
- **Active direct stake** comes from your manual input or from the Vault target estimate: total directed weight × the smaller of the pool's active stake and its total target, ÷ the total target. You can turn the estimate on for one epoch or month (Reports & evidence, historical review) or for the whole period (**Your stake → Summary**). It assumes the recorded targets had time to activate.
- **Matching.** The Vault awards extra stake to its top 100 directed-stake validators. The app re-ranks the epoch without your directed stake. If your validator would lose the award, that award is the **matching target that depends on you**. Active matching needs a manual input or the period estimate, which scales the target the same way as direct stake and caps it at the pool's remaining active stake.
- **Epochs 1001 to 1051.** The published flags do not reproduce who received the award in these epochs. With gap estimates on, the app carries the rank and matching forward from the nearest epochs on both sides when they agree and cover the same wallets.

A manual amount that exceeds the pool's active stake on your validator is refused, and an estimate that would exceed it is left open.

### SolBlaze, JPool and Definity

These pools publish only current wallet values and validator-wide totals, so a past epoch needs a saved record or the gap estimates below.

### Estimate historical stake gaps

This option is on **Your stake → Summary → Providers and matching**. It is off by default. When it is on:

- **Tagged deposits.** For SolBlaze and Definity, the app finds your tagged pool deposits in your wallet history. It follows the token balance and counts the lowest balance held across the whole epoch. Where a dated SOL-per-token rate exists it values the tokens at that rate; otherwise it uses the SOL you deposited.
- **Kamino collateral.** bSOL held as collateral in an included Kamino position counts towards SolBlaze, up to your wallet's current SolBlaze target.
- **Pool cap.** A deposit estimate is used only when the pool's stake on your validator is known for that epoch, and is capped at it.
- **Confirmed zero.** A wallet with no current SolBlaze target or JPool direction, and no direction event in fully checked history, counts as zero. A fully checked Definity wallet counts as zero before its first tagged deposit.
- **Native.** Stake accounts you control as staking authority today count from the epoch after activation through the deactivation epoch, at today's amount. Earlier epochs therefore include later rewards, and accounts closed earlier are not seen.
- **Single gaps.** One missing epoch can reuse the previous epoch's pool total or your stake when the next epoch also has it and the same wallets are covered.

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

## Results without your stake

Each epoch, the app adds up the active stake to remove and divides it by the validator's active stake. It takes that share off:

- inflation commission;
- MEV commission;
- block rewards, after any shared rewards.

Each reduction is rounded to the nearest lamport. The remainder is split into UTC months and valued at the same prices as the recorded results. Vote cost compensation, network costs, your invoices and operator time do not change. See [Accounting methodology](ACCOUNTING_METHODOLOGY.md).

**Overview and Monthly ledger.** Tick **Show Overview and Monthly ledger results without my stake and matching** on **Your stake → Scenarios**. This view always removes direct stake, pool matching and SFDP matching for all five providers.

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
- **Capital analysis** is optional. It shows validator results in SOL, converting costs and operator time at the month-end SOL/USD price, and adds your allocated Kamino result once. A "without capital" comparison removes your stake's estimated earnings and adds back any costs you record as ones that would stop.

## Limits

- Ownership is declared by you. The chain shows who signed, not who owns.
- Current snapshots from pools describe the day they were fetched, not the past.
- Activation timing is modelled. Targets can take several epochs to become active, and a change within an epoch is not seen.
- Validator-wide pool figures cannot show which wallet attracted the stake.
- The Foundation does not publish per-validator matching or residual amounts, so SFDP figures are always modelled.
- The share is applied evenly across the epoch's rewards. Commission changes or uneven block production within an epoch are not modelled.
