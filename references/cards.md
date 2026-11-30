# Cards, records, fees and error codes

What each card shows, what is recorded, and what the helper's own answers mean.

## Approval Card Display

Every card is signed by the wallet the Ondo account belongs to, and the helper writes it
from the action itself, never from the chat. Two kinds:

- **One of Ondo's own messages** (`acp wallet sign-message`), shown whole:
  - its sign-in: *Sign in to app.ondoperps.xyz as Butler on Ethereum*;
  - making the wallet its account's withdrawal address: *app.ondoperps.xyz · Make this
    wallet your withdrawal address* (Request: *Add a withdrawal address*). Another address
    in the message is named in the title instead of "this wallet"; the helper never files one.
- **The approval of one action** (`acp wallet sign-typed-data`): a `VenueAction` for
  `ondoperps.xyz`. Butler titles it from the signed rows, in the owner's language, the
  venue first:

  | Action | Title | Signed rows |
  | --- | --- | --- |
  | Open | *ondoperps.xyz · LONG 0.5 NVDA @ 5x · limit 150 · SL 140* | Market, Side, Size, Leverage, Price, Stop loss, Take profit |
  | Close | *ondoperps.xyz · CLOSE 0.5 NVDA* (`· limit P` at a price) | Market, Size, Price |
  | Stops | *ondoperps.xyz · Set SL 140 on NVDA LONG*, or *Remove SL and TP on NVDA LONG* | Market, Side, Size, Stop loss, Take profit |
  | Cancel | *ondoperps.xyz · Cancel a NVDA order*, *Cancel 3 NVDA orders*, *Cancel all 5 orders* | Market, Order or Orders |
  | Batch | *ondoperps.xyz · 3 orders, about $1,150.00* | Orders, Total |
  | TWAP | *ondoperps.xyz · TWAP LONG 1.5 NVDA @ 3x over 30 min*, *Stop NVDA TWAP* | Market, Side, Size, Leverage, Minutes, Price limit, Reduce only |
  | Withdraw | *ondoperps.xyz · Withdraw 25 USDC to your wallet on Ethereum* | Amount, To, Network |

  Every card also signs a Reference (the key), an Order hash (of the exact action) and a
  Valid until, shown last. `confirm` rebuilds each signed row from the hashed action and
  does nothing if one differs.

  Below the rows, `reading` adds only what the signed rows do not say (what the position
  is worth, how it fills, Ondo's fee, what is at risk), and the card's *why* is the ask
  ("You asked to take 25 USDC out of Ondo Perps").

In a duty whose wallet signs by itself, the same signatures are made with no card.

## Activity Recording

Each card is recorded by Butler under its own key, with its outcome (`check`). What
happened at Ondo is in `fills`, `deposits` and `withdrawals`.

## Fee Collection

None is taken by this skill. Ondo's own fees are in every quote (`fee_usd`) and on every
order (`feeUsd`); a withdrawal's is `withdrawalFeeUsd`.

## Error Codes

The helper exits `1` with one line, `error: ...`, written to be said as it is. The ones
that decide what to do next:

| The line says | Means | Do |
| --- | --- | --- |
| `run \`login\`` | Ondo's session ran out and this action needs one | `login` (a card), then the same command again |
| `the owner's card was rejected` / `expired` / `failed` | nothing was signed | say so; start again only if they ask |
| `not the one this helper knows` | Ondo changed a message it asks to be signed | stop and say so |
| `Butler's vault could not be used` / `did not answer` | the vault would not or could not answer | stop and say so |
| `no vault to keep` / `must be redeployed` / `no \`node\` command` | this butler cannot keep Ondo's session | stop: the skill cannot run here |
| `its own wallet` | a duty was given another wallet as `--owner` | leave `--owner` out |
| `not this wallet's` / `nothing is waiting for approval` / `30 minutes old` | the approval does not cover this action | prepare it again: new key, new card |
| `Ondo refused it: <code> - ...` | Ondo's own refusal, its code first | `SKILL.md`'s table for the code |
| `cannot reach Ondo Perps` | no answer | nothing is known; read again later |
| `net_position_too_large` / `too_many_open_orders` / `trading_disabled` / `account_in_liquidation` | Ondo's limit or halt | give it as written and stop |
| `not the one this helper knows` | Ondo changed its sign-in | stop and say so |
