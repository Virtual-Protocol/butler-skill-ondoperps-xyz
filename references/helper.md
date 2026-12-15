# The Ondo Perps helper

`scripts/ondo.py`, installed with this skill and run where it is. Stdlib only, and it
holds no private key: the wallet signs through Butler. `scripts/session.mjs` beside it
keeps Ondo's session in Butler's vault; the helper runs that script itself, never run it by hand (it
answers nothing). The helper prices a
trade from Ondo's live book, places and closes orders, and reads the account. A copy anywhere else in the workspace is an older
or edited one: never run it.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" markets --kind Stock
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" markets --search gold
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" market --market NVDA
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" status
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" account
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" quote --market NVDA --side long --margin 50 --leverage 5
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" quote --market XAU --side short --usd 500 --leverage 10 --stop-loss 4300
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" quote --market NVDA --side long --margin 50 --leverage 5 --limit 150
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" order --key <KEY>:open
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" fills --market NVDA --limit 20
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" deposits
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/ondo.py" withdrawals
```

The lines that move money or change anything at Ondo (`login`,
`deposit-plan`, `open`, `close`, `stops`, `cancel`, `withdraw`, `confirm`) are in
`SKILL.md`'s steps and are run only from there.

## Prepare, card, confirm

`open`, `close`, `stops`, `cancel` and `withdraw` change nothing at Ondo. Each makes every check, keeps the exact action under its `--key`, and answers:

| Field | Means |
| --- | --- |
| `needsApproval`, `done: false` | nothing has happened yet |
| `card` | the `acp wallet sign-typed-data` line that files the card; run it as it is |
| `check` | the `bevo-read request` line that reads the card's outcome |
| `confirm` | the line that carries it out, with the card's signature for `<SIGNATURE>` |
| `key` | the key all three use |
| `typedDataFile`, `readingFile`, `purpose` | what `card` sends: what the owner's wallet signs, the card's rows, its one line |
| `expiresInMinutes` | how long the approval is good for |

`confirm --key <KEY> --signature <SIGNATURE>` carries the kept action out and answers
`done: true` with its result. It refuses a signature that is not this wallet's over
that exact action, one older than 30 minutes, and a key with nothing waiting. An order
or withdrawal a key already placed is not sent twice (`replayed: true`).

It prints one JSON object on stdout. Exit `0`: done. Exit `1`: refused or unreachable,
with a one-line `error: ...` on stderr written for the owner. Exit `2`: the command line
was wrong.

The wallet in play is read from `bevo-wallet signer` (the owner's wallet in a chat, the duty's own in a duty); `--owner`
sets it instead. `quote` also answers `account` (equity, available, positions), and a
`confirm` of an open, close or stops answers the market's `position` as it now stands.
`--market` takes Ondo's name
(`NVDA-USD.P`) or just the ticker (`NVDA`, `xau`); a name Ondo does not list is refused
with the close matches.

## A card that is still waiting

`login`, and a `confirm` of the first withdrawal, can answer:

| Field | Means |
| --- | --- |
| `needsApproval: true`, `done: false` | the wallet has to sign one of Ondo's own messages; nothing has happened at Ondo |
| `card` | the `acp wallet sign-message` line that files the card; run it as it is, once |
| `check` | the `bevo-read request` line that reads the card's outcome |
| `approveWithinSeconds` | sign-in only: how long Ondo's message is still good |

Tell the owner, and after they approve run **the same command again**: it reads the
signature itself and finishes. Never pass it a signature, and never start a different
command to hurry it.

## In a duty

Filing one and what its program does each tick: `references/duty.md`. A duty runs the
same commands, with no `--owner`: the account is the duty's own wallet's.
Where the owner set the duty to sign by itself, nothing is a card: `login` signs in at
once, `open`, `close`, `stops`, `cancel` and `withdraw` answer `done: true` in the one
command, and a lapsed session is signed in again unasked. Where they did not, the same
commands answer `needsApproval: true` with `filed: true`: the card is already with the
owner, so do not run `card`; say so and stop.

When the owner deletes a duty, Butler itself runs `scripts/venue.py`
for the duty's wallet: `precheck` says what its Ondo account still holds, and
`withdraw --all` cancels its orders, closes each position at a bounded price (within 10% of Ondo's mark, or $1 over for the whole position; otherwise it is kept) and sends the cash
to that wallet on Ethereum, signing as the duty's wallet with no card. Never run it
yourself, and while a duty is closing out touch nothing in its Ondo account.

## Pace

Ondo allows one request a second. The helper waits between its own requests, across
every copy running on this butler, so `account` takes about 5 seconds and `quote` or
`open` about 8. That is normal: wait for the answer, and never start a second helper to
hurry the first.

## Commands

| Command | Does |
| --- | --- |
| `markets` | every perp Ondo lists, as one line each under `byKind` (Stock, ETF, Index, Commodity, Crypto, FX, Pre-IPO): ticker (name), max leverage, 24h change, and `NOT OPEN` or `underlying shut`. With `--kind` or `--search`, full rows instead: `market`, `name`, `kind`, `price`, `change24hPct`, `maxLeverage`, `open` (it takes new positions now) and `underlyingClosed` |
| `market` | one market: `bid`, `ask`, `indexPrice`, `maxLeverage`, `sizeStep`, `priceStep`, the fee rates, `funding` (`ratePct` each interval, `who` pays, `next`), 24-hour volume and open interest, and `notOpenBecause` when Ondo is not taking new positions there |
| `funding` | what funding added up to on one market over the newest `--hours` hourly payments (24 by default, up to 1000): `sumPct` of the position's value (above zero, longs paid shorts), `who` paid on balance, `hoursShortsPaid`, and `hours`, `from`, `to` for what it covers. Public, like `market` |
| `status` | `action`: `open-account` (this wallet has never signed in here), `login` (no API key, and the session ran out) or `ready`; with a `todo` whenever it is not `ready` |
| `login` | has the wallet sign Ondo's sign-in: a card in a chat (`needsApproval`; run again after the approval to finish), at once in a duty whose wallet signs by itself. The first time needs `--accept-terms` and accepts Ondo's terms |
| `account` | balance, positions and open orders (`references/account.md`) |
| `quote` | every check an open makes, placing nothing (below) |
| `open` | prepares an order: filled now inside `--worst-price`, resting at `--limit`, or `--limit --ioc` (now at that price or better, the rest cancelled). Confirmed, it sets the market's leverage and places it |
| `open --margin` | for a duty: quotes and opens in one step (`--usd` for a dollar size), with `--take-profit-pct` / `--stop-loss-pct` placed at Ondo (`--pct-of margin` or `price`). A key that already placed its order answers it, replayed, before anything is quoted |
| `ready` | for a duty: signs in, sends one deposit per `--key` when the account is short of `--need`, and waits for the credit; `status` says which step it is on (`references/duty.md`) |
| `position` | one market's position with `pnlPctOfMargin` and `movePct`; with `--since`, the fills since then as `realizedSince` |
| `close` | prepares a reduce-only order against the open position, all of it or `--size`: filled now within `--slippage` (0.5% unless given) of the price when it is confirmed, or resting at `--limit` |
| `confirm` | carries out what a key prepared, given the owner's signature from its card |
| `order` | one order by `--order-id` or by the `--key` it was placed with: `status`, `filledSize`, `avgFillPrice`, `feeUsd`, `realizedPnlUsd`; `found: false` when Ondo has none |
| `cancel` | prepares taking a resting order off the book (`--order-id`), several (`--order-ids`), or all of them (`--all`, optionally `--market`); an order already filled or cancelled comes back as it is, with a `note` and no card |
| `open-batch` | prepares up to 8 opens on one card from a JSON file (`references/trading.md`) |
| `twap` | prepares an order split into child orders over time, always with a `--price-limit` |
| `twap-status` | the running TWAP orders and the last 10 finished, or one by `--id`: `filledSize`, `avgPrice`, `status` |
| `twap-cancel` | prepares stopping a running TWAP; what has filled stays |
| `stops` | prepares setting or clearing the position's stop loss and take profit, on all of it or `--quantity` |
| `fills` | the newest fills, each with `what` (open long, close short, ...), `price`, `size`, `feeUsd`, `pnlUsd`, and a `summary` that covers only the fills returned |
| `deposit-plan` | the deposit address for this account, with `network`, `chainId` and `amountUsd` for the send |
| `deposits`, `withdrawals` | the newest 20 of each with their `status` |
| `wait-deposit --amount <USD> [--trade-id <id>]` | starts a background waiter for this deposit and answers its `pid`, `log` and `next` at once; the waiter only reads `deposits` (on the kept key, never signing in) and exits on `credited`, `failed`, `timeout` (`--timeout`, 900s) or `unreadable` |
| `withdraw` | prepares sending USDC (`--amount` to 6 decimals, or `--all` for all the free cash less the fee; positions stay open, unlike the teardown's `venue.py withdraw --all`) from the Ondo account to the owner's wallet; confirmed, it reads the wallet's USDC on Ethereum (a failed read sends nothing), adds that wallet to Ondo's address book the first time and files the withdrawal. Refused while another withdrawal card waits, or (unless `--another`) while an earlier withdrawal has not landed |

## The quote, field by field

| Field | Means |
| --- | --- |
| `market`, `side` | passed to `open` as they are |
| `size` | units of the asset, rounded down to the market's step; passed to `--size` |
| `price` | a market order: the average price the book fills that size at right now. A limit order: the limit |
| `worst_price` | a market order only: the furthest price a fill may reach, `slippage_pct` past the best price; passed to `--worst-price`. The order fills at this or better, or not at all |
| `limit_price` | a limit order only; passed to `--limit` |
| `position_usd` | `size` times `price`: what the position is worth |
| `margin_usd` | the owner's own money held behind it: `position_usd` over `leverage` |
| `fee_usd` | the fee to open it: Ondo's rate plus the builder fee (0.5% of `margin_usd`, at most 0.10% of `position_usd`). Closing pays Ondo's rate alone, unless a stop set with the open closes it |
| `funding` | the payment between longs and shorts each interval: `who` pays now, and `ratePct` of the position |
| `available_usd` | what the account can put behind a new position now |
| `liquidation_price_est`, `move_to_liquidation_pct` | where this position alone would be liquidated, given the whole balance. `null` when other positions are open (it cannot be worked out here) or when the balance covers it entirely. An estimate: once open, `account` gives Ondo's own figure |
| `liquidation_line` | the sentence to say first, word for word: where Ondo liquidates it, or why that is not known yet. Never turn it into a dollar loss |
| `stop_loss`, `loss_at_stop_usd` | the stop as Ondo will take it, and the loss if it closes exactly there, fees counted. A fast market can do worse |
| `take_profit`, `gain_at_target_usd` | the same for a target |
| `tradeable`, `reasons` | whether `open` would be allowed, and why not. **Never place a quote that is not `tradeable`** |
| `warnings` | things to say either way; never soften them |

`--margin` is the owner's money in the trade and the position is that times the
leverage; `--usd` is the position's size and the margin is that over the leverage. Give
exactly one. `--slippage` changes how far a market order may reach (0.5% by default, at
most 5): pass it only when the owner agreed to a wider or tighter bound.

## What it keeps, and where

| File | Holds |
| --- | --- |
| Butler's vault, item `ondo.<wallet>` | Ondo's API key, which every action runs on, and its current session, one item per wallet. Nothing of it is on disk; **never look for it or print it** |
| `~/.ondo-perps/login-pending.json`, `address-pending.json` | a sign-in or withdrawal-address card still waiting for the owner |
| `~/.ondo-perps/markets.json` | Ondo's market list, for ten minutes |
| `~/.ondo-perps/pending-<key>.json` | an action waiting for its card |
| `typedDataFile`, `readingFile` (`/tmp/ondo-<id>-*.json`) | one card's typed data and reading; use the paths the command printed |
| `~/.ondo-perps/.lock`, `.rate` | one writer at a time, and the pace |
