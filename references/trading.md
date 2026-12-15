# Opening, closing and protecting a position

`SKILL.md` has the steps. This is what to ask, what to say, and what each kind of order
does.

## First time on Ondo

Before the first open, get a plain yes to each. Put them in the same message as that
first quote's offer, so one yes covers them and the trade; never as a step after the
owner has already said yes to it. A no or a vague answer stops it:

1. *"This is leverage: a $250 position with $50 of your money moves five times as fast
   as the stock, both ways. Clear?"*
2. *"All your Ondo positions share one balance. A big loss on one can use up money you
   meant for another, or all of it. Clear?"*
3. *"You pay or receive a small funding payment several times a day while it is open.
   Clear?"*

## What they must choose

| | Ask when missing | Never |
| --- | --- | --- |
| Market | "Which one?" - offer `markets --search` hits when they named a company | pick the "closest" ticker |
| Long or short | "Up or down?" | assume long |
| Money | "How much of your own money?" (`--margin`) or "how big a position?" (`--usd`) | size it to the balance |
| Leverage | "At what leverage? It goes up to `maxLeverage` on this one." | default to the maximum, or to any number |

A percentage of the balance ("half my Ondo money") is their choice: take `availableUsd`
from this turn's `account`, say the dollar figure back, and quote that.

## A market order (the default)

Once its card is approved, the helper sends an order that fills **now, at `worst_price`
or better, or not at all**. If the market has moved past that price while the card
waited, nothing is sent: quote again.
It is never left on the book. `worst_price` is 0.5% past the best price; the owner can
ask for another bound, which goes to the quote as `--slippage`.

- `filled` - say the size, the average price, the fee, then the position's
  `liquidationPrice` from `account`.
- `partly filled; the rest was cancelled` - the book was thinner than the quote showed.
  Say what filled. The rest is a new quote and a new yes, never a silent top-up.
- `nothing filled` - the price moved away inside the second between quote and order.
  Nothing happened. Quote again.

## A limit order ("buy NVDA at 150", "or better")

Quote with `--limit <PRICE>`, then `open` with `--limit` in place of `--worst-price`.
It rests on the book until it fills, or until they cancel it. Say:

- It may never fill. Its margin is held while it waits.
- It can fill while they are away, at any hour, and then it is a live position.
- A limit through the market (a buy above the ask) fills at once; the quote warns.

`account` lists it under `openOrders`. To take it off: `cancel` with its `orderId`.
`--post-only` makes Ondo refuse it rather than fill at once; use it only when they ask
for "maker only" or "post only".

## Stops

Two ways, and they are not the same:

- **With the open** (`--stop-loss`, `--take-profit` on the quote and the open): covers
  the size of that order.
- **On the position** (`stops`): covers the whole position, one stop loss and one take
  profit per market. Setting one again replaces it.

To remove both, `stops --clear`. To remove only one, `cancel` the waiting order that
`account` lists with its `triggerPrice` and `stopType`: one card, and the other stays.

Either way a stop is a market order sent when the **mark price** reaches the trigger:

- It can fill worse than the trigger in a fast or thin market, weekends especially.
- When one of the pair triggers, the other is cancelled.
- If liquidity is short, Ondo closes what it safely can and cancels the stop; part of
  the position can stay open with no stop on it. After any trigger, read `account`.
- A stop past the estimated liquidation price may never trigger; the quote warns about one
  (Ondo's own refusal is the gate). Say the warning.

Say the dollar figure: *"With the stop at $140 you lose about $23 if it closes exactly
there."* (`loss_at_stop_usd`).

## Closing

`close` sends a reduce-only order: it can only shrink the position, never flip it.

- All of it by default; `--size` for part. More than they hold is refused: say what
  they hold and ask.
- It is bounded like an open (0.5% past the best price). `nothing filled` or a
  `stillOpen` above 0 means part or all of it is still open: say so at once, and close
  again only on their word, with a new key.
- Closing never waits for a quote or a question about why. They asked: prepare it and
  file its card at once, and say plainly that **the position stays open until they
  approve it**. Then report `realizedPnlUsd` and `feeUsd`.

## Adding, reducing, flipping

- **Adding** to a position on the same side is an ordinary open. The quote warns that
  the leverage chosen now applies to the whole position.
- **Reducing** is a `close --size`.
- **Flipping** (long to short) is a close, then a new quote, a new yes and a new open.
  An open against an existing position is refused so one order never does both.

## At their price, now or not at all

"Buy NVDA at 150 right now, but not above": `open` with `--limit 150 --ioc`. It fills
what it can at that price or better at once, and the rest is cancelled; nothing rests.
At a price the market is already past it would fill nothing, so it is refused before
any card.

## Closing at their price

"Sell my long at 2,000": `close --limit 2000`. A reduce-only order that rests until the
price is reached. It can only shrink the position. It holds no extra margin, and it stays
on the book after the position is gone only until Ondo cancels it.

## A stop on part of the position

`stops --quantity <size>` with `--stop-loss` or `--take-profit`: that much of the
position closes when it triggers; the rest stays open. Ondo keeps one position stop loss
and one take profit per market, so a new one replaces the old.

## Several orders off the book

`cancel --all` takes every resting order off, or only one market's with `--market`;
`cancel --order-ids <id,id>` takes the ones named. Stops waiting to trigger count as
orders. The card lists what is resting when it is made, and only those are cancelled:
an order placed after it is never cancelled by it. Positions are not closed.

## Several orders on one card

Up to 8 opens on one card, one row each, as a JSON list:

```json
[{"market": "ETH", "side": "long", "size": "0.002", "leverage": "2", "worst_price": "1795"},
 {"market": "NVDA", "side": "long", "size": "0.02", "leverage": "2", "limit": "140", "post_only": true}]
```

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" open-batch --orders '<JSON list>' --key <KEY>:batch
```

Each order is checked as one `open` is: `worst_price` from a fresh `quote`, or `limit`
(with `ioc` or `post_only`). One market has one leverage, so two orders on it must agree.
Ondo takes each order alone: the answer lists `placed` and `refused`. Then read
`account`. Every order is still the owner's choice, said back to them first.

## Spread over time (TWAP)

"Buy 2 NVDA over the next hour": child orders at the market, one every `--every`
seconds, for `--minutes` (5 minutes to 24 hours, 2 to 200 child orders, the minutes a
whole number of `--every`).

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" twap --market <MARKET> --side <SIDE> --size <SIZE> --minutes <N> --every <SECONDS> --price-limit <PRICE> --leverage <N> --key <KEY>:twap
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" twap-status [--id <twapId>]
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" twap-cancel --id <twapId> --key <KEY>:twapstop
```

Quote it first with their own figure, `quote --size <SIZE>` (never a dollar figure you
worked out), for the `liquidation_line` and their yes. `--price-limit` is always
required: the most a buy pays, the least a sell takes. A child
order past it is not placed. Ask the owner for it; never pick one. `--reduce-only`
closes instead of opening, and needs no leverage. Stopping it is its own card; what has
filled stays. The fill is spread out, so the average price is only known at the end:
read `twap-status`.

## Not offered

- **Dollar-sized market buys.** Ondo takes them only as plain market orders, with no
  price limit. `quote --usd` sizes in dollars and still bounds the price.
- **A cancel-all timer.** Ondo offers it only over a live connection, which this skill
  does not hold open.
- **Stop-limit, trailing stops, fill-or-kill, isolated margin.** Ondo does not offer
  them.

## Say to the owner

- *"Open a $250 NVDA long with $50 of your money, at 5x? Ondo liquidates it if NVDA
  falls to about $126, about 18% from $154.01. The fee is $0.12, and longs are paying
  shorts funding right now."*
- *"Bought 1.62 NVDA at $154.01. Ondo liquidates it near $126.40."*
- *"Only 1.00 of the 1.62 filled; the rest was cancelled. Want me to quote the
  remainder?"*
- *"Closed. You made $4.10 after $0.25 in fees; $64.10 is free in your Ondo account."*

## Quote and order details (moved from SKILL.md)

- `<SIDE>` is `long` or `short`. "$40 at 2x" and "with $40" are `--margin`; `--usd` or `--size`
  (asset) only for "a $40 position" or "0.3 NVDA". No leverage given: ask.
- Offer only quote fields: `position_usd` and `margin_usd`, `liquidation_line` first and word
  for word, `fee_usd`, `funding.who`, every `warnings` line, and `loss_at_stop_usd` when they set a stop.
  Then ask, with the liquidation price.
- A limit order: `--limit <limit_price>` in place of `--worst-price` (add `--ioc` for "now at
  my price or not at all"); the stops they agreed go in as the quote gave them. Partly filled:
  say the `filledSize`.
- Close: `--limit` rests the close at their price.
- Stops: `stops --clear` removes both; `--quantity` or `--percent` covers part. `cancel --order-id <id>`
  takes one resting order off.
- `withdraw --all` takes the most Ondo allows.
