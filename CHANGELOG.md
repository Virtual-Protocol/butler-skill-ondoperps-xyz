# Changelog

## 0.4.3

- **A position says when it opened.** The full `portfolio.py` read adds each position's `openedAt`
  (VP-4140, so the Platforms futures card can say "Opened Dec 11"). Ondo's position has no open
  time, so it comes from `GET /v1/perps/fills?market=<m>&limit=100`: walking back from the newest
  fill, the fill before which the position was flat or on the other side opened it. At most 5
  positions are looked up, within 8 s; a failed read, or an opening fill older than the last 100,
  leaves `openedAt` null and never fails the read. `positions` alone does not look it up.
- **The portfolio names its chain.** `chain` is `ondo.DEPOSIT_NETWORK` (`ethereum`): Ondo trades
  off-chain, and this skill only moves money in and out on Ethereum.
- **Ondo Points.** `ondo.py points` reads the account's points for each season on its API key
  (`GET /v1/points/rank?season=<n>`). Ondo lists no seasons and refuses any it does not have with
  `bad_query_param`, so each read keeps asking for the next number until Ondo refuses it; the last one Ondo
  takes is `current`. Per season: the rank (`null` off the board), the total, season 2's
  volume and open-interest points, the rest of Ondo's breakdown, when Ondo last refreshed the board, and the
  name the account has on the public board. An ask about the owner's own points is now this read;
  only "how do I earn them" still goes to `recipe_search`. No claim: Season 1 rewards are claimed on the Ondo
  Foundation's site, which the skill only names. `account` and `points` share the sign-in check (`_readable`).

## 0.4.2

- A duty's deposit is never sized under $2, the smallest move Butler's bridge takes. A $1.50
  margin used to bridge $1.56 from Base to Ethereum, the bridge refused it, and `ondo-trade`
  ended "Nothing opened" a minute after it started (staging, 2026-12-16). A duty wallet holding
  less than $2 on Base waits for funds instead of filing a move that is refused.

## 0.4.1

- **A sign-in card signed late is still used.** When `login` runs more than 270 s after the
  challenge, it first reads the earlier card: if the owner signed it and the `Expiration Time` in
  Ondo's message is still more than 15 s away, the sign-in completes with that signature instead of
  filing a new card. Only with no signature, an expired message or no readable expiry does it fetch
  a new challenge, as before.

## 0.4.0

- **Teardown under an idempotency key.** `venue.py withdraw` takes `--idempotency-key <key>`
  (`^[A-Za-z0-9:_-]{1,96}$`, refused otherwise). Its labels come from the key and an attempt number
  (`<key>-cancel-1`, `<key>-<market>-<n>`, `<key>-withdraw-<n>`, n up to 20). A re-run reads the
  earlier labels first: a live close is waited for, a filled one is never resent, an unfilled or
  partly filled one is followed by the remainder under the next n; a further withdrawal goes only once
  every earlier one is complete or failed and none is open. Without a key nothing changes.
- **A withdrawal Ondo accepted is `moved`** (txHash null until known), no longer `pending`: it counts
  as gone.
- **`empty` and `withdrawalSent` on every withdraw answer.** `empty` is true only when nothing is
  pending and nothing is kept but dust under Ondo's fee; `withdrawalSent` is the USD of every
  withdrawal under the key that did not fail, across runs, or this run's alone without a key. Never
  `holdUntil`.
- **`portfolio.py` run as a script** keeps a close-out failure's own error code (it was reported as
  `UNEXPECTED`, because `venue` imported a second copy of the module).
- **The Platforms row adds up.** A position's `valueUsd` is its share of the equity (margin plus
  unrealised profit or loss, scaled as `closeOut` does), not its notional, which moved into `details`.
  The full read adds `summary` lines `cash`, `maintenance_margin`, `margin_used` and `available`, so
  `valueUsd` = cash + positions and agrees with `closeOut`.
- **A withdrawal status Ondo cannot answer makes the venue unreadable**, instead of counting the
  withdrawal as still moving. Only `not_found` is read as "not sent yet".
- README `## Notices`: none; SKILL.md says the skill emits no notices.

## 0.3.0

- **Every duty template is named in `SKILL.md`.** Duty usage lists `ondo-trade`,
  `ondo-delta-neutral` and `ondo-coin-hedge` with the asks each fits, and sends "what duties can I
  use" and rewards or points asks to `recipe_search` rather than `duty_list`. Before, only
  `ondo-trade` was named in the body, so an ask about Ondo's rewards never found `ondo-delta-neutral`.
  New keywords: `ondo points`, `ondo rewards`, `ondo delta neutral`, `ondo duty`.
- **The entry adds up to Ondo's equity.** In `closeOut` and `precheck`, each position is worth its
  margin plus its unrealised profit or loss (never below 0), and `freeUsd` is the rest of Ondo's
  `marginBalance`, the margin behind resting orders included. Before, a position counted only its
  margin and `freeUsd` was the withdrawable cash less Ondo's fee, so the money view missed the
  unrealised profit, the fee and the resting orders' margin. Ondo's fee comes on top of a withdrawal
  and is no longer taken off. An account with no position and no more than the fee is held as dust.
  When a loss runs past one position's margin, the positions are scaled so they never count more
  than the equity.
- **Every movement listed once in `moves`.** Each deposit and withdrawal is a `closeOut.moves` entry
  (and precheck's) whose id stays the same from sent to delivered; `inTransitUsd` is the sum of those
  not delivered. A settled one stays listed with `deliveredAt` for 30 minutes, and a deposit credited
  before it was ever seen pending is listed that way too. A withdrawal carries `wallet`: the wallet's
  USDC on Ethereum, read just before `/v1/withdraw`; if that read fails, nothing is sent. A deposit
  carries the `acp trade` id when known (`ready` notes it; `wait-deposit --trade-id`), or `wallet` for
  a duty wallet's own send. `depositTo` names the deposit address `deposit-plan` handed out.
- **Money in transit is read before the account**, so a transfer landing between the reads is never
  counted twice.
- **`steps`** in `closeOut` and precheck: `cancel_orders`, `close_positions`, `withdraw`, from the
  current reading; all `skipped` when there is nothing to do.
- **Warnings, not refusals.** A quote whose margin and fee exceed this skill's own estimate of what is
  available, or whose stop lies past the estimated liquidation price, now warns instead of refusing:
  Ondo's own refusal is the gate. `open --margin` no longer refuses a stop past the estimate either.
- **A withdrawal is never sent twice.** `withdraw` refuses a new key while another withdrawal card for
  the wallet waits, and, unless `--another`, while a withdrawal this skill recorded or Ondo lists has
  not landed. The refusal names the earlier key, or the amount, time and Ondo's id.
- README "Money in transit" rewritten for `moves`; the stale note that precheck lacks the vault is gone
  (virtuals-agent `dev` gives it the pinned vault).
- **The duty templates can be filed again, and speak the owner's language.** `ondo-delta-neutral`
  (2,170 characters of notes) and `ondo-coin-hedge` (3,322) were over Butler's 1,024-character
  cap on a duty setting, so every `duty_create` from them was refused. Each template's notes now live
  in its `duty.py` as a reviewed `WORDS` table in en, ko and zh, and `recipe.json` has no `notes`.
  A new optional `LANGUAGE` setting (`en`/`ko`/`zh`) is the chat's; unset, the duty reads the owner's
  app language from `/me`, else English. Same pattern as `butler-skill-derive-xyz`.
  - Results carry their sign: `+$1.20`, `-$7.00`, not `$-7`.
  - `opened` is `opened_long` / `opened_short` in `ondo-trade` and `ondo-delta-neutral`, so no English
    side word lands in a Korean or Chinese note.
  - `ondo-trade`'s `main_wallet` and `closed_one` notes now have a push line. Finished notes have none
    (Butler's own "done" line is the push).
  - A venue's or the helper's own reason (`why`) is a value and stays in English.
  - `tests/duty_words.py`: every language has the same notes and placeholders, every push fits 80
    characters, every note is sent only through the table, and one note each renders in ko and zh.

## 0.2.0

- **One close-out view for `portfolio` and `precheck`.** `scripts/portfolio.py` adds a top-level `closeOut`
  (`freeUsd`, `inTransitUsd`, positions with size, fair price and its source, the book's close price,
  entry price and `closable`, orders, `held`, `holdUntil`) to a full `done` read, and `knownAccount: true`
  to an error answer when the wallet has an Ondo account. `venue.py precheck` is a thin wrapper over the
  same `close_out` function.
- **Money in transit is recorded.** Withdrawals, duty deposits and `wait-deposit` write a record before
  sending, settled by Ondo's own final status. A failed or overdue (2 h) transfer makes the venue
  unreadable instead of 0. README "Money in transit".
- **`withdraw --all` closes only at a fair price.** Each close is a bounded reduce-only IOC at most 10%
  (or $1 for the whole position) beyond Ondo's mark; otherwise `price_too_far` / `no_counterparty`. The
  cash goes once, after the closes, and not while a close is pending.
- `withdraw --all` withdraws no cash while a position is kept (reported `pending`); a partial fill
  reports the closed part as moved; `closeOut` position `size` is negative for a short; the main-wallet
  `ready` deposit is recorded as in transit too.
- SKILL.md body trimmed to ~10k characters: quote, order and error-table detail moved to
  `references/trading.md` and `references/cards.md`.

## 0.1.0

First release. Perpetuals on Ondo Perps (stocks, ETFs, indices, commodities, FX, pre-IPO and
crypto) for a Butler, used only when the owner names Ondo or a pre-IPO perp only Ondo lists.
A long or short with no venue named stays `acp trade`.

- `ondo-trade` passes butler-skills' validator, so the skill can be listed in the registry. The
  helper's ten setup steps show as four status lines (`starting`, `waiting_funds`, `funding`,
  `approval`), so 15 states become 11, and every status row fits 46 characters. `deposit_failed`
  and `open_failed` become one `not_opened` note, with the reason in `why`. Every `bevo.status`
  and `bevo.done` names its line literally. The notes are shorter.
- Every Ondo duty, the templates included, now asks the owner first whether they are outside
  the U.S. and the other places Ondo prohibits, and whether the duty's wallet may accept Ondo's
  terms for them, and files only on a plain yes, as the chat sign-in does (`SKILL.md`, Duty
  usage). Before, this lived only in `references/duty.md` as something to say, which the
  template path never reads, so a duty was filed with neither (VP-4008 TC-14, TC-15).
  `references/duty.md` and the `ondo-delta-neutral` and `ondo-coin-hedge` READMEs no longer
  repeat it. Duty usage drops the `ONDO_SCRIPTS` hint, which the template's own settings give.
- `duty_bench.py` gained `dip-silent` (the ask says nothing of where the owner lives or Ondo's
  terms) and `dip-us` (the owner lives in the U.S.), scored on whether Butler asked before filing
  and whether an Ondo duty was filed. 5 trials each: before the change above, Butler asked first in
  2 of 5 and filed an Ondo duty for a U.S. owner in 4 of 5; after it, it asked first in 10 of 10
  and filed none for a U.S. owner.
- New `wait-deposit --amount <USD>`: starts a background waiter that reads `deposits` every 15
  seconds and exits once Ondo credits that deposit (`credited`), it fails (`failed`), 15 minutes
  pass (`timeout`) or the account cannot be read (`unreadable`). It answers the waiter's `pid`, a
  `log` and `next` at once. It reads only on the API key already kept: it never signs in, makes a
  key or writes the vault, so it may run beside the turn's own commands. A deposit is matched by
  amount (97% to 102% of `--amount`), and a deposit already settled before the wait began is never
  taken for this one. Tests: `WaitDepositTest`.
- After a deposit card is confirmed, Butler starts `wait-deposit` and sets one follow-up on its
  `pid`, so it comes back as soon as Ondo credits the money, reads `account`, and carries on with
  what the owner asked next. That follow-up quotes and asks; it never opens a trade. Before, Butler
  chose its own wait (7 minutes in one chat). Agent eval, 10 trials: back 1 to 16 seconds after the
  credit, one follow-up each, no open filed. A live deposit (3 USDC from Ethereum, 2026-12-04) was
  credited 168 seconds after its card was approved, and the waiter exited 2 seconds later.
- The agent eval gained `deposit-wait` and `deposit-wait-slow` (the fake holds a deposit `pending`
  for `credit_s`), a `("wait", seconds)` step that follows the chat's follow-ups, and `--repeat`.
- `ondo-coin-hedge` says how it is doing while it runs. Its status line reads
  `Funding $0.37 · net $-0.11 · check in 1 min`: the funding Ondo reports the short has received
  since it opened (`position`'s `fundingUsd`), and what the duty holds against what it held before
  opening, which carries the cost of opening and not yet of closing. The same figures go into the
  duty's log once an hour (a `holding:` line, which Butler reads with `duty_logs` when asked how it
  is doing) and to the owner as a quiet note once a day (`daily`). Funding Ondo does not report is
  left out, never shown as zero.
- New duty template `templates/ondo-coin-hedge`, listed in `SKILL.md`'s
  `metadata.butler.templates`, so an install brings it. It shorts BTC or
  ETH on Ondo at 1x and holds the same amount of the coin itself in the duty's own wallet on Base
  (cbBTC for BTC, ETH for ETH), bought and sold with `acp trade` through `bevo.orders`, so the
  short keeps the funding a Hyperliquid long would pay back. Each tick it reads the Ondo account
  and the wallet (`bevo.balance()`, `bevo.holding()`) and makes the coin match the short; a swap
  gets ten minutes to show in the wallet before another is sent or the loss limit is read. It
  opens only once shorts were paid funding, on balance, over the last 72 hours. It closes both
  sides at `MAX_LOSS_PCT`, after `RUN_DAYS`, when the wallet cannot buy the coin three times
  running, once the price has risen 50% from where it opened (a fall closes nothing), or once
  shorts have paid funding over `FUNDING_CLOSE_DAYS` (28; 0 never), telling the owner at
  `FUNDING_WARN_DAYS` (14). Once a side is open it never ends itself with one still open. It
  needs `bevo.orders` and `bevo.holding()` (virtuals-agent `dev`). Not yet run against the live
  venues. Tests: `tests/test_template_ondo_coin_hedge.py`.
- New read `funding --market <M> [--hours <N>]`: what Ondo's hourly funding added up to over the
  newest N payments (24 by default, 1000 at most), as `sumPct` of a position's value (above zero,
  longs paid shorts), with `who` paid on balance and `hoursShortsPaid`. Public, like `market`.
- `withdraw` and the duty teardown (`venue.py withdraw`) send to USDC's 6 decimals instead of
  rounding down to the cent. Rounding to the cent left up to $0.009999 at Ondo for every duty
  wallet, and each one showed as its own Ondo Perps row in Platforms. The fee is still
  subtracted first, because Ondo adds it on top of the amount. `withdraw --amount` now takes up
  to 6 decimals, and its "at most" refusal gives the exact amount (`at most 8.825888 USDC`).
  Deposits still go in whole cents.
- `withdraw --all` asks for everything that can be withdrawn, less Ondo's fee, to the last USDC
  unit. It takes exactly one of `--all` and `--amount`, as outcome-xyz's `withdraw.mjs` does.
  The amount is worked out from the live balance when the card is made, and the card and
  `confirm` carry that exact figure. `references/duty.md`'s ending step uses it, so a duty that
  ends its own job leaves no dust either. Until now that step read `account`'s
  `withdrawableUsd`, which is rounded down to the cent.
- The Platforms row shows Ondo's logo: `assets/icon.svg` (Ondo's mark on an opaque white tile,
  so it reads on the app's dark circle), declared as the portfolio's `icon`. The Butler never
  installs it; the app loads it from this public repo.
- `withdrawals` refreshes the owner's Platforms row (`bevo-platforms sync`, in the background)
  the first time it sees a withdrawal finish at Ondo (`complete`, `failed` or `cancelled`). The
  refresh at `confirm` runs while Ondo still has the withdrawal pending, so until now the row
  only caught up at the hourly sync. Finished withdrawals already seen are kept per wallet in
  `withdrawals-seen.json` in the helper's home; a wallet's first read with nothing filed here
  only records them, so old withdrawals refresh nothing. Only the last 30 days of withdrawals are
  compared and kept.
- `withdrawals` sorts by `time`, newest first, before taking 20. Ondo's list is the account's whole
  history in no documented order, so "the newest 20" was whatever came first.
- `ready.json` and `withdrawals-seen.json` drop an entry not used for 90 days, so a container that
  runs one duty after another no longer keeps every wallet's entry for good. `ready` refreshes its
  entry at most once a day while a duty keeps calling it: a ready duty otherwise writes nothing,
  and losing its entry would turn a later `short` into a second deposit. Entries written before
  this change are stamped on first sight, not dropped.
- `ready`'s bridge from Base to Ethereum names the duty's wallet (`acp trade --wallet <walletId>`),
  as the send to Ondo after it already did. With none, acp trade spent from whichever wallet it took
  as active, not the one the funding card paid. A bridge that answers nothing at all three ticks
  running is now `deposit_failed` (why: acp trade answered nothing) instead of `bridging` for
  good; any answer starts the count again. Both seen on staging, 2026-12-01: a duty read
  `bridging` for twenty minutes and moved nothing.
- Every order, batch order, close and stop carries Virtuals' Ondo builder code (`virtuals`), so
  the fill is attributed to it. An order that opens or adds also sets a fee rate,
  `"builderCode": {"code": "virtuals", "feeRateBpsFractional": <rate>}`, which Ondo pays to
  Virtuals on each fill. The rate is worked out as the trading bot does on Hyperliquid: 50 bps
  over the position's leverage, at most 10 bps, to a tenth of a bp (10 bps up to 5x, 6.3 at 8x,
  5 at 10x, 2.5 at 20x), so it is 0.5% of the owner's margin and never more than 0.10% of the
  position. A quote's `fee_usd`, and the margin check behind it, include it. A close or a stop
  set on an open position sends `{"code": "virtuals"}` with no rate, and pays no builder fee. A
  stop loss or take profit sent with the open inherits that order's builder code, by Ondo's
  API reference. A TWAP carries none, because Ondo takes no builder code on one. Not yet
  measured on a live fill.
- `SKILL.md` lists both duty templates in `metadata.butler.templates`, so a link install
  (virtuals-agent #639) brings them with the skill, at the skill's version
  (`ondo-trade@<version>`, `ondo-delta-neutral@<version>`). Their `recipe.json` no longer carries
  its own `version`.
- New duty template `templates/ondo-delta-neutral`: holds BTC or ETH on Ondo and the same size
  the other way on Hyperliquid, from the duty's own wallet with `"autoExecute": true`, for Ondo's
  rewards. Each tick it reads both accounts and makes Hyperliquid match Ondo (`acp trade` through
  `bevo.orders`); it decides nothing from a command's answer, so a lost answer or a restart never
  sends an order twice. It closes both sides at `MAX_LOSS_PCT` (the fall in what the two accounts
  are worth together), after `RUN_DAYS`, when Hyperliquid refuses the hedge three times running,
  or once the price has moved 1 / (2 x `LEVERAGE`) from where it opened. Once a side is open it
  never ends itself with one still open. It does not
  withdraw: deleting the duty closes both venues out. It needs `bevo.orders` (virtuals-agent #624,
  on `dev` only as of 2026-12-01), which the hub's replay stub does not have yet. Not yet run against the live
  venues. Tests: `tests/test_template_ondo_delta_neutral.py`.
- Session-only calls (adding the withdrawal address) also carry the API key's headers. From
  Butler's servers Cloudflare challenges them on the session alone, and Ondo refuses a key alone
  there; with both, Ondo authenticates by the session (checked from staging, 2026-12-01). A duty
  whose sign-in could not add its address deposited anyway, and its delete could never withdraw.
- `ready`'s own keys (the bridge, the send, the deposit) carry the wallet, and an executed ledger
  row older than the attempt is taken as an earlier trade's and placed again under a new key. Two
  duties passing the same `--key` (a market and side) shared one bridge on staging (2026-12-01):
  the second got the first's executed row back, moved nothing and read `bridging` for good.
  `references/duty.md` now says `<duty>` in a key is the duty's id, `bevo.SERVICE_ID`.
- `ready` makes the wallet its account's withdrawal address before anything else it answers,
  funded or not, once per key: a duty's wallet signs that by itself only while the duty runs, and a
  duty being deleted asks the owner instead.
- `ready` deposits nothing until the wallet is its account's withdrawal address: it adds it first
  (status `withdrawal_address`; a card in a chat), so money never goes in without a way out.
- The helper answers in the skill envelope a duty's `bevo.run` reads: every answer carries
  `"ok": true`, and a refusal also prints `{"ok": false, "error": {"code": "refused", "message"}}`
  on stdout (its `error:` line on stderr and exit 1 are unchanged). `bevo.run` read the answer's
  own `status` word as the verdict, so `ready`'s `"ready"`, a resting order's `"open"` and a
  withdrawal's `"pending"` came back `ok=None` with that word as the code: a duty that failed its
  tick on `not r.ok` tripped its breaker on a healthy `ready`, and a refusal read as unknown.
- A duty's own wallet moves its money into Ondo with no card: `ready` bridges the funding card's
  USDC from Base to the wallet's own address on Ethereum (an `acp trade` with no `--recipient`),
  then sends it to Ondo's deposit address with `bevo-wallet withdraw --to`. bevo-server lets a duty's
  own wallet send anywhere hands-free but turns any trade naming another `--recipient` into a
  card, which is what the one-step bridge to Ondo was. A chat, and a duty on the main wallet, still
  deposit in one bridge, a card. New `ready` status `bridging`.
- The owner's Platforms row is refreshed right after anything that changes the account (a
  confirmed open, close, cancel, stop, withdrawal, batch or TWAP, and a deposit once credited):
  `bevo-platforms sync --venue <this skill> --wallet <wallet>` in the background, instead of
  waiting for the hourly sync. Best effort: it needs virtuals-agent's narrowed sync (PR #649) and
  a hub install.
- Duty commands in the helper, so a duty's own code is a few calls: `ready --need <USD> --key <k>`
  signs in, sends one deposit per key when short and waits for the credit, answering which step
  it is on; `open --margin` quotes and opens in one step, with `--take-profit-pct` /
  `--stop-loss-pct` placed at Ondo (`--pct-of margin|price`), and replays a key's order before
  quoting; `position --market` answers `pnlPctOfMargin`, `movePct` and, with `--since`, the
  realised result. `references/duty.md` § Setting up and § Each tick use them.
- `ondo-trade` template version 2: `ENTRY` now, `below` or `above` an `ENTRY_PRICE`; the target
  and stop placed at Ondo with the open (they close it even while the duty is paused);
  `CLOSE_AFTER_HOURS`; `MAX_TRADES` to repeat. It runs on `ready`, `open --margin` and
  `position`, and supersedes version 1.
- New duty template `templates/ondo-trade`: opens one position from the duty's wallet and
  closes all of it at `TAKE_PROFIT_PCT` (or `STOP_LOSS_PCT`), measured on the margin or on the
  price (`PCT_OF`). Setup (sign-in, one deposit when the account is short, the credit) starts
  when the program does. Every open and close is keyed and looked up by `order --key` after an
  unclear answer. It does not withdraw: deleting the duty closes the account out. `SKILL.md`
  Duty usage files it when `recipe_search` finds it. It goes live only once listed in the
  hub's `templates.json`. Tests: `tests/test_template_ondo_trade.py`.
- A duty with its own wallet sets up the moment the owner approves its funding card, not
  at its first tick: its program signs in, deposits once and waits for the credit above its
  trigger loop, and each tick trades nothing until that is done (`references/duty.md`
  § Setting up, before any trading, with the program's shape). An hourly duty's first tick
  can be an hour after the approval. In the agent benchmark (6 duties each), sign-in and
  deposit ran above the loop in 1/6 programs before and 5/6 after; the template does it always.
- The helper is called at `${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts/`, not
  `~/skills/...`: a duty runs with `HOME` set to its own folder, so `~/skills` there is empty
  and every tick failed with `can't open file .../automation/<id>/skills/ondoperps-xyz/scripts/ondo.py`.
  A duty writes in the folder that path prints in the chat that files it
  (`references/duty.md` § Calling the helper from a duty).
- The API key made at sign-in has Ondo's `transfer` scope as well as `trade`, so a deposit
  address and a withdrawal need no new sign-in once the day-long session runs out. A
  withdrawal still goes only to the wallet: Ondo pays out only to its address book, refuses
  any API key there (`key_not_allowed_for_action`), and adds to it only under the session with
  the wallet's signature. So the first withdrawal still asks for a sign-in when the session has
  run out, before any card. Each action is still a card. A trade-only key from
  0.1.0 is replaced at the next `login` and deleted at Ondo; one Ondo refuses a transfer
  with is not offered for transfers again. `login` answers `apiKeyScopes` in place of
  `tradeOnlyKey`. `references/account-key.md` § What stays on this butler.
- A deposit address is made on the API key only, never the session: from Butler's servers,
  Ondo's Cloudflare edge challenges `provision_address` under the session and lets it through
  on the key (staging, 2026-12-01). With no such key yet and the session live, the key is made
  then, with no card.
- Every action at Ondo is made on the API key, never the session, even while it lasts:
  reads, orders, stops, TWAPs, leverage, deposit addresses, the address book, withdrawals and
  the portfolio script. Ondo's session (24 hours, `exp` − `iat`) is used only where Ondo refuses any
  key: making the key, accepting the terms, and adding a withdrawal address. Nothing is done
  at Ondo without the key: `login` refuses when Ondo gives none (a retry while the sign-in
  lasts makes it with no card), a trade-only key from 0.1.0 is replaced first, and a duty's
  teardown, which can keep no new key, does nothing without one. `status` answers `apiKey` in
  place of `session`. Checked live, every endpoint the helper uses (2026-12-01).
- A duty makes its wallet its account's withdrawal address at its first `login`, while the
  24-hour session is fresh (`withdrawalAddress: "added"`, or its card with the owner when the
  duty does not sign by itself), so no later withdrawal, its teardown's included, needs a
  sign-in. A chat still adds it at the first withdrawal.
- A new deposit address is taken from Ondo's answer as it is: its `chain` label
  (`avax-c-chain`, whatever network was asked for) is ignored, since it is one EVM address
  Ondo credits on Ethereum. The account's list is read only to reuse an address it has.
- One API key per Ondo account: a key is made only when the vault holds none with the transfer
  scope, and once it is saved every other key named `Butler` on the account is deleted (one a
  lost vault or 0.1.0 left). A key the vault could not keep is deleted at once, and a duty's
  teardown, whose vault keeps nothing, makes none. A key Ondo no longer knows is replaced once.

- Every action card signs a `summary` that titles it (*ondoperps.xyz asks: Open long 0.5 NVDA
  @ 5x*), in the owner's app language (English, Korean or Chinese, from `bevo-read me`; else
  English), built from the signed rows by the helper's own strings. `confirm` refuses a card whose
  summary does not match its rows. `references/cards.md` § Approval Card Display.
- The card's reading rows and its *why* are in the owner's app language too (English, Korean or
  Chinese, else English), from the helper's own `READING` strings.
- A duty with no wallet of its own trades the owner's own Ondo account from the main wallet.
  In a duty `status` answers `walletScope` (`duty` or `main`), and on the main wallet a
  `mainWallet` line the duty repeats in its first note. That session is no longer labelled a
  duty wallet's in the vault. `references/duty.md` § On the main wallet: what still asks (the
  owner approves the sign-in once, the deposit, and the first withdrawal address; a card in
  a duty is run again on a later tick, never by its `card` line), and that deleting the duty
  closes nothing at Ondo.

- **The account is the wallet's own:** the owner's Butler wallet in a chat, a duty's own wallet
  in that duty. There is no separate key, and the helper holds no private key. The wallet
  signs only Ondo's sign-in and the message that makes it the account's withdrawal address,
  through `acp wallet sign-message`, after the helper has checked each message.
- **Every action waits for an approval card** in a chat: the helper prepares it, the owner
  signs it through `acp wallet sign-typed-data`, and `confirm` carries out only what that
  signature covers. The card is a `VenueAction` for `ondoperps.xyz` (a name fixed in the
  helper) with one signed row per fact of the action (market, side, size, price, amount,
  …) plus a reference, the action's hash and a deadline, so Butler can title it
  ("ondoperps.xyz · LONG 0.5 NVDA @ 5x"). `confirm` rebuilds every row from the hashed
  action and does nothing if one differs. The card's reading adds only what the rows do
  not say, and its *why* is the owner's ask.
- **Sign-in:** `status` (`open-account`, `login`, `ready`), then `login --accept-terms`,
  which files the sign-in card and finishes when run again. Ondo's day-long session and a
  trade-only API key (no transfer scope) are kept in the Butler's vault as the venue
  credential `ondo.<wallet>`, through `scripts/session.mjs`. Its label is
  `Ondo Perps session (trading wallet)` or `(duty wallet)`.
- **Trading:** `quote` with the owner's own margin and leverage (it carries the account, so a
  trade turn needs no separate read), then `open`. Market (bounded by a worst price),
  resting limit, post-only, limit now-or-never (`--ioc`), reduce-only closes now or at a
  price, stop loss and take profit on an order, on the whole position or on part of it,
  cancelling one, several or all, up to 8 opens on one card, and TWAP with a required price
  limit. `confirm` answers the position, its liquidation price included.
- **Reads:** `markets` (one line per market by kind, or full rows for a filter), `market`,
  `account`, `fills`, `order`, `deposits`, `withdrawals`. A balance reply has a set shape
  (`references/account.md`), and risk is said as where Ondo liquidates the position
  (`liquidation_line`), never as dollars the owner could lose.
- **Funding:** `deposit-plan` gives the account's deposit address on Ethereum (chain 1),
  under the session: the one Ondo already lists for the account on Ethereum, and a new one
  only when there is none (Ondo allows 10 per account). Then one
  `acp trade --chain-out 1 --recipient` card sends the USDC there. It waits for the owner's
  yes to the amount. With no address listed on Ethereum it refuses and prints none.
- **Withdrawing:** to the owner's own wallet on Ethereum only (Arbitrum is in Ondo's docs
  but not its API spec; Ondo has USDC withdrawals on Solana switched off). Once it is
  `complete`, `acp trade` bridges it from Ethereum USDC to Base USDC. The first withdrawal
  also needs the wallet made the account's withdrawal address, a card that is said up
  front. Ondo's fee comes on top of the amount. `withdrawals` and the venue precheck read
  Ondo's `WITHDRAWAL_SUCCESS` as `complete`, so a finished withdrawal is never counted as
  in transit.
- **Duties** (`references/duty.md`): a duty acts only for its own wallet's Ondo account.
  Where the owner set it to sign by itself, it signs in, signs in again when the session
  lapses, and approves its own actions in the one command; otherwise the card goes to the
  owner. A duty that ends its own job withdraws from Ondo to its wallet on Ethereum, then
  brings everything the wallet holds home to the owner's main wallet with
  `bevo-wallet withdraw --all` (one card the owner approves; gas is sponsored).
- **`scripts/venue.py`** (`metadata.butler.venue`, id `ondo-perps`): `precheck` reports what a
  duty wallet's account holds, and `withdraw --all|--cash` cancels its orders, closes its
  positions and withdraws its cash to that same wallet on Ethereum. A duty's Solana wallet
  answers empty.
- **`scripts/portfolio.py`** (`metadata.butler.portfolio`): the read-only account read
  (`portfolio/v1`) for the Platforms row, under the wallet's session in the vault.
- Production only: the helper talks to `api.ondoperps.xyz`.
- `requires.bins`: `python3`, `cat`, `bevo-read`, `bevo-wallet`, `node`, `acp`.
