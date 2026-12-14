Holds BTC or ETH price-neutral from the duty's own wallet: a short on Ondo Perps and the same amount
of the coin itself in the wallet, so the price cancels out. What is left is the funding Ondo's shorts
receive each hour and Ondo's weekly rewards, both paid in USDC into the Ondo account. It needs the
`ondoperps-xyz` skill installed: it runs that skill's helper from `ONDO_SCRIPTS`. It is filed with a
new wallet (`"wallet": "new"`), `"autoExecute": true` and a funding card of at least 2.1 ×
`MARGIN_USD`. It is the owner's only card.

- **Setup.** Starts the moment the funding card is approved. The helper's `ready` signs in to Ondo
  (accepting its terms) and deposits `MARGIN_USD` × 1.05; the rest stays in the wallet as USDC for
  the coin. Ondo credits in about 15 minutes.
- **Open.** Only once shorts have been paid funding, on balance, over the last 72 hours; until
  then it waits, and says so after a day. Ondo first, a short at 1x at the market inside a 0.5%
  bound; the wallet then buys the same amount of the coin on Base (cbBTC for BTC, ETH for ETH).
- **Each minute.** It makes the coin match the short again once they differ by $15 or more. A
  swap is given ten minutes to show in the wallet before another may be sent.
- **How it is doing.** Its status line gives the funding received and the result against the
  start, before closing costs; `duty_logs` has both each hour (`holding:`), the owner once a day.
- **Exits.** It closes both sides at `MAX_LOSS_PCT`, after `RUN_DAYS`, when the Ondo short is gone,
  when the wallet cannot buy the coin three times running, once funding has turned for
  `FUNDING_CLOSE_DAYS`, or once the price is 50% above the open: the short has then lost half its
  margin, and the coin gained it. A fall puts neither side at risk.
- **Funding.** A few times a day it adds up Ondo's hourly funding. Once shorts have paid, on
  balance, over `FUNDING_WARN_DAYS` it tells the owner; over `FUNDING_CLOSE_DAYS` it closes.
- **End.** With both sides closed it finishes. The cash stays in the Ondo account and the wallet:
  deleting the duty brings it all home. It never ends with one side still open: a failed step is
  tried again each minute, and told after ten.

| Setting | Meaning |
| --- | --- |
| `ONDO_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | `BTC` or `ETH` |
| `MARGIN_USD` | the owner's own dollars behind the short, at least 50. At 1x it is also the position's size and the dollars of the coin bought |
| `MAX_LOSS_PCT` | 3 by default: the fall in what the duty holds altogether, fees and funding counted |
| `RUN_DAYS` | optional: close this many days after opening |
| `FUNDING_WARN_DAYS` | 14 by default: tell the owner once shorts have paid over this many days |
| `FUNDING_CLOSE_DAYS` | 28 by default: close once shorts have paid over this many days; 0 never closes for funding |
| `LANGUAGE` | `en`, `ko` or `zh`: every note's language, for good; the chat's when filed, else the owner's app language |

The owner hears these before agreeing: opening and closing cost about 1.3% of the position, most of
it Butler's fee on the two coin swaps, so it takes about six weeks of funding and rewards to earn
back and a shorter run loses money; Ondo can liquidate the short if the price doubles while the duty
is not running; the coin for BTC is cbBTC, a wrapped token that can trade away from BTC; funding can
turn against shorts; and Ondo's
rewards rules ban wash trading and "gaming", let Ondo withhold or claw back rewards, and can end at
any time.

## What it will not do

- **Run on the main wallet, or with cards.** It finishes at once with a note.
- **Promise funding or rewards.** The funding it shows is what Ondo reports for the position.
- **Bet on the price.** It never holds one side on purpose. The sides can differ by under $15.
- **Go long on Ondo.** Only a short is hedged by holding the coin.
- **Use leverage, top up or shrink.** A side that runs low ends the hedge.
- **Withdraw.** Deleting the duty does that.
- **Pick the market or the size.** Each is the owner's figure.
