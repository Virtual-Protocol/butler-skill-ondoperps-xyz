Holds BTC or ETH delta-neutral from the duty's own wallet: a position on Ondo Perps and the same
size the other way on Hyperliquid, so the price cancels out and what is left is Ondo's weekly
rewards. It needs the `ondoperps-xyz` skill installed: it runs that skill's helper from
`ONDO_SCRIPTS`. It is filed with a new wallet (`"wallet": "new"`), `"autoExecute": true` and a
funding card of at least 2.2 × `MARGIN_USD`. That card is the only one the owner sees.

```text
fund Ondo (Base → Ethereum) and Hyperliquid → open Ondo, Hyperliquid follows → hold, checking every minute → close both
```

- **Setup.** Starts the moment the funding card is approved. The helper's `ready` signs in to Ondo
  (accepting its terms) and deposits `MARGIN_USD` × 1.05; the same amount then goes to Hyperliquid.
  Ondo credits in about 15 minutes.
- **Open.** Ondo first, at the market inside a 0.5% bound; Hyperliquid then takes the same size the
  other way. What Ondo filled is the hedge's size.
- **Each minute.** It reads both accounts and makes Hyperliquid match Ondo again once they differ
  by $15 or more. It closes both sides at `MAX_LOSS_PCT`, after `RUN_DAYS`, when the Ondo side is
  gone, when Hyperliquid refuses the hedge three times running, or after a big move.
- **A big move.** Once the price is 1 / (2 × `LEVERAGE`) from where the hedge opened (25% at 2x,
  10% at 5x), one side has lost half its margin: both sides are closed, clear of liquidation.
- **Smart volume**, only with `WEEKLY_VOLUME_USD`. One order rests at the top of Ondo's book, of
  varied size, walking the Ondo side down to 80% of the hedge and back up. A fill is hedged on
  Hyperliquid at the next check. It stops for the week at `WEEKLY_VOLUME_USD`.
- **End.** With both sides closed it finishes with what the two accounts hold. The cash stays at
  the venues: deleting the duty withdraws both and brings it home. Once a side is open it never
  ends with one still open: a failed step is tried again each minute, and told after ten.

| Setting | Meaning |
| --- | --- |
| `ONDO_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | `BTC` or `ETH` |
| `MARGIN_USD` | the owner's own dollars behind each side, at least 50 |
| `LEVERAGE` | 1 to 5, 2 by default; each side's position is `MARGIN_USD` × this |
| `ONDO_SIDE` | `short` (default) or `long`; Hyperliquid holds the other way |
| `MAX_LOSS_PCT` | 3 by default: the fall in what the two accounts are worth together, fees and funding counted |
| `RUN_DAYS` | optional: close after this many days |
| `WEEKLY_VOLUME_USD` | optional: turns smart volume on, and caps its Ondo volume each week |
| `QUOTE_USD` | optional: each resting order's size, at most a fifth of the position; 5% of it by default |

The owner hears these before agreeing: each venue can liquidate its own side; it is leverage on
both; Ondo is not for people in the U.S. or other places it prohibits; and Ondo's rewards rules ban
wash trading and "gaming", let Ondo withhold or claw back rewards, and can end at any time.
Hyperliquid opens through Butler carry Butler's fee.

## What it will not do

- **Run on the main wallet, or with cards.** It finishes at once with a note.
- **Promise rewards, or read them.** Ondo pays them weekly by its own rules; nothing here counts them.
- **Bet on the price.** It never holds one side on purpose. The sides can differ by one resting
  order's size until the next check, and by under $15 for longer.
- **Move margin between venues, top up, or shrink.** A side that runs low ends the hedge.
- **Withdraw.** Deleting the duty does that.
- **Pick the market, size, leverage or direction.** Each is the owner's figure.
