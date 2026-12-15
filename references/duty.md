# Running this skill in a duty

A duty trades Ondo from its own wallet, with an Ondo account of its own, and runs the same
helper commands as a chat. Read this before filing one. One position opened and closed at a
target or stop (opened now or once a price is reached, up to N times, closed by a time too) is
the `ondo-trade` template (`SKILL.md`, Duty usage), with no code to write;
everything below about the owner's yes and filing still applies to it. BTC or ETH held here
and hedged the other way on Hyperliquid, for Ondo's rewards, is the `ondo-delta-neutral`
template, filed the same way. BTC or ETH shorted here with the coin itself held in the duty's
wallet, for the funding Ondo pays shorts and its rewards, is the `ondo-coin-hedge` template,
filed the same way. Anything else: write the program the way the duty-code skill shows.

## Before filing: the owner's yes

A duty has nobody to ask, so everything `SKILL.md` asks for before an open is settled when
the duty is proposed, in the owner's own words:

- the market, long or short, the dollars of their own money and the leverage of each open;
- what opens a position and what closes it (a price, a time, a stop);
- the most the duty may hold at once, and the most it is funded with.

Butler does not choose any of these. Then say, before they agree:

- the duty's wallet gets its own Ondo account, opened in its name: `SKILL.md` Duty usage's
  question, answered before it is filed;
- the duty signs its own Ondo steps from its own wallet, with no card each time;
- leverage in dollars, and that Ondo liquidates a position that moves far enough against
  it. The liquidation price is known only once a position is open: the duty reports it in
  its note after each fill, from that fill's answer.

Their yes to the duty, after hearing this, is the say-so for every open it makes inside
those rules. Anything outside them is not the duty's to do.

## Filing it

File the duty with its own new wallet (`"wallet": "new"`), its funding card (`fundUsdc`,
the owner's figure, USDC on Base) and `"autoExecute": true`. That is one owner card.

Set `LANGUAGE` to this chat's (`en`, `ko`, `zh`). Each template's notes are written and reviewed in
all three in its `duty.py`, so send no `noteTemplate`: Butler caps every duty setting at 1,024
characters, and the hedges' notes are longer than that in one language.

**Always send `"autoExecute": true` on the `duty_create` itself.** Without it every Ondo
step, the first sign-in included, waits on a card from the owner, and it cannot be turned
on later without one.

Size the funding card for the margin of every position the duty may hold at once, plus
about 2% for the bridge into Ondo and its fees, plus a little for the way back. Tell the
owner which card they will see before it is filed, and that the duty starts the moment they
approve it: it opens its Ondo account and moves the money in at once, and trades only once
that money is in Ondo, about five minutes later.

## On the main wallet

A duty filed with no wallet of its own signs as the owner's main wallet. Its Ondo account is
then **the owner's own**, the one chat trades in, not one of its own. Prefer its own wallet.
File it on the main wallet only when the owner asks for that, and tell them first:

- it trades their own Ondo account, next to anything they hold there from chat. It must
  close only what it opened: keep the markets and sizes it opened in `bevo.state`;
- money comes from and goes back to their main wallet, so there is no funding card and no
  wallet to bring home at the end. The deposit into Ondo is an on-chain send from the main
  wallet, which is always a card, autoExecute or not;
- deleting the duty closes nothing at Ondo: Butler closes a venue out only for a duty's own
  wallet. Its positions stay open in their account until the duty closes them (Ending it,
  steps 1-3) or the owner does.

`status` answers `walletScope: "main"` and a `mainWallet` line. On the first tick that
shows it, say in the duty's first note that it trades the owner's own Ondo account from
their main wallet.

What signs by itself (with `"autoExecute": true`, as below): `open`, `close`, `stops`,
`cancel` and `withdraw` are approved at once, as for a duty's own wallet. Ondo's sign-in
(`login`) is a message, and the main wallet's message is always the owner's card: tell them
when the duty is filed that they approve its sign-in once. After it, everything is done on Ondo's API key
with no new sign-in; an account with no key, or an old trade-only one, needs another once
the sign-in has run out. Without the key the duty does nothing at Ondo. The message that makes the wallet the withdrawal address is
a card too, filed with the duty's first sign-in (`login` answers `withdrawalAddress`). Each such answer is `needsApproval: true`, and its card is already with the
owner: never run its `card` line. Note it with `bevo.fail()`, and run the same command again
on a later tick: it finishes once they approve.

## Calling the helper from a duty

- Call every command by its bare name (`python3`, `acp`, `bevo-wallet`), never by an absolute
  path to a launcher: the duty's own launchers carry its session and wallet.
- The helper's own path is the one exception: write into the duty's code, in full, the
  folder `echo "${BEVO_SKILLS_DIR:-$HOME/skills}/ondoperps-xyz/scripts"` prints in the chat
  that files it. Never `~/skills/...` or `$HOME/skills/...` in the duty: a duty runs with
  `HOME` set to its own folder, where no skill is installed.
- Never pass `--owner`. The helper reads the duty's wallet from Butler's server; another
  wallet is refused (`its own wallet`).
- One command at a time, never two together. The helper paces itself at one request a
  second, so leave it a minute to answer.
- It prints one JSON object on stdout, which `r = bevo.run([...])` reads: `r.ok` is `True` for
  every answer it gives, whatever its `status` says. `status` is the answer's own word, not a
  verdict: `ready`'s step (`depositing`, `crediting`, ...), an order's `open`, a withdrawal's
  `pending`. Read it from `r.status` and the fields from `r.raw` (or `r.data`). Never fail a
  tick on `status`; only `r.ok is False` is a refusal (`r.message` says why, also the `error:
  ...` line on stderr, exit `1`): `bevo.fail()` with it, then `continue`. `r.ok is None` (no
  answer, a timeout) is unknown: look an order up by its key before anything is sent again.
- Figures are JSON numbers or `null`. Every figure the duty acts on comes from that tick's
  own reads, as in a chat.

## What signs by itself

In a duty filed with `"autoExecute": true`:

- `login --accept-terms` signs in at once and answers `done: true`. Run it once, in the
  setup before the trading loop (below), when `status` answers `action: open-account`. It makes the API key
  every action runs on; if Ondo gives none, `login` refuses and nothing is traded: run it
  again on a later tick. A duty with no key signs in again by itself to make one. The same
  `login` makes the duty's wallet its account's withdrawal address (`withdrawalAddress:
  "added"`), the one thing Ondo takes only on its 24-hour session, so no later withdrawal,
  the teardown's included, needs a sign-in.
- `open`, `close`, `stops`, `cancel` and `withdraw` are approved by the duty's wallet and
  carried out in the one command: the answer is the result (`done: true`), not a card.
  There is no `card`, `check` or `confirm` step.

If an answer carries `needsApproval: true` with `filed: true`, the duty was not filed to
sign by itself: the card is with the owner. Report it with `bevo.fail()` and stop; never
run `card`.

## Setting up, before any trading

A duty with its own wallet is filed paused, and its program starts the moment the owner
approves the funding card. The code above its trigger loop runs then, and that is where the
Ondo account is set up, not in the first tick: a timer fires on the clock's marks, so an
hourly duty's first tick can be an hour away.

One command does the whole setup, a step at a time, and is safe on every tick:

```sh
python3 <ONDO_SCRIPTS>/ondo.py ready --need <USD> --key <duty>:setup --accept-terms [--deposit <USD>]
```

`<duty>` in every key here is **the duty's own id**, `bevo.SERVICE_ID`, never a name made from the
market or side: Butler's ledger holds the owner's keys across all their duties, so two duties on
`ondo-nvda-long` would answer each other's orders. (`ready` adds the wallet to its own keys too.)

`--need` is what the next open needs free (its margin, plus a little for the fee); `--deposit`
is what to send in when the account is short (the owner's figure; the shortfall plus 3% if
left out). It signs the wallet in (opening its account, making the API key), makes the wallet
its account's withdrawal address **first, funded or not**, sends **one** deposit from the wallet
ever per `--key`, and then only reads until Ondo credits it. Ondo adds a withdrawal address only
on the wallet's own signature; the duty's wallet signs it by itself while the duty runs, but not
once the duty is being deleted (then it is the owner's card), so it is done at the start. From a duty's own wallet the deposit needs no card: it bridges the
funding card's USDC from Base to the wallet's own address on Ethereum, then sends it to Ondo's
deposit address (a send from a duty's own wallet runs hands-free; an `acp trade` naming another
`--recipient` always asks). On the main wallet it is one bridge straight to Ondo, a card. Never
deposit with your own `acp trade --recipient` in a duty; the one deposit command is `scripts/deposit.py`, which `ready` builds the same way. Its `status`:

| `status` | Do |
| --- | --- |
| `ready` | trade |
| `signing_in`, `withdrawal_address` (the wallet becoming its account's withdrawal address, before any deposit), `bridging` (the wallet's USDC moving to Ethereum), `depositing`, `crediting`, `waiting_funds` (the funding card's USDC not in the wallet yet), `deposit_card` | trade nothing this tick; the next tick carries on |
| `deposit_failed`, `short` (credited money still short after 90 minutes) | stop: note `why` and finish |

The shape, with `ready` called **once above the loop as well as in it**. Called only in the
loop, nothing happens until the first tick:

```python
import bevo

def set_up():
    """True once `ready` answers status: ready."""
    ...

set_up()                      # now: the moment the funding card is approved
for tick in bevo.ticks():
    if not set_up():          # not ready yet: this tick trades nothing
        continue
    ...                       # Each tick, below
```

## Each tick

1. `ready` answered `ready` (above).
2. The owner's rule decides whether to act, from this tick's reads: `market --market <M>`
   (`price`, public) and `position --market <M>` (`held`, `size`, `pnlPctOfMargin`: the result
   on the owner's own money, `movePct`: the price move in the position's favour).
3. To open, one command quotes and opens:

   ```sh
   python3 <ONDO_SCRIPTS>/ondo.py open --market <M> --side <SIDE> --margin <USD> --leverage <N> \
     [--take-profit-pct <P>] [--stop-loss-pct <P>] [--pct-of <BASIS>] --key <duty>:open:<n>
   ```

   `<SIDE>` is `long` or `short`; `<BASIS>` is `margin` or `price`. The target and stop are
   placed **at Ondo** with the open, as percents from the fill (`--pct-of margin`, the default: on the owner's money, so a 5% target at 2x is a 2.5% move).
   Ondo closes the position at them even while the duty is paused; the duty only notices
   `held: false`. An error ending `Nothing was sent` left the key unused: the same key next
   tick. Never resize, re-lever or switch market to make it fit.
4. To close on the duty's own rule (a time, a signal): `close --market <M> --key <duty>:close:<n>`.
5. Note what happened from the answer: the size and price, and `position.liquidationPrice`
   after an open. Once `held` turns false, `position --since <unix seconds of the open>`
   answers `realizedSince` (`realizedPnlUsd`, `feesUsd`) for the note.

A re-run with the same key answers `replayed: true` and places nothing. After an unclear
answer, ask Ondo with `order --key <that key>` before anything else; never change the key to
try again.

## Order of an errand

fund the wallet (the owner's card) → the program starts: sign in, deposit, wait for the
credit → the ticks trade → close → withdraw.

## Ending it

When the duty's job is done, in its own session and before it completes:

1. `cancel` for each market with a resting order.
2. `close` for each open position.
3. `withdraw --all`: everything withdrawable, to the last USDC unit, less Ondo's
   fee on top. It lands in the duty's wallet on Ethereum; read `withdrawals` until `complete`.
4. Bring everything the duty's wallet holds home to the owner's main wallet, in one card:
   `SKILL.md` step 8's `bevo-wallet withdraw --wallet <label> --all` line. `<label>` is this duty's wallet in `bevo-wallet list` (its `boundDutyId` is this
   duty; its `address` is the helper's `wallet`). Butler reads the wallet's balances fresh
   and moves every asset, the USDC Ondo paid out on Ethereum included, to the owner's own
   Butler wallet on the same chain. Gas is sponsored, so the wallet needs no ETH. It is a
   card the owner approves even in a duty filed with `autoExecute`: say so in the duty's
   note. Run it only after step 3's `complete`, or the USDC still on its way is left
   behind.

When the owner deletes a duty, Butler closes its Ondo account out by itself the same way
(`references/helper.md`): never run that yourself, and touch nothing in the account while
it is closing out. What reaches the duty's wallet goes back to the owner's main wallet
with the delete, so step 4 is only for a duty that ends its own job.

## Copy trading

A published duty that trades through this skill can be copied; the platform runs the copy commands
(`scripts/copytrade.py`, through `scripts/ondo.py`), never a chat: `references/copy.md`.
