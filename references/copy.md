# Copy trading on Ondo Perps

A published duty that trades through this skill can be copied. Nothing here is for a chat: the
platform runs these commands, never the owner's Butler on request. The contract is the venue
SOP's "Copy trading contract" and butler-skills `SKILL_STANDARD.md` § Optional: `copy`.

## What each side runs

| Who | Command | What it does |
| --- | --- | --- |
| A leader's duty | `ondo.py` trades, `ready` | A confirmed fill carries `copy: {schema, idempotencyKey}` and rings `bevo-copy doorbell`; `ready` says `bevo-copy ready` once per duty version, with at least $10 free at Ondo. Only in a leader's own duty run: never in a chat, a copy or the verifier, and silent on an image without `bevo-copy`. |
| A copy duty | `ondo.py copy-setup --idempotency-key <key> [--usd <amount>]` | Signs the copy's own wallet in to Ondo (accepting Ondo's terms), makes it the withdrawal address, moves its cash in (a bridge to its own address on Ethereum, then a send), and answers `ready` once Ondo credits it. One step per run; the key keeps the budget of its first run. `fatal: below_minimum` under $10, `fatal: deposit_failed` after three failed deposits. |
| A copy duty | `ondo.py copy --action <json> --idempotency-key <key>` | One IOC order, on the account's API key, with no card. Its client order id is `cp-` + the first 20 hex of sha256(key), so the verifier matches its fills to the action, and a rerun finds the order rather than send another. |
| The verifier | `ondo.py copy-watch [--cursor <c>]` | Read only, on the read-only key: equity, free margin, positions, fills since the cursor, flows (`depositedUsd`, `withdrawnUsd`, `transferredOutUsd`), and `account`. |
| The verifier | `ondo.py copy-grant [--resume <p>] [--signature <s>]` | The read-only key: see below. |
| A copy Stop | `venue.py withdraw --all --idempotency-key copyexit:<stopId>` | Cancels orders, closes each position and withdraws everything to the wallet once every position is closed, never twice under the key. Every order's client order id starts with the key's label (`<label>-<market>-<n>`), so the verifier knows it for the exit's. Answers `empty` and `withdrawalSent`. |

The copy commands live in `scripts/copytrade.py`; `ondo.py` hands them over, as the contract runs
every command through the entry script.

## Sizing and price

- **Open:** `cashFraction` × (free margin at Ondo + `book.cashUsd`), never more than is free at
  Ondo, at the leader's leverage for that market (carried in the fill's `instrument.leverage`),
  capped at Ondo's maximum. Priced no worse than 1% past the leader's fill price and 1% past
  Ondo's mid price. If the mid price has already moved past that, it skips `price_off_mark`.
- **Close:** `positionFraction` of what the copy holds on that market (all of it from 0.999),
  reduce-only, within 1% of the mid price. Each resend from the server (`retry` 1 to 5) widens it,
  up to 12%.
- **Leader's stops:** never placed on a copy. When a leader's stop-loss or take-profit fills, the
  fill is a close like any other and copies close too.
- Skip reasons: `expired`, `not_ready`, `unsupported`, `fraction_unknown`, `price_unknown`,
  `price_off_mark`, `nothing_held`, `opposite_held`, `below_minimum`, `venue_cash_short`,
  `not_filled`.

## What copy-watch reports

- A fill's key is `ondoperps-xyz:<accountId>:<orderId>` for an order's taker fills,
  `…:<orderId>:<fillId>` for each fill of a resting order, and `…:flip` for the open half of a
  fill through zero.
- An open carries `spendUsd` (its margin, cost ÷ leverage, plus its fee) and `venueCashBeforeUsd`
  (free margin before it, worked back from now). A close carries `positionFraction`, and
  `realisedUsd` is Ondo's `pnl` less the fill's fee.
- `forced: true` on an auto-deleveraging fill, and on a close with no client order id inside one
  of Ondo's liquidations.
- No price verdict: Ondo's fills carry no mark price, so no `offMark` or `adverseUsd`.

## The read-only key

Ondo's key scopes are `trade` and `transfer` only. A key made with no scopes reads balance,
positions, orders, fills, deposits, withdrawals and leverage, and is refused for orders, leverage
changes, withdrawals and making keys (probed live on 2026-12-15). `copy-grant` asks the leader's
duty wallet for one signature, Ondo's sign-in. On that session it makes the key, deletes the
earlier grant's key, and ends every session of the account. The duty signs in again by itself when
it next needs to, and trades on its own key until then. The key does not expire (`expiresAt: null`).

## Not covered yet

- Subaccounts and Spot transfers. `subaccounts` is always `{total: 1, readable: 1}`, and money
  moved to Ondo Spot or a subaccount is not counted in equity or in `transferredOutUsd`.
