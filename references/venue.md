# Ondo Perps: how the venue behaves

What does not change day to day. Every number - prices, fees, leverage caps, sizes,
which markets are open - comes from the helper's reads, never from here.

## What it is

An order-book exchange for perpetual futures on real-world assets and crypto: stocks,
ETFs, indices, commodities, FX pairs, pre-IPO companies and the large coins. A perp is
a bet on the price, long or short; the owner never owns the share or the gold, gets no
dividend and no vote. Everything is margined and settled in USDC.

`markets` lists them with their `kind`. A market's name is the ticker and `-USD.P`.

## One balance for everything

Ondo is **cross margin** and has no other mode. Every position is backed by the whole
account:

- A gain on one position frees margin for the others; a loss on one eats it.
- Liquidation is about the account's health, not one position's. `liquidationGaugePct`
  near 100 means it is close.
- `leverage` is set per market and only decides how much margin a position holds back.
  It does not cap the loss at that margin.

So a position's liquidation price depends on the whole balance and every other
position: say Ondo's `liquidationPrice`, never a figure worked out from its margin.

## The mark price

Ondo judges unrealised results, liquidations and stops by its **mark price**, a
smoothed figure built from an outside price feed and its own order book - not the last
trade. A stop can therefore trigger a little before or after the last traded price
touches it.

## When the real market is shut

Stock, ETF, index and commodity markets close overnight, at weekends and on holidays.
The perp keeps trading. While `underlyingClosed` is true:

- The price is discovered on Ondo's own book alone. Books are thinner and spreads wider.
- When the real market reopens the price can jump to it, straight through a stop.
- Ondo may narrow the price range it accepts for orders.

Say so before any open the quote flags, in plain words: *"The stock market is closed
right now, so this trades at Ondo's own price and can jump when it reopens."* Crypto
markets never close.

## Funding

Several times a day longs pay shorts or shorts pay longs, a small fraction of the
position's value, to keep the perp near the real price. `funding.who` says which way it
is running now and `ratePct` how much each interval. It changes; a position held for
weeks can pay a noticeable amount. A position's `fundingUsd` is the running total.

## Fees

A percentage of each fill's value, taken in USDC from the account, on the way in and
again on the way out. An order that fills at once pays the taker rate; a resting limit
order that someone else fills pays the lower maker rate. An order that opens or adds through
this skill also pays Virtuals' builder fee: 0.5% of the owner's own money in it, and never more
than 0.10% of the position (so 0.10% up to 5x, 0.05% at 10x). A close, a stop set on an open
position and a TWAP pay none; a stop loss or take profit set with the open is part of that order,
and Ondo charges its close the open's builder rate. `fee_usd` in the
quote (both fees) and `feeUsd` on the order are the figures to say. A USDC withdrawal has its own flat fee,
`withdrawalFeeUsd`.

## Liquidation

When the account's value falls to the maintenance margin its positions need, Ondo closes
them at the market and takes a liquidation fee. What is left afterwards is usually
little or nothing. There is no margin call and no warning from Ondo: the only warnings
are the ones Butler gives from `account`. In extreme markets Ondo can also close
profitable positions against bankrupt ones (auto-deleveraging); it is rare, and shows
in `fills`.

## Order protections

- Ondo refuses a limit price too far from the mark, and a market order that the book
  cannot fill inside its permitted range.
- Two orders from the same account never trade with each other: a new order that would
  cross the owner's own resting order cancels that resting order instead.
- Sizes and prices move in steps per market (`sizeStep`, `priceStep`); the helper
  rounds a size down and refuses a price off the step.

## Who can use it

Ondo Perps is not offered to people or residents of the U.S., Panama and other
jurisdictions Ondo prohibits, and it is in public beta: limits, fees and markets can
change, and it has maintenance windows. An account Ondo will not serve answers
`account_not_allowed` or `forbidden`; that is final from here.

## Say to the owner

- *"This is a bet on NVDA's price, not the share itself: no dividend, and it can be
  liquidated."*
- *"Your whole Ondo balance backs every position there, so one bad trade can take all
  of it."*
- *"US stocks are closed until Monday; the price on Ondo over the weekend is Ondo's own
  and can jump at the open."*
