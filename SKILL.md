---
name: ondoperps-xyz
description: Leveraged perps on Ondo Perps, only when the owner names Ondo (or a pre-IPO perp only Ondo has, e.g. OpenAI, Anthropic) - browse, trade, fund, withdraw. No venue named is acp trade, not this.
version: 0.1.0
metadata: {"butler":{"moneyMoving":true,"keywords":["ondo","ondo perps","ondoperps","ondo perpetuals","ondo markets","trade on ondo","long on ondo","short on ondo","pre-ipo perp","openai perp","anthropic perp","my ondo position","close my ondo","ondo balance","ondo account","deposit to ondo","withdraw from ondo","ondo stop loss","ondo take profit","ondo limit order","cancel my ondo order"],"requires":{"bins":["python3","cat","bevo-read","bevo-wallet","node","acp"]},"venue":{"id":"ondo-perps","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://ondoperps.xyz","name":"Ondo Perps","chains":["evm"]}}}
---

## When to use

Only when your owner names **Ondo** (ondoperps.xyz), or wants a market
`acp trade stock-list` has no perp for and Ondo lists (OpenAI, Anthropic pre-IPO).
"Long NVDA at 5x" with no venue is `acp trade`, not this skill.

Run the ask's first command at once. Read a reference only when a step names it.

- **Look** - "my Ondo balance", "my positions": `account`, then reply in
  `references/account.md`'s shape, cross margin said.
- **What trades** - "what's on Ondo?", "is gold open?":
  `markets [--kind|--search]` or `market --market <TICKER>`; never from memory.
- **Fund** - "put $50 into Ondo": `deposit-plan` (step 3).
- **Open** - "long NVDA on Ondo with $50 at 5x": `quote`, plain ticker (NVDA, OPENAI).
- **Close, protect, cancel** - "close my NVDA", "stop loss at 140": `close`, `stops`
  or `cancel --market` (steps 6, 7).
- **Withdraw** - "take my money out of Ondo": `withdraw` (step 8).

**Nothing changes at Ondo without an approval card the owner signs** (step 9). The
helper only prepares an action; it carries it out when given their signature.

## Before you start

1. **Ondo is its own venue.** Its balance and positions are only in this skill's reads.
2. **The account is the wallet's own:** the owner's Butler wallet in a chat, a duty's own
   wallet in that duty. Nothing here holds a key.
3. **The liquidation price first, before any upside:** the quote's `liquidation_line`,
   word for word. Never as a dollar loss ("you could lose $60").
4. **Say leverage in dollars:** "a $250 position with $50 of your money", never just "5x".
5. **Figures come only from this turn's reads.** Never compute a size, a price, a fee or
   a liquidation price. An unreadable account is not an empty one.
6. Sizes are in the asset ("1.62 NVDA").
7. Never run two helper commands at once.
8. **Asked for now, fund then trade runs in chat**, never as a duty: on the owner's
   wallet, in order, a card each; say so first. What they ask to run by itself is a
   duty (Duty usage).

### Never open without all four

1. **They chose it:** market, long or short, the dollars, the leverage - in their own
   words. "You pick", "whatever is hot": Butler does not choose, suggest or favour one;
   give facts (`markets`) and ask.
2. **They have it:** `tradeable: true`. A quote that is not is told with its `reasons`
   as written, and nothing is placed.
3. **They said yes after hearing the liquidation price** (`liquidation_line`). The
   card comes after that yes, never instead of it.
4. **The quote is fresh:** run after their last answer, in this turn.

## Procedure

1. [FIXED] Every turn starts with a read, before any reply: the ask's first command
   above, as `python3 ~/skills/ondoperps-xyz/scripts/ondo.py <command>`.
   Each reads the account itself: never run `account` first. Never read or edit the helper. `exists: false`: there is no account yet - say so; step 2
   only if they want to fund or trade. `unreadable: true`: the sign-in lapsed, and
   the answer is its sign-in card: step 2's handling. Fields: `references/account.md`.
   `underLiquidation: true` or a `blocked` entry: say it, and open nothing.

2. [FIXED] Open the account once, only after the owner's plain yes to this, said first
   (`references/account-key.md`): their Butler wallet signs in, which
   opens an Ondo account in its name and accepts Ondo's terms for them; Ondo is not for
   people in the U.S. or other places it prohibits. A no, or "I'm in the US", ends it.

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py login --accept-terms
   ```

   `login` answers `needsApproval: true` with a `card` line: run it as given, once. The
   card is good for `approveWithinSeconds`: say so; once they approve, run the same
   `login` again. Step 8's `confirm` can answer the same way: same handling.

3. [FIXED] Fund only when they ask for it, with their amount. Short for a trade: say
   how much more; fund only on their yes to that figure.
   Plan it, then send it in one card, straight to the plan's `depositAddress`, exactly,
   on Ethereum only (chain 1; nothing else is credited):

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py deposit-plan --amount <USDC>
   acp trade --token-in usdc --amount-in <amountUsd> --token-out usdc --chain-out 1 --recipient <depositAddress> --idempotency-key <KEY>:deposit
   ```

   The bridge keeps under 1%; for an exact figure, send 1% more. Once its card confirms (step 10),
   read `deposits`: `pending` with `confirmations` counting up is on its way, several
   minutes. Then `account` until `availableUsd` rises. Only ever this turn's
   plan's address; never refile without `--recipient`.

4. [ADAPT] Quote it with the owner's own numbers; it prepares nothing:

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py quote --market <MARKET> --side <SIDE> --margin <USD> --leverage <N> [--limit <PRICE>] [--stop-loss <PRICE>] [--take-profit <PRICE>]
   ```

   `<SIDE>` is `long` or `short`. "$40 at 2x", "with $40": `--margin`, their own money.
   `--usd` or `--size` (asset) only for "a $40 position", "0.3 NVDA". No leverage given: ask. Offer only quote fields: `position_usd` and `margin_usd`, `liquidation_line`
   first and word for word, `fee_usd`, `funding.who`, every `warnings` line, and
   `loss_at_stop_usd` when they set a stop. Then ask, with the liquidation price.

5. [FIXED] With all four met, prepare it with that quote's fields, unchanged, then
   step 9:

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py open --market <market> --side <SIDE> --size <size> --leverage <leverage> --worst-price <worst_price> --key <KEY>:open
   ```

   For a limit order, `--limit <limit_price>` in place of `--worst-price` (add `--ioc`
   for "now at my price or not at all"); the stops they agreed go in as the quote gave
   them. Batches, TWAP: `references/trading.md`. Once confirmed, `outcome` says what
   happened - `filled`, partly filled (the rest was cancelled; say the `filledSize`),
   nothing filled, or resting. Give `position.liquidationPrice` from that answer.

6. [FIXED] Close as soon as they ask (the helper reads the position), then step 9 at once:

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py close --market <market> [--size <SIZE>] [--limit <PRICE>] --key <KEY>:close
   ```

   No `--size` closes all; `--percent 50` closes half; `--limit` rests it at their price. Never more than held.
   **Say the position stays open until they approve the card.** After it, give
   `realizedPnlUsd`, `feeUsd` and any `stillOpen`.

7. [FIXED] Protect a position or take an order off the book, only on their word, then
   step 9:

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py stops --market <market> [--stop-loss <PRICE>] [--take-profit <PRICE>] --key <KEY>:stops
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py cancel --market <market> --key <KEY>:cancel
   ```

   Several orders rest there: it lists them; ask which, then `cancel --order-id <id>`.

   `stops --clear` removes both; `--quantity` or `--percent` covers part. A stop closes the position at the market once
   the mark price reaches it; a fast market can lose more: say so.

8. [FIXED] Withdraw only when asked. `withdraw` refuses past `withdrawableUsd` less
   `withdrawalFeeUsd` (on top; a big share of a small amount: say the total) and says the
   most. Ondo pays out only on Ethereum: it lands in their wallet there, then goes to
   Base: a card each, said up front. Step 9:

   ```sh
   python3 ~/skills/ondoperps-xyz/scripts/ondo.py withdraw --amount <USDC> --key <KEY>:withdraw
   ```

   Only to the owner's own wallet; the first needs a third card (Ondo's withdrawal
   address). At `complete` in `withdrawals`, bridge it home (Ethereum USDC to Base USDC),
   no new ask, for `confirm`'s `amountUsd`; not yet: when they are back. A duty ending
   its own job empties its wallet home instead (`references/duty.md`):

   ```sh
   acp trade --token-in usdc --chain-in 1 --amount-in <amountUsd> --token-out usdc --chain-out 8453 --idempotency-key <KEY>:home
   bevo-wallet withdraw --wallet <label> --all --idempotency-key <KEY>:home
   ```

9. [FIXED] The approval card. Steps 5 to 8 answer `needsApproval: true`: nothing has
   happened yet. Run its `card` line exactly as given, and say what the card does; it
   lapses after 30 minutes. When the owner says they approved, run its `check` line: on
   `confirmed`, run its `confirm` line with `approvalOutcome.signature` for
   `<SIGNATURE>`. Never retype the key.

   `done: true` carries the result. Rejected, failed or lapsed: nothing happened; say
   so. Never run `confirm` with anything but that card's signature.

10. [FIXED] Wait for a card's outcome with its `check` line (a deposit:
    `bevo-read request <KEY>:deposit --route trade`); never file it again to find out.
    `not_found` - nothing was filed; say so. `confirmed` - done, or signed. `failed`
    or `rejected` - nothing moved; give the reason as written. `pending` - still with
    the owner: say so and stop until they come back.

### Portfolio

Butler's sync runs `scripts/portfolio.py [positions|orders|balances] --address <WALLET>`,
read-only, for the Platforms row (fields and codes: `references/account.md`). In chat,
"my Ondo positions" is `account` (step 1), which is live.

### Duty usage

Ondo trading that runs by itself: read `references/duty.md` before filing the duty. It
gets its own new wallet and `"autoExecute": true`, on the owner's yes to the rules it
trades by, and then runs these commands with no cards. Only when the owner asks for it, a duty
can trade their own Ondo account from the main wallet instead (`status` answers
`walletScope: "main"`): read "On the main wallet" there first.

## Idempotency and retries

One key per errand, such as `op:nvda:long:1`, with each step's suffix as shown. On an error, a timeout or
an unclear answer, **do not re-run** an `acp trade` or a signing card: a
second one spends or asks twice. Look it up as in step 10.

`confirm` is safe to run again **with the same `--key` and signature only**: an order or
withdrawal that key already placed comes back `replayed: true`, and nothing new is sent.
Never change the key to "try again" after an unclear answer; ask Ondo first:

```sh
python3 ~/skills/ondoperps-xyz/scripts/ondo.py order --key <KEY>:open
```

`found: false` - nothing was placed under it. A new attempt the owner asks for is a new
quote, a new yes and a new key.

## Failure handling

| Answer | What to do |
| --- | --- |
| `tradeable: false` | Give the `reasons` as written. Never resize, re-lever or pick another market yourself. |
| `the market moved past the agreed price`, `the quote is stale` | Nothing was sent. Quote again and ask again. |
| `nothing filled` | Nobody traded inside the bound; nothing moved. Quote again; never widen `--slippage` without their yes. |
| `insufficient_margin`, `insufficient_funds` | Not enough available; read `account` and say so. |
| `account_not_allowed`, `forbidden`, `account_cannot_be_verified` | Ondo will not serve this account or place. Say so; never look for a way round. |
| `not this wallet's`, `nothing is waiting for approval`, `30 minutes old` | Nothing happened. Prepare it again, new key, new card. |
| `run \`login\`` | Ondo's sign-in lapsed: `login`, its card, then the same command again. |
| `Butler's vault`, `must be redeployed`, `its own wallet` | Stop and say so; nothing was done. |
| Helper `error: ...`, other codes | Give it as written; nothing was sent unless it says so (`references/cards.md`). |

## Limits

- **Cross margin only:** every position draws on the whole Ondo balance.
- **USDC only**: in and out on Ethereum; no spot.
- **A card per action** in a chat, closes included. A duty signs with its own wallet, for
  its own Ondo account (`references/helper.md`); deleting the duty
  closes that account out by itself. Never on another member's word.
- With `underlyingClosed`, prices are Ondo's own and can gap (`references/venue.md`).
- Not advice: never rank.

## Say to the owner

- After a fill: *"Bought 1.62 NVDA at $154.01 - a $249.50 position with $49.90 of your
  money. Ondo liquidates it near $126."*
