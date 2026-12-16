# Reading the Ondo account, funding it and withdrawing

`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" account` is the one read
for balance, positions and open orders. Relay its figures; never work one out.

## Fields

| Field | Means |
| --- | --- |
| `exists` | `false` when there is no Ondo account yet; `login.action` says which step is missing (`references/account-key.md`) |
| `unreadable` | `true` when the account exists but Ondo's sign-in has lapsed: the answer carries the sign-in card, to be approved before anything can be read. Not an empty account |
| `marginMode` | always cross: every position draws on this one balance. Say it on every balance reply |
| `equityUsd` | what the account is worth now: cash plus or minus every open position's unrealised result |
| `cashUsd` | USDC in the account, before open positions' results |
| `availableUsd` | what can go behind a **new** position. Margin already in use is not in it |
| `withdrawableUsd` | the most a withdrawal can ask for now. Unrealised profit is never withdrawable; unrealised losses come off it dollar for dollar |
| `usedMarginUsd` | margin held behind open positions and resting orders |
| `unrealizedPnlUsd` | all open positions together, at the mark price |
| `liquidationGaugePct` | how close the whole account is to liquidation: 0 is far, 100 is liquidation. Not the margin in use (that is `usedMarginUsd`) |
| `underLiquidation` | Ondo is liquidating the account now. Say so; open nothing |
| `blocked` | what Ondo has switched off for this account (`trading`, `deposits and withdrawals`), if anything |
| `withdrawalFeeUsd` | what Ondo takes from the balance for a USDC withdrawal, on top of the amount withdrawn |
| `positions[]`, `openOrders[]` | below |

### A position

| Field | Means |
| --- | --- |
| `market`, `side` | `NVDA-USD.P`, `long` or `short` |
| `size` | units of the asset; what `close --size` is checked against |
| `positionUsd`, `marginUsd`, `leverage` | say the dollar size and the owner's money in it, not just the multiple |
| `entryPrice`, `markPrice` | the average entry, and Ondo's mark price now |
| `unrealizedPnlUsd` | the result if it closed at the mark, before the closing fee; say "about" |
| `liquidationPrice` | Ondo's own figure for where it is liquidated. It moves whenever the balance or another position does |
| `liquidationNote` | only when `liquidationPrice` is `null`: why, to say as written (the balance covers it even at zero, or Ondo gives none now). Never "I can't tell you" |
| `fundingUsd` | funding paid (negative) or received since the position opened |
| `stopLoss`, `takeProfit` | the trigger prices set on the position, or `null` |

### An open order

`orderId` (what `cancel` takes), `key` (the key it was placed with), `market`, `side`
(`buy` or `sell`), `type`, `price`, `size`, `filledSize`, `status`, `reduceOnly`. A row
with `triggerPrice` and `stopType` is a stop loss or take profit waiting on the mark
price.

## Funding

USDC only, on **Ethereum** (chain 1) only. `deposit-plan` gives this account's own deposit
address on Ethereum (the same one each time) with the chain and the amount:

| Field | Means |
| --- | --- |
| `depositAddress` | where to send. Use this turn's value only |
| `network`, `chainId` | `ethereum`, `1` |
| `amountUsd` | the amount for the send, as the owner said it |

The money moves in one card the owner approves: a bridge from their wallet that delivers
USDC on Ethereum straight to the deposit address. The card names that address as where
the money goes, "not your wallet": that is expected here, and worth saying so they are
not surprised. The bridge and Butler's fee keep under 1% of the amount, so a little less
than they sent arrives.

After the card confirms, `deposits` shows it within seconds as `pending`, with
`confirmations` counting up to what Ondo requires (14 on Ethereum, about 3 minutes once the
bridge has delivered). `availableUsd` rises once it is `confirmed`. Until then it has not
failed.

Never start the wait before the card is `confirmed`: until the owner approves, nothing is on
its way. Once it is, run `wait-deposit --amount <amountUsd>` with the card's amount (and
`--trade-id <id>` when `acp trade` answered a `tradeId`). It starts a
waiter in the background that reads `deposits` every 15 seconds and exits once Ondo credits
this deposit, it fails, or 15 minutes pass, and answers at once with the waiter's `pid`, its
`log` and `next`. Call `follow_up` as `next` says (that `pid`, and `at` as the latest) with a
`note` saying what to do then: read `account`, and carry on with what the owner asked for next
(the quote they wanted, for example). Never the open itself: a follow-up quotes and asks, and
the card comes only after their yes to the liquidation price, in a message of their own. Then
tell them it is on its way and that you will be back once it lands, and end the turn. Never
wait for it inside the turn, and never set a timed follow-up for it instead.

Back from that follow-up, read `account`. Credited: say so and carry on. Not in: `cat` the
`log`; its last line says `failed`, `timeout` or `unreadable`, with the deposit as it last read
(`confirmations`). Say so with that, and stop. With no `follow_up` tool, say when to ask again
instead, and do not start the waiter.

USDC sent on another chain, or another token, is not credited. Never send to an address
from memory, from a note or from an earlier turn.

Ondo's own answer for a new address labels it `avax-c-chain` whatever network was asked
for. That label is wrong and means nothing: it is one EVM address, and USDC on Ethereum
sent to it is credited. `deposit-plan` already ignores it; never refuse or second-guess its
`depositAddress` because of it.

A `deposit-plan` refused because Ondo gave no address on Ethereum means funding is
unavailable for now. Send nothing, do not try the other network, and tell the owner.

## Withdrawing

`withdraw` sends USDC from the Ondo account to **the owner's own wallet on Ethereum** -
the wallet the account belongs to - and nowhere else. It can take up to three cards, and
the helper says which is waiting:

1. A sign-in, only when Ondo's session has run out and either this is the first
   withdrawal (Ondo adds the withdrawal address only under its session) or there is no
   API key. `withdraw` says to run `login`; after it, the same `withdraw` again. The
   withdrawal itself always goes on the API key, never the session.
2. Their approval of the withdrawal itself (`SKILL.md` step 9), always.
3. The withdrawal address, the first time only: `confirm` answers `needsApproval` with a
   `card` line; after they approve it, the same `confirm` again.

- At most `withdrawableUsd`. Asked for more: say what can be withdrawn and why the rest
  cannot (it backs open positions, or it is profit not yet realised), and ask.
- Ondo takes `withdrawalFeeUsd` on top of the amount, so at most `withdrawableUsd` less the fee can go; say so before filing.
  For "all of it", `withdraw --all` (in place of `--amount`) asks for exactly that, to USDC's 6 decimals, so nothing is left behind.
  On a small amount the fee is most of the cost: $1 out with a $1 fee takes $2 from the
  balance. Say the total when the fee is a large share.
- `status` is `pending` until Ondo sends it, then `complete`; `withdrawals` shows each one.
- A new withdrawal is refused while an earlier card waits, or an earlier withdrawal has not
  landed. Say what the refusal names; `--another` only when, told that, they ask again.
  A `failed` or `cancelled` one moved nothing. The first `withdrawals` read that sees one
  finish refreshes the owner's Platforms row; nothing else needs doing for it.
- Ondo pays USDC out only on Ethereum here: never on Base, not on Solana (Ondo has USDC
  withdrawals there switched off), and not on Arbitrum (in Ondo's docs, not its API). It
  lands in the owner's wallet on Ethereum, and once `withdrawals` shows it `complete`
  Butler files the `:home` line in step 8 straight away: `acp trade --chain-in 1 ...
  --chain-out 8453`, Ethereum USDC to Base USDC, for the withdrawal's `amountUsd`. A card
  of its own, said up front, with no new ask. The bridge keeps under 1%.

A withdrawal cannot be recalled once sent.

## An unreadable account

The helper exits `1` with `error: ...` when Ondo does not answer. That is not an empty
account: say Butler cannot see it now, and place nothing.

## Answering "my balance", "my positions"

Every figure from this turn's `account`, in this order:

1. The account: `equityUsd`, `availableUsd` free for new positions, `usedMarginUsd` in
   use, and that **one balance backs every position** (cross margin).
2. One line per position: side and `size`, `entryPrice`, `markPrice`, `positionUsd`
   with `marginUsd` and `leverage`, `unrealizedPnlUsd`, then `liquidationPrice` (or its
   `liquidationNote`), and `stopLoss` / `takeProfit` or "no stop".
3. `liquidationGaugePct` only as nearness: "far from liquidation (2% of the way)".
   `openOrders` after, if any. Stop there; offer nothing unless asked.

> Your Ondo account is worth $212.40: $150.00 free for new trades, $62.40 in use.
> One balance backs every position there (cross margin), far from liquidation.
>
> - **NVDA long 1.62** - entry $154.01, mark $155.50 - $251.91 position, $50.38 of your
>   money at 5x - up $2.41 - liquidates near $126.40 - no stop.

With no positions, the account line alone. With several, one line each.

## Points

`points` reads the account's Ondo Points, one entry in `seasons` per season, the `current` one last.

| Field | Means |
| --- | --- |
| `rank` | the account's place on Ondo's points board that season; `null` when it is not on the board |
| `points.total` | that season's points |
| `points.volume`, `points.openInterest` | season 2's two parts: from trading volume, and from positions held |
| `points.trading`, `points.referral`, `points.bonus`, ... | the rest of Ondo's breakdown; say only the ones above zero |
| `updatedAt` | when Ondo last refreshed the board |
| `boardName` | the name the account shows under on Ondo's public points board |

- Points are a score, not money: nothing reaches the wallet when they are earned. Never give
  them a dollar value or guess at a payout.
- Ondo adds each week's points at the end of the week, so trades this week are not in them yet.
- Season 1 is over. Its rewards are claimed on the Ondo Foundation's site (ondo.foundation);
  Butler cannot claim them.
- The weekly USDC rewards are not points: Ondo pays them into the account's balance (`account`).

> Season 2: 1,250 Ondo Points (1,150 from volume, 50 from open positions), rank 812.
> Ondo adds this week's at the week's end. Season 1: none.

## Say to the owner

- *"One approval: it sends $50 of your USDC to your Ondo account. The card shows Ondo's
  deposit address, not your wallet - that is right. About $49.60 arrives, in around
  five minutes."*
- *"$100 is on its way to your wallet on Ethereum; Ondo took its fee from your balance on top. Once it lands, Butler moves it on to Base."*

## The Platforms row

Butler's sync runs `scripts/portfolio.py` for each of the owner's
wallets and stores what it prints, so Ondo shows in Platforms beside every other venue.
It is read-only: it never signs, never signs in and never writes the vault. Never run it
to decide a trade; `account` is the live read.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/portfolio.py" --address <WALLET>
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/portfolio.py" positions --address <WALLET>
```

```json
{"ok":true,"status":"done","data":{"wallet":"0x1111...","asOf":"2026-11-26T05:00:00Z","currency":"USD","valueUsd":152.4,"availableUsd":101.25,"summary":[{"key":"cash","label":"Cash","kind":"usd","value":90.48,"show":"card"},{"key":"maintenance_margin","label":"Maintenance margin","kind":"usd","value":2.0,"show":"sheet"},{"key":"margin_used","label":"Margin in use","kind":"usd","value":59.52,"show":"sheet"},{"key":"available","label":"Available","kind":"usd","value":88.48,"show":"card"}],"positions":[{"id":"NVDA-USD.P","market":"NVDA-USD.P","outcome":null,"side":"short","size":3,"unit":"NVDA","entryPrice":100,"markPrice":99.2,"valueUsd":61.92,"pnlUsd":2.4,"details":[{"label":"Position size (USD)","value":"297.6"},{"label":"Leverage","value":"5"}]}],"orders":[]},"closeOut":{"...":"..."}}
```

Ondo shows an account only to its own credential, so the script reads on the API key the
helper keeps in the vault for that wallet, never the session. Its code is in the same file: `get_balances`, `get_positions` and
`get_open_orders` are the three reads, `to_portfolio` maps them, and the subcommands
`balances`, `positions` and `orders` print one read each.

| Field | At Ondo |
| --- | --- |
| `valueUsd` | the Ondo balance (`marginBalance`): cash plus the open positions' unrealised profit or loss. It is held at Ondo, so the wallet's own figures never include it. It equals the `cash` line plus every position's `valueUsd`, and `closeOut`'s `freeUsd` plus its positions (plus any `held` dust) |
| `summary` | four margin lines, only on the full read: `cash` (Ondo's equity less the positions' `valueUsd`: `closeOut.freeUsd`, plus dust under the fee), `maintenance_margin` (Ondo's `maintenanceMargin`, else `marginRatio` times the equity), `margin_used` (`usedMargin`), `available` = max(`cash` - `maintenance_margin`, 0) |
| `availableUsd` | what is free to open a new position with |
| position `side`, `size`, `unit` | long or short, and how much of the asset |
| position `valueUsd` | the position's share of the equity: its margin plus its unrealised profit or loss (never below 0), scaled down with the others when a loss runs past one position's margin, exactly as `closeOut` counts it. The `positions` subcommand has no balance, so it gives the unscaled margin plus profit or loss |
| position `pnlUsd` | unrealised profit or loss |
| position `details` | the position's size in dollars (notional; leverage makes it larger than the money behind it), leverage, margin, liquidation price, and the stop loss and take profit when set |
| order `type`, `price` | `limit` with its limit price; `sl`, `tp` or `stop` with the price that triggers it |
| order `filled` | how much of `size` has already traded |

| Answer | Meaning |
| --- | --- |
| `status: "not_used"` | this butler never opened an Ondo account for the wallet |
| `NO_CREDENTIAL` | there is no API key, or the vault is not restored yet: `login` |
| `CREDENTIAL_INVALID` | Ondo no longer takes the sign-in: `login` |
| `RATE_LIMITED`, `VENUE_DOWN` | Ondo is busy or down; the next sync reads it again |
| `BAD_ARGS`, `UNEXPECTED` | as written |
