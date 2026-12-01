# Running this skill in a duty

A duty trades Ondo from its own wallet, with an Ondo account of its own, and runs the same
helper commands as a chat. Read this before filing one. One position opened and closed at a
target or stop is the `ondo-trade` template (`SKILL.md`, Duty usage), with no code to write;
everything below about the owner's yes and filing still applies to it. Anything else: write
the program the way the duty-code skill shows.

## Before filing: the owner's yes

A duty has nobody to ask, so everything `SKILL.md` asks for before an open is settled when
the duty is proposed, in the owner's own words:

- the market, long or short, the dollars of their own money and the leverage of each open;
- what opens a position and what closes it (a price, a time, a stop);
- the most the duty may hold at once, and the most it is funded with.

Butler does not choose any of these. Then say, before they agree:

- the duty's wallet gets its own Ondo account, opened in its name, which accepts Ondo's
  terms for them (`references/account-key.md`); Ondo is not for people in the U.S. or other
  places it prohibits;
- the duty signs its own Ondo steps from its own wallet, with no card each time;
- leverage in dollars, and that Ondo liquidates a position that moves far enough against
  it. The liquidation price is known only once a position is open: the duty reports it in
  its note after each fill, from that fill's answer.

Their yes to the duty, after hearing this, is the say-so for every open it makes inside
those rules. Anything outside them is not the duty's to do.

## Filing it

File the duty with its own new wallet (`"wallet": "new"`), its funding card (`fundUsdc`,
the owner's figure, USDC on Base) and `"autoExecute": true`. That is one owner card.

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
- It prints one JSON object on stdout. Exit `0`: done. Exit `1`: refused or unreachable,
  with one `error: ...` line on stderr: `bevo.fail()` with that line, then `continue`. Read
  the answer through the result the duty-code skill gives back; never parse text.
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
hourly duty's first tick can be an hour away. Keep each step's progress in
`bevo.state["setup"]`, so a restart picks up where it stopped. In order:

1. **The account.** `status`; on `action: open-account`, `login --accept-terms`. It opens the
   duty wallet's own account, makes the API key every action runs on, and makes the wallet
   its withdrawal address (`withdrawalAddress: "added"`). Go on only once `status` answers
   `action: ready`.
2. **Fund it.** The two commands of `SKILL.md` step 3: `deposit-plan` for the amount the owner
   set for Ondo, then the `acp trade` to that plan's `depositAddress` on chain 1 (Ethereum).
   Run from the duty's session, that send comes out of the duty's wallet. Save its key in
   `bevo.state` before sending, and send once: a retry reuses that key. If the wallet's USDC
   has not landed yet (the funding card's transfer is still on its way), the send is
   refused and nothing moves; send again under the same key later.
3. **Wait for the credit.** Only read: `deposits` until it shows the deposit, then `account`
   until `availableUsd` covers the first open's margin, about five minutes after the send.
   Never send again with a new key or a new amount; if it is unclear whether the first one
   landed, wait and read (`SKILL.md` step 10).

Mark the setup done in `bevo.state` only when step 3 is met. Whatever is not finished when
the program starts (the funding still on its way, a sign-in Ondo refused, the credit not in
yet) is finished at the top of each tick, and that tick trades nothing. Never wait for it
with `while True` or a sleep: the next tick is the wait.

The shape, with `setup()` called **once above the loop as well as in it**. Called only in the
loop, nothing happens until the first tick:

```python
import bevo

def setup():
    """True once steps 1-3 are done; each call carries on from bevo.state["setup"]."""
    ...

setup()                       # now: the moment the funding card is approved
for tick in bevo.ticks():
    if not setup():           # not done yet: this tick trades nothing
        continue
    ...                       # Each tick, below
```

## Each tick

0. Setup not done: carry it on from where it stopped (above), and trade nothing this tick.
1. `status`: anything but `action: ready` is handled first (sign-in, above).
2. `account`: `underLiquidation: true` or a `blocked` entry means open nothing; report it.
3. The owner's rule decides whether to act. To open: `quote` with their numbers, and go on
   only when it answers `tradeable: true`; otherwise note its `reasons` and wait for the
   next tick. Never resize, re-lever or switch market to make it fit.
4. `open` with that quote's fields unchanged, or `close`, each with the tick's slot in
   `--key` (`<duty>:<slot>:open`). A re-fire with the same key answers `replayed: true` and
   places nothing.
5. Note what happened from the answer: `outcome`, the size and price, and
   `position.liquidationPrice` after an open; `realizedPnlUsd` and `feeUsd` after a close.

After an unclear answer, ask Ondo with `order --key <that key>` before anything else;
never change the key to try again.

## Order of an errand

fund the wallet (the owner's card) → the program starts: sign in, deposit, wait for the
credit → the ticks trade → close → withdraw.

## Ending it

When the duty's job is done, in its own session and before it completes:

1. `cancel` for each market with a resting order.
2. `close` for each open position.
3. `account` for `withdrawableUsd` and `withdrawalFeeUsd`, then `withdraw` for what that
   leaves. It lands in the duty's wallet on Ethereum; read `withdrawals` until `complete`.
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
