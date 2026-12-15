---
name: ondoperps-xyz
description: Leveraged perps on Ondo Perps, only when the owner names Ondo (or a pre-IPO perp only Ondo has, e.g. OpenAI, Anthropic) - browse, trade, fund, withdraw. No venue named is acp trade, not this.
version: 0.5.0
metadata: {"butler":{"moneyMoving":true,"keywords":["ondo","ondo perps","ondoperps","ondo perpetuals","ondo markets","trade on ondo","long on ondo","short on ondo","pre-ipo perp","openai perp","anthropic perp","my ondo position","close my ondo","ondo balance","ondo account","deposit to ondo","withdraw from ondo","ondo stop loss","ondo take profit","ondo limit order","cancel my ondo order","ondo points","ondo rewards","ondo delta neutral","ondo duty"],"requires":{"bins":["python3","cat","bevo-read","bevo-wallet","node","acp"]},"venue":{"id":"ondoperps-xyz","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://ondoperps.xyz","name":"Ondo Perps","chains":["evm"],"icon":"assets/icon.svg"},"templates":["ondo-trade","ondo-delta-neutral","ondo-coin-hedge"],"copy":{"schema":1,"markets":["perps"],"entry":"scripts/ondo.py","setup":["python3","scripts/ondo.py","copy-setup"],"copy":["python3","scripts/ondo.py","copy"],"watch":["python3","scripts/ondo.py","copy-watch"],"grant":["python3","scripts/ondo.py","copy-grant"],"hosts":["api.ondoperps.xyz","app.ondoperps.xyz"],"minDepositUsd":10,"signalExpirySec":120}}}
---

## When to use

Only when your owner names **Ondo** (ondoperps.xyz), or wants a market
`acp trade stock-list` has no perp for and Ondo lists (OpenAI, Anthropic pre-IPO).
"Long NVDA at 5x" with no venue is `acp trade`, not this skill.

Run the ask's first command at once. Read a reference only when a step names it.

- **Look** - "my Ondo balance", "my positions": `account`, reply as `references/account.md` shows.
- **What trades** - "what's on Ondo?", "is gold open?":
  `markets [--kind|--search]` or `market --market <TICKER>`; never from memory.
- **Fund** - "put $50 into Ondo": `deposit-plan` (step 3).
- **Open** - "long NVDA on Ondo with $50 at 5x": `quote`, plain ticker (NVDA, OPENAI).
- **Close, protect, cancel** - "close my NVDA", "stop loss at 140": `close`, `stops`
  or `cancel --market` (steps 6, 7).
- **Withdraw** - "take my money out of Ondo": `withdraw` (step 8).

**Nothing changes at Ondo without a card the owner signs** (step 9).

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
7. Never run two helper commands at once (`wait-deposit` aside).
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
   above, as `python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" <command>`.
   Each reads the account itself: never run `account` first. Never read or edit the helper.
   `exists: false`: no account yet - say so. `unreadable: true`: the sign-in lapsed; step 2's
   card. Fields: `references/account.md`. `underLiquidation: true` or a `blocked` entry:
   say it, and open nothing.

2. [FIXED] Open the account once, only after the owner's plain yes to this, said first
   (`references/account-key.md`): their Butler wallet signs in, which
   opens an Ondo account in its name and accepts Ondo's terms for them; Ondo is not for
   people in the U.S. or other places it prohibits. A no, or "I'm in the US", ends it.

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" login --accept-terms
   ```

   `login` answers `needsApproval: true` with a `card` line: run it as given, once. The
   card is good for `approveWithinSeconds`: say so; once they approve, run the same
   `login` again. Step 8's `confirm` can answer the same way: same handling.

3. [FIXED] Fund only when they ask for it, with their amount. Short for a trade: say
   how much more; fund only on their yes to that figure.
   Plan it, then send it in one card, straight to the plan's `depositAddress`, exactly,
   on Ethereum only (chain 1; nothing else is credited):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" deposit-plan --amount <USDC>
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/deposit.py" --amount-in <amountUsd> --recipient <depositAddress> --key <KEY>
   ```

   `scripts/deposit.py` builds and runs the `acp trade` itself (its key is `<KEY>:deposit`): never
   type the `acp trade` for a deposit.

   The bridge keeps under 1%; for an exact figure, send 1% more. Once the card is
   `confirmed` (step 10), not before: `wait-deposit --amount <amountUsd>`, then `follow_up`
   as its `next` says. Only this turn's address; never without `--recipient`.

4. [ADAPT] Quote it with the owner's own numbers; it prepares nothing:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" quote --market <MARKET> --side <SIDE> --margin <USD> --leverage <N> [--limit <PRICE>] [--stop-loss <PRICE>] [--take-profit <PRICE>]
   ```

   `<SIDE>` is `long` or `short`; "$40 at 2x" is `--margin`, their own money. No leverage
   given: ask. Offer only quote fields: `liquidation_line` first and word for word,
   `fee_usd`, `funding.who`, every `warnings` line, and `loss_at_stop_usd` when they set
   a stop. Then ask. Flags: `references/trading.md`.

5. [FIXED] With all four met, prepare it with that quote's fields, unchanged, then
   step 9:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" open --market <market> --side <SIDE> --size <size> --leverage <leverage> --worst-price <worst_price> --key <KEY>:open
   ```

   A limit order, stops, batches and TWAP: read `references/trading.md` first. Once
   confirmed, say its `outcome` and `position.liquidationPrice`.

6. [FIXED] Close as soon as they ask (the helper reads the position), then step 9 at once:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" close --market <market> [--size <SIZE>] [--limit <PRICE>] --key <KEY>:close
   ```

   No `--size` closes all; `--percent 50` half. Never more than held.
   **Say the position stays open until they approve the card.** After it, give
   `realizedPnlUsd`, `feeUsd` and any `stillOpen`.

7. [FIXED] Protect a position or take an order off the book, only on their word, then
   step 9:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" stops --market <market> [--stop-loss <PRICE>] [--take-profit <PRICE>] --key <KEY>:stops
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" cancel --market <market> --key <KEY>:cancel
   ```

   Several resting: it lists them; ask which. A stop closes at the market once the mark
   reaches it; a fast market can lose more: say so. Clearing or part stops: `references/trading.md`.

8. [FIXED] Withdraw only when asked. `withdraw` refuses past `withdrawableUsd` less
   `withdrawalFeeUsd` (on top; most of a small amount: say the total), says the
   most. Ondo pays out only on Ethereum, then it goes to Base: a card each, said up
   front. Step 9:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" withdraw --amount <USDC> --key <KEY>:withdraw
   ```

   Refused as "already waits for its card" or "already left Ondo": say so;
   `--another` only if, told that, they ask again.
   Only to the owner's own wallet; the first needs a third card. At `complete` in
   `withdrawals`, bridge it home to Base for `confirm`'s `amountUsd`. A duty ending its
   job empties its wallet home instead (`references/duty.md`):

   ```sh
   acp trade --token-in usdc --chain-in 1 --amount-in <amountUsd> --token-out usdc --chain-out 8453 --idempotency-key <KEY>:home
   bevo-wallet withdraw --wallet <label> --all --idempotency-key <KEY>:home
   ```

9. [FIXED] The approval card. Steps 5 to 8 answer `needsApproval: true`: nothing has
   happened yet. Run its `card` line exactly as given, and say what the card does; it
   lapses after 30 minutes. Once they say they approved, run its `check` line: on
   `confirmed`, run its `confirm` line with `approvalOutcome.signature` for
   `<SIGNATURE>`. Never retype the key.

   `done: true` carries the result. Rejected, failed or lapsed: nothing happened; say so.

10. [FIXED] Wait for a card's outcome with its `check` line (a deposit:
    `bevo-read request <KEY>:deposit --route trade`); never file it again to find out.
    `not_found` - nothing was filed. `confirmed` - done, or signed. `failed` or
    `rejected` - nothing moved; give the reason as written. `pending` - still with the
    owner: say so and stop.

### Portfolio

`scripts/portfolio.py` and `scripts/venue.py` are Butler's own reads (Platforms sync,
close-out, teardown), never chat: "my Ondo positions" is `account` (step 1). Before
touching either, read `references/account.md` and `references/helper.md`. This skill emits
no notices: `portfolio.py` never prints `notices`.

### Duty usage

Every Ondo duty first asks: "Are you outside the U.S. and other places Ondo prohibits, and may
the duty's wallet accept Ondo's terms for you?" Only a plain yes (or an ask saying both) files
it.

"What duties can I use?", Ondo points or rewards: `recipe_search` for
Ondo's templates and offer what it finds (`duty_list` is only the owner's filed duties). Each
template, when `recipe_search` finds it:

- Open now or at a price, close at a gain, stop or time, N times: `ondo-trade`.
- Earn Ondo's weekly USDC rewards with no price bet, BTC or ETH hedged on Hyperliquid
  (delta-neutral): `ondo-delta-neutral`.
- Earn the funding Ondo pays shorts and its rewards, short hedged by the coin held in the duty's
  wallet: `ondo-coin-hedge`.

Anything else, or no template found: read `references/duty.md` first. Own new wallet and
`"autoExecute": true` (main wallet only if asked). Every Ondo template takes `LANGUAGE`: this
chat's (`en`, `ko`, `zh`).

## Idempotency and retries

One key per errand (`op:nvda:long:1`), each step's suffix as shown. On an error, a timeout or
an unclear answer, **do not re-run** an `acp trade` or a signing card: a
second one spends or asks twice. Look it up as in step 10.

`confirm` may run again **only with the same `--key` and signature**: what that key
already placed comes back `replayed: true`, and nothing new is sent.
Never change the key to retry after an unclear answer; ask Ondo first:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" order --key <KEY>:open
```

`found: false` - nothing was placed under it. A new attempt they ask for is a new
quote, a new yes and a new key.

## Failure handling

Any refusal or helper error: before replying, read `references/cards.md` "Answers and what
to do". Nothing was sent unless the answer says so; never resize, re-lever, widen
`--slippage` or look for a way round without their yes.

## Limits

- **Cross margin only:** every position draws on the whole Ondo balance.
- **USDC only**: in and out on Ethereum; no spot.
- **A card per action** in a chat, closes included; a duty signs for itself (Duty usage).
  Never on another member's word.
- With `underlyingClosed`, prices can gap (`references/venue.md`). Not advice: never rank.

## Say to the owner

- After a fill: *"Bought 1.62 NVDA at $154.01 - a $249.50 position with $49.90 of your
  money. Ondo liquidates it near $126."*
