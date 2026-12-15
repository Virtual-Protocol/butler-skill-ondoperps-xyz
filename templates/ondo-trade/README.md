Trades one Ondo Perps market from the duty's own wallet: opens now or once the price reaches the
owner's level, lets Ondo close it at their target or stop (or closes it after a set time), and
repeats up to `MAX_TRADES` times. It needs the `ondoperps-xyz` skill installed: it runs that skill's
helper from `ONDO_SCRIPTS`.

```text
ready (sign in → deposit once if short → credit) → wait for ENTRY → open with Ondo's target and stop → watch → closed → again, up to MAX_TRADES
```

It checks once a minute. Setup starts when the program does, the moment the owner approves the
funding card, not on the first tick.

- **Ready.** The helper's `ready` signs the wallet in to Ondo (accepting Ondo's terms, with no card
  in a duty filed with `"autoExecute": true`), and when the account cannot cover a trade moves
  `DEPOSIT_USD` in, with no card: the duty wallet bridges its funding-card USDC from Base to its own
  address on Ethereum, then sends it to the account's Ethereum deposit address (a send from a duty's
  own wallet runs hands-free; a trade naming another address would ask). Then it waits for Ondo's
  credit, about five minutes. A step the wallet cannot cover yet is tried again later. It never
  deposits a second time.
- **Entry.** `ENTRY: now` opens at once. `below` waits until Ondo's price is at or under
  `ENTRY_PRICE` (buy the dip), `above` until it is at or over it (a breakout).
- **Open.** One `open --margin` with `MARKET`, `SIDE`, `MARGIN_USD` and `LEVERAGE`, at the market
  inside a 0.5% bound, with `TAKE_PROFIT_PCT` and `STOP_LOSS_PCT` placed **at Ondo**, so they
  close it even while the duty is paused. The fill's note gives the size, price, position, margin
  and Ondo's liquidation price.
- **Close.** Ondo closes it at the target or stop. `CLOSE_AFTER_HOURS` closes a trade still open
  after that long, at the market. Each close's result (after fees) is noted.
- **Repeat.** With `MAX_TRADES` above 1 it waits for `ENTRY` again after each close. It finishes
  after the last one with the total.

| Setting | Meaning |
| --- | --- |
| `ONDO_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | Ondo ticker, e.g. `NVDA` |
| `SIDE` | `long` or `short` |
| `MARGIN_USD` | the owner's own dollars in each trade |
| `LEVERAGE` | whole number; the position is `MARGIN_USD` × this |
| `ENTRY` | `now` (default), `below` or `above` |
| `ENTRY_PRICE` | with `below` / `above`: the price to wait for |
| `TAKE_PROFIT_PCT` | optional, e.g. `5` for "+5%" |
| `STOP_LOSS_PCT` | optional, e.g. `3` closes at −3% |
| `PCT_OF` | `margin` (default): the result on their own money, so at 2x a 5% target is a 2.5% price move. `price`: the price move itself. The same at 1x |
| `CLOSE_AFTER_HOURS` | optional: close a trade still open after this many hours |
| `MAX_TRADES` | how many trades in all, one at a time; 1 by default |
| `DEPOSIT_USD` | optional; what to send into Ondo once when short; the shortfall plus 3% by default |
| `LANGUAGE` | `en`, `ko` or `zh`: every note's language, for good; the chat's when filed, else the owner's app language |

At least one way out is required: `TAKE_PROFIT_PCT`, `STOP_LOSS_PCT` or `CLOSE_AFTER_HOURS`. The
funding card (`fundUsdc`) is at least `DEPOSIT_USD`, or `MARGIN_USD` × 1.03 when it is left out.

## What it will not do

- **Open twice.** Every open and close has its own key. An answer that is not a clear success is
  looked up at Ondo by that key before anything is sent again. After five opens Ondo placed nothing
  for, it finishes with Ondo's reason.
- **Add to a position it did not open.** On the owner's main wallet, a position already open in
  `MARKET` ends the duty with a note. There it closes only the size it opened, and the cash stays in
  their Ondo account.
- **Withdraw.** The cash stays in the duty wallet's Ondo account. Deleting the duty closes that
  account out and brings the money home, as for any Ondo duty.
- **Deposit again.** One deposit, ever. A trade the credited money cannot cover finishes the duty
  with what Ondo has available.
- **Resize, re-lever or switch market.** Each trade is the owner's numbers or nothing.
- **Sign without auto-execute.** A duty wallet that does not sign by itself ends at its first open
  with a note to file it again with `"autoExecute": true`.
