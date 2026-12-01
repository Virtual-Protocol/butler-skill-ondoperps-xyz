Opens one Ondo Perps position from the duty's own wallet, closes all of it once its result
reaches the owner's target (or their stop), then finishes. It needs the `ondoperps-xyz` skill
installed: it runs that skill's helper from `ONDO_SCRIPTS`.

```text
sign in → deposit once (only when short) → wait for the credit → quote → open → watch → close → done
```

It checks once a minute. Setup starts when the program does, the moment the owner approves
the funding card, not on the first tick.

- **Sign in.** The wallet opens its own Ondo account and accepts Ondo's terms (`login
  --accept-terms`), with no card in a duty filed with `"autoExecute": true`.
- **Deposit once.** When the account cannot cover the margin, it sends `DEPOSIT_USD` from the
  duty wallet to the account's Ethereum deposit address in one `acp trade`, keyed, and then only
  reads until Ondo credits it, about five minutes. A send the wallet cannot cover yet (the
  funding still on its way) is tried again later. It never deposits a second amount.
- **Open.** A fresh `quote` with `MARKET`, `SIDE`, `MARGIN_USD` and `LEVERAGE`, then `open` at the
  market inside the quote's 0.5% bound. A quote that is not tradeable (market shut, nobody
  quoting) waits for the next minute. The fill's note gives the size, price, position, margin
  and Ondo's liquidation price.
- **Watch and close.** Each minute it reads the position. At `TAKE_PROFIT_PCT` or at minus
  `STOP_LOSS_PCT` it closes all of it at the market and finishes with the realised result.
  Once a close starts it finishes closing, even if the price turns back.

| Setting | Meaning |
| --- | --- |
| `ONDO_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | Ondo ticker, e.g. `NVDA` |
| `SIDE` | `long` or `short` |
| `MARGIN_USD` | the owner's own dollars in the position |
| `LEVERAGE` | whole number; the position is `MARGIN_USD` × this |
| `TAKE_PROFIT_PCT` | e.g. `5` for "+5%" |
| `PCT_OF` | `margin`: result on their own money (PnL over margin). `price`: price move from entry. The same at 1x; at 5x, 1% of price is 5% of margin |
| `STOP_LOSS_PCT` | optional, e.g. `3` closes at −3% |
| `DEPOSIT_USD` | optional; defaults to `MARGIN_USD` + 3% for the bridge and the fee |

The funding card (`fundUsdc`) is at least `DEPOSIT_USD`, or `MARGIN_USD` × 1.03 when it is left
out. "Close all at +5%" at 1x is `TAKE_PROFIT_PCT: 5`, and `PCT_OF` reads the same either way.

## What it will not do

- **Open twice.** Every open and close has its own key. An answer that is not a clear success
  is looked up at Ondo by that key before anything is sent again. After five opens Ondo placed
  nothing for, it finishes with Ondo's reason.
- **Add to a position it did not open.** On the owner's main wallet, a position already open in
  `MARKET` ends the duty with a note. There it closes only the size it opened, and the cash stays
  in their Ondo account.
- **Withdraw.** The cash stays in the duty wallet's Ondo account after the close. Deleting the
  duty closes that account out and brings the money home, as for any Ondo duty.
- **Use Ondo's own stop orders.** The target and stop are checked once a minute against Ondo's
  mark price. A fast market can move past either one between checks.
- **Resize, re-lever or switch market.** If the credited money cannot cover the margin and fee
  within 90 minutes, it finishes with what Ondo has available and opens nothing.
- **Sign without auto-execute.** A duty wallet that does not sign by itself ends at its first
  open with a note to file it again with `"autoExecute": true`.
