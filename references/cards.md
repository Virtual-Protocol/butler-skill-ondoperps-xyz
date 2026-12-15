# Cards, records, fees and error codes

What each card shows, what is recorded, and what the helper's own answers mean.

## Approval Card Display

Every card is signed by the wallet the Ondo account belongs to, and the helper writes it
from the action itself, never from the chat. Two kinds:

- **One of Ondo's own messages** (`acp wallet sign-message`), shown whole under Butler's
  title, which quotes the message's own line:
  - its sign-in: *app.ondoperps.xyz asks you to sign: …* with Ondo's sign-in line;
  - making the wallet its account's withdrawal address: *app.ondoperps.xyz asks you to sign:
    I authorize adding … as my withdrawal address*. The helper only ever names this wallet.
- **The approval of one action** (`acp wallet sign-typed-data`): a `VenueAction` for
  `ondoperps.xyz` whose signed `summary` titles the card: *ondoperps.xyz asks: {summary}*.
  The helper writes the summary in the owner's app language (`bevo-read me` → `locale`:
  English, Korean or Chinese, else English) from its own strings, never a model's, and builds
  it from the signed rows alone. Butler translates only "asks:", the labels and the warning.

  | Action | Summary (English) | Signed rows |
  | --- | --- | --- |
  | Open | *Open long 0.5 NVDA @ 5x · limit 150 · SL 140* | Market, Side, Size, Leverage, Price, Stop loss, Take profit |
  | Close | *Close 0.5 NVDA* (`· limit P` at a price) | Market, Size, Price |
  | Stops | *Set SL 140 on NVDA long*, or *Remove SL and TP on NVDA long* | Market, Side, Size, Stop loss, Take profit |
  | Cancel | *Cancel one NVDA order*, *Cancel 3 NVDA orders*, *Cancel all 5 orders* | Market, Order or Orders |
  | Batch | *3 orders, about $1,150.00* | Orders, Total |
  | TWAP | *TWAP long 1.5 NVDA @ 3x over 30 min*, *TWAP close …*, *Stop NVDA TWAP* | Market, Side, Size, Leverage, Minutes, Price limit, Reduce only |
  | Withdraw | *Withdraw 25 USDC to your wallet on Ethereum* | Amount, To, Network |

  In Korean the open reads *NVDA 0.5 롱 진입 · 5배 · 지정가 150 · 손절 140*, in Chinese
  *开多 0.5 NVDA · 5倍 · 限价 150 · 止损 140*. Past 80 characters the take profit, then the stop
  loss, then the limit drop off the summary; they stay in the signed rows.

  Every card also signs a Reference (the key), an Order hash (of the exact action) and a
  Valid until, shown last. `confirm` rebuilds each signed row, the summary included, from the
  hashed action and does nothing if one differs.

  Below the title, `reading` adds only what the signed rows do not say (what the position
  is worth, how it fills, Ondo's fee, what is at risk); the app shows it as *What this means ·
  From ondoperps.xyz*, not part of what is signed. The card's *why* is the ask ("You asked to
  take 25 USDC out of Ondo Perps"). Both come from the helper's `READING` strings in the owner's
  language, like the summary; only the errors the helper answers to Butler stay English.

In a duty whose wallet signs by itself, the same signatures are made with no card.

## Activity Recording

Each card is recorded by Butler under its own key, with its outcome (`check`). What
happened at Ondo is in `fills`, `deposits` and `withdrawals`.

## Fee Collection

Every order and stop the skill places carries Virtuals' Ondo builder code (`virtuals`), so the
fill is attributed to it. Only an order that opens or adds (`open`, `open-batch`) sets a fee
rate, which Ondo collects with its own fee and pays to Virtuals: 50 bps over the leverage, at
most 10 bps of the fill's value, to a tenth of a bp (10 bps up to 5x, 5 at 10x, 2.5 at 20x), as
the trading bot charges on Hyperliquid. A close or a stop set on an open position sends the code
with no rate, and pays no builder fee. A stop loss or take profit set with the open inherits
that order's builder code, rate included. A quote's `fee_usd` counts both fees. A TWAP carries
no code: Ondo takes none on one. Ondo's
fee on an order is `feeUsd`; a withdrawal's is `withdrawalFeeUsd`.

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

## Answers and what to do

| Answer | What to do |
| --- | --- |
| `tradeable: false` | Give the `reasons` as written. Never resize, re-lever or pick another market yourself. |
| `the market moved past the agreed price`, `the quote is stale` | Nothing was sent. Quote again and ask again. |
| `nothing filled` | Nobody traded inside the bound; nothing moved. Quote again; never widen `--slippage` without their yes. |
| `insufficient_margin`, `insufficient_funds` | Not enough available; read `account` and say so. |
| `account_not_allowed`, `forbidden`, `account_cannot_be_verified` | Ondo will not serve this account or place. Say so; never look for a way round. |
| `not this wallet's`, `nothing is waiting for approval`, `30 minutes old` | Nothing happened. Prepare it again, new key, new card. |
| `run \`login\`` | Ondo's sign-in lapsed: `login`, its card, then the same command again. |
| `Butler's vault`, `must be redeployed`, `its own wallet` | Stop and say so; nothing was done. |
| Helper `error: ...`, other codes | Give it as written; nothing was sent unless it says so (`references/cards.md`). |
