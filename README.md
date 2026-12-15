# ondoperps-xyz

The `ondoperps-xyz` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
leveraged longs and shorts on [Ondo Perps](https://docs.ondoperps.xyz) (stocks, ETFs,
indices, commodities, FX, pre-IPO and crypto perpetuals), with funding, stops, closing
and withdrawing. This README is for the people maintaining the repo. A butler receives
`SKILL.md`, `references/**/*.md`, `scripts/**/*.py` and `scripts/**/*.mjs`.

- **Version:** 0.1.0 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `ondoperps-xyz`. Not listed in the hub's `skills.json` yet.

## Where things live

Unlike `options-trading`, which files every venue action through a venue rail on
Butler's server, this skill talks to Ondo's API itself. **Butler's server holds no Ondo
code.** Every Ondo detail (the login, quotes, orders, stops, the account read,
withdrawals) is `scripts/ondo.py` against `api.ondoperps.xyz`. The rails it uses are
generic:

| Rail | Used for |
| --- | --- |
| `bevo-read assets`, `request` | their USDC per chain, a card's outcome |
| `acp trade` | the deposit (`--chain-out 1 --recipient <Ondo deposit address>`, Ethereum: one bridge, delivered there), and home to Base after a withdrawal |
| `acp wallet sign-typed-data` | the owner's approval card for every order, stop, cancel and withdrawal |
| `acp wallet sign-message` | the wallet's signature on Ondo's sign-in and address-book messages (not shipped yet; below) |
| `bevo-wallet signer`, `bevo-wallet sign-typed-data` | which wallet signs here; a duty's own approval of an action |
| The Butler's vault (`BEVO_SIGNER`'s `getSecret` / `updateSecret`) | Ondo's session and trade-only key: one venue credential per wallet, `ondo.<wallet>` |

## The account is the wallet's own

Ondo signs a wallet in with ERC-4361, a `personal_sign` message, and the account belongs
to whichever wallet signed. This skill has that be **the wallet in play**: the owner's
Butler wallet in a chat, a duty's own wallet in that duty, read from `bevo-wallet signer`.
There is no separate account key.

The wallet signs through `acp wallet sign-message`, and only two messages, each checked
by the helper first: Ondo's sign-in for that wallet on Ondo's own host, and an
address-book message naming that wallet and no other. In a chat the helper prints the
`card` line and reads the card's outcome on the next run (`bevo-read request`). In a duty
it runs the command itself with `--auto-execute`, so a duty the owner set to sign by
itself signs at once and any other duty's card goes to the owner.

**This depends on work that is not shipped.** `acp wallet sign-message` is not in a
released Butler yet: the container command and the change to Butler's server behind it
are open pull requests, and the server side is behind a switch that is off by default.
The skill is written against that command (`--message`, `--purpose`,
`--idempotency-key`, `--auto-execute`, at most 1024 characters). Which messages Butler's server agrees to sign is the server's business; the
skill assumes nothing about it and reports whatever refusal comes back.

Also unconfirmed: the real wording of Ondo's withdrawal-address message (nothing has run
behind a login). `acp` is on a duty's launchers; the approval's typed data still goes
through `bevo-wallet sign-typed-data` in a duty. The approval's fixed `verifyingContract`
(`APPROVAL_ADDRESS`, which names the skill, not a contract) passes the two checks Butler's
sign card makes, a non-zero address that is none of the owner's own accounts; it has been
filed and signed against a local copy of Butler's server, not a deployed one.

### What stays in the vault

Ondo's session (about a day) and, when Ondo grants one at the first sign-in, an Ondo API
key scoped to `trade` only, in the venue credential `ondo.<wallet>` (virtuals-agent
`docs/skills-contract.md`, "The vault"), one item per wallet:

```json
{"session": {"token": "<hidden>", "expirationSecs": 0, "accountId": "42", "termsAccepted": true,
             "apiKey": {"keyId": "...", "secret": "<hidden>"}}}
```

The item's label, which
lists show, is `Ondo Perps session (trading wallet)` or `(duty wallet)`: it never carries
an address or an account number.
`scripts/session.mjs` is the only code that touches the item, through
the container's own module (`BEVO_SIGNER`'s `getSecret` / `updateSecret`), with no
dependencies. `ondo.py` runs it and it answers on a descriptor `ondo.py` opens, never on
stdout, so the model cannot print a session by running it. A vault not yet restored from
the owner's phone reads as no session, which costs one sign-in.

| If this leaks | It can |
| --- | --- |
| The session (a day at most) | trade, and withdraw only to addresses already in the address book - the wallet itself |
| The trade-only key (until revoked) | trade; never withdraw |
| Neither | add a withdrawal address, or sign in again: both need the wallet's signature, which is Butler's server's to give |

That is within what the vault contract accepts for a venue credential read inside the
container ("can only trade"), bar the session's day of withdrawals to the wallet itself.

### Duties

A duty has its own wallet and so its own Ondo account, funded from and withdrawn to that
wallet. The helper refuses nothing in a duty: the server decides, by whether the owner
set that duty to sign by itself.

**Deleting a duty** closes its Ondo account out through `metadata.butler.venue`
(`scripts/venue.py`, virtuals-agent `docs/skills-contract.md`):

- `precheck` prints what `portfolio.py` carries as `closeOut`, from one function (`close_out` in
  `scripts/venue.py`): the account's positions and orders, its cash, every deposit and
  withdrawal still on its way as `moves`, Ondo's deposit address as `depositTo`, and the
  `steps` `withdraw --all` still has to run. The entry adds up to Ondo's equity
  (`marginBalance`): each position is its margin plus its unrealised profit or loss (never
  below 0), and `freeUsd` is the rest, the margin behind resting orders included. Ondo's
  withdrawal fee comes on top of a withdrawal, so it is not taken off. An account with no
  position and no more than that fee is a `held` row, which never blocks a delete. A wallet
  with no session in the vault is empty; an account that cannot be read is unreadable, never
  empty.
- `withdraw --all` cancels every order, closes every position the book can take within 10% of
  Ondo's mark price or at most $1 over it for the whole position, and withdraws the cash once, after
  the closes, to the duty's own wallet on Ethereum, the only address it ever names. Each close is a
  reduce-only IOC limit at the worst price that rule allows, so a book that moves cannot fill it worse;
  Ondo supports the limit, so no extra book check is needed. A position the rule does not close is
  `kept` as `price_too_far`, or `no_counterparty` when that side of the book is empty or too thin for
  the whole size; the next pass tries again. While any position is kept or a close is pending,
  `--all` withdraws no cash (Ondo is cross margin, so pulling margin would endanger the open position):
  the cash is reported `pending`, "cash comes out once every position is closed", and the next pass
  sends it once everything is closed. A market whose reduce-only IOC Ondo refuses is never closed at
  market by the teardown, since that could fill outside the bound: it stays `close_failed` until it
  settles or the owner closes it, in a chat with `ondo.py close` (an approval card, filled at the market
  within its slippage). A partial fill reports the closed part as moved and the rest as kept. It signs as the duty's
  wallet through `acp wallet sign-message --auto-execute` (Ondo's sign-in when the session has run out,
  and the withdrawal address the first time), and runs only for the wallet the Butler
  pinned (`BEVO_SIGNER_ADDRESS`). The pinned vault takes no writes, so a session renewed
  there lives for that run only.
- The cash is `pending` until Ondo pays out; the next precheck shows it in transit and
  the delete waits for it.

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit, chat (USDC on Ethereum to the account's deposit address) | `ondo.py ready`: `acp trade --token-in usdc ... --recipient <deposit address>`, then `wait-deposit`; a chat sends it, a duty's own run never does | minutes, once the network confirms | Ondo's `deposits` list marks a row of about the amount `confirmed`; an `in` move with the `acp trade` id when known |
| Deposit, duty wallet (the wallet's own USDC on Ethereum to the deposit address) | `ondo.py ready --deposit`: `bevo-wallet withdraw --token usdc --to <deposit address>`, run by a duty's own run (`ondo-trade`, `ondo-delta-neutral`) | minutes, once the network confirms | Ondo's `deposits` list marks a row of about the amount `confirmed`; an `in` move with the wallet's USDC on Ethereum before the send |
| Bridge, duty wallet (USDC from Base to the wallet's own address on Ethereum, ahead of the deposit) | `ondo.py ready --deposit`: `acp trade --chain-in 8453 --chain-out 1 --wallet <id>`, run by a duty's own run | minutes | the same key's `bevo.settled` answer (`_ledger_fate`) and the wallet's USDC on Ethereum; no Ondo row exists for it |
| Withdrawal (`withdraw`, to the wallet on Ethereum) | `ondo.py withdraw` (`/v1/withdraw`) after the owner's confirm in chat; `venue.py withdraw` for a duty's teardown, which signs hands-free | minutes | Ondo's withdrawal status for the id it was filed under (`complete`); an `out` move with the wallet's USDC on Ethereum read just before the send |
| Hyperliquid funding (`ondo-delta-neutral` only: USDC from Base to Hyperliquid) | `acp trade --token-in usdc --chain-out <Hyperliquid>`, placed by the duty's own run under the ref `fund` | minutes | the duty reads `acp trade hl-status` until the margin shows; the skill keeps no record |

The skill writes a record (`$ONDO_PERPS_HOME`, default `~/.ondo-perps/in-transit.json`) before it
sends a withdrawal, a deposit from a duty's wallet, or starts `wait-deposit`, so a chat and a teardown
share it. A rejected send, or a `wait-deposit` that times out with nothing seen, drops its record. A
deposit record is settled by one credited row within 3% of its amount, a row proving one record only. A
withdrawal record is settled by Ondo's final status; if Ondo has never heard of its key after 15
minutes it never left. Anything in Ondo's own lists that is not final and has no record counts too
(the last resort when a record is lost). A record Ondo marks failed, or still open after 2 hours, makes
the venue unreadable, with the amount and when it left in the reason; an error answer then carries
`knownAccount: true`. Money in transit is read before the account, so a transfer landing between the
two reads is never counted twice.

Every unfinished deposit or withdrawal is one entry in `closeOut.moves` (and precheck's `moves`), with
an id that stays the same from sent to delivered. `inTransitUsd` is the sum of the moves not yet
delivered. A settled record stays listed with `deliveredAt` (when the skill first saw it final) for 30
minutes, then drops out; a deposit Ondo credited before the skill ever saw it pending is listed the
same way. An `out` move carries `wallet`: the wallet's USDC on Ethereum, read just before
`/v1/withdraw`. If that read fails, nothing is sent and the same command can be run again. It carries
no `maxFeeUsd`, since Ondo's fee comes on top and the whole amount lands. An `in` move carries the
`acp trade` id when one is known (`ready` notes it, `wait-deposit --trade-id` takes it), or `wallet`
for a duty wallet's own send. `depositTo` is the deposit address `deposit-plan` handed out
(`~/.ondo-perps/deposit-to.json`). `holdUntil` is always null: Ondo publishes no date until which cash
is held.

**A withdrawal is never sent twice.** `withdraw` refuses a new key while another withdrawal card for
the wallet is still waiting (that one is finished with its own `confirm`, or lapses in 30 minutes), and,
unless `--another` is given, while a withdrawal this skill recorded or Ondo lists is not final yet. The
refusal names the earlier key, or the amount, time and Ondo's id. `--another` is only for the owner's
own ask after hearing this.

**Teardown under a key.** `venue.py withdraw` takes `--idempotency-key <key>` (1 to 96 letters, digits,
`:`, `_` or `-`; anything else is refused). Under a key every label comes from it and an attempt number
`n` from 1 to 20: the cancel `<key>-cancel-1`, each close `<key>-<market>-<n>` (its Ondo
`clientOrderId`) and each withdrawal `<key>-withdraw-<n>` (its `customer_withdrawal_id`); a label too
long for Ondo's 64 characters uses the first 24 hex digits of the key's SHA-256 in place of the key. A
copy Stop retries with the same key until the venue is empty, so a run reads what the earlier labels did
before sending anything. A close still live at Ondo is waited for (`kept`, `close_failed`); one that
ended unfilled or partly filled while the position is still held is followed by the remainder under the
next `n`; a position that is gone is never closed again. A further withdrawal is filed only when every
earlier one under the key is complete or failed and Ondo lists no withdrawal still open; otherwise the
cash is `pending` until it lands. After 20 attempts the run stops and keeps what is left. Without a key
the labels are `teardown-<unix seconds>-...`, as before. A withdrawal Ondo accepted is `moved` (its
`txHash` null until Ondo gives one): it counts as gone. Every answer carries `empty` (true only when
nothing is `pending` and nothing is `kept` but dust under Ondo's fee, which stays a `below_minimum` row)
and `withdrawalSent`: under a key, the USD of every withdrawal filed under it that did not fail, from the
record above or else Ondo's status and list, plus this run's; without one, what this run sent. It never
carries `holdUntil`.

**Open question for a working teardown:** once a duty stops, nothing can save a renewed session (the
pinned vault is read-only). After Ondo's session runs out, about a day, `precheck` reads on the
trade-only key. Whether that key may read `/v1/account` and the deposit and withdrawal lists is not
known; if not, the venue turns unreadable until the owner chooses Delete anyway. (virtuals-agent `dev`
now gives `precheck` the pinned vault, read-only, as `withdraw` gets it.)

`metadata.butler.portfolio` is built: `scripts/portfolio.py`, the
read-only script behind the Platforms row (`references/account.md`,
"The Platforms row"). The sync gives it the vault, so it reads under the wallet's session,
or the trade-only key once the session has run out. A wallet with no session in this
vault answers `not_used`, which is also what a butler that lost its vault says about an
account that still holds money: Ondo has no read by address to tell the two apart.

### The per-order approval is still the helper's

Ondo takes orders under the session, with no signature of their own, so there is
nothing to sign per order: the gate is the helper's own. `open`, `close`, `stops`, `cancel` and
`withdraw` each only prepare an action and print EIP-712 typed data;
`acp wallet sign-typed-data` puts it on an approval card with a plain reading
(`Opens: long 1.62 NVDA-USD.P`, `Fills: now at 154.79 or better, or not at all`), and
`confirm` runs the kept action only if the signature recovers to the owner wallet over
exactly those fields and is under 30 minutes old. The digest is checked against viem's
`hashTypedData`.

That gate stops a model that misreads the chat. It does not stop something that can run
code in the container and read the session: that can trade directly (though not
withdraw anywhere but the owner's wallet). A close also waits for its card, so a
position cannot be shut while the owner is away from the app.

### Running it with no Butler

`tests/dev-signer.mjs` stands in for the container's `BEVO_SIGNER`
module with a vault in a local file (`tests/` is not published):

```sh
export BEVO_SIGNER="$PWD/tests/dev-signer.mjs"
export DEV_SIGNER_VAULT="$PWD/tests/.vault.json"
```

`DEV_VAULT_PENDING=1` makes it answer as a vault not yet restored. `ONDO_PERPS_SIGNER`
overrides `BEVO_SIGNER` for `session.mjs` where the container sets its own (the eval rig).
The wallet's own signatures still need a Butler (`bevo-wallet`, `acp`); `test_ondo.py`
fakes those.

## Notices

None. Every Ondo event a notice could carry (a fill, a stop, a liquidation, a withdrawal landing) is
either the answer to the owner's own ask or read by the duty that placed the position, so
`portfolio.py` emits no `notices`.

## What has and has not been run against Ondo

Checked live against production on 2026-11-19:

- Public reads: `/v1/markets`, `/v1/perps/contracts`, `/v1/perps/depth`,
  `/v1/perps/mark_prices`, `/status`. `markets`, `market` and the pricing half of
  `quote` ran end to end.
- The shape of the login challenge (`get_challenge` for a burn address). Its first
  line names `app.ondoperps.xyz`, not the API host that the OpenAPI example shows; the
  helper checks for the real one.
- USDC's networks in `tokenConfig` are `arbitrum` and `ethereum`. The OpenAPI enum for
  `provision_address` and `withdraw` still says `avalanche | ethereum | solana`; the
  helper trusts `tokenConfig`.

Run for real, signing through a real `acp wallet sign-message` card on a local Butler
server (2026-11-27 and 2026-11-30) and from a staging butler (2026-11-30):

- `login`: Ondo's challenge, the card, the `0x`-prefixed signature accepted by
  `complete_challenge`, the trade-only key created, and a new account opened from a
  staging butler with no invite code.
- `status`, `account`, `portfolio.py`, `venue.py precheck`, `deposits`, `quote`, and an
  order's approval card. `confirm` reached Ondo and was refused only for `insufficient_margin`.
- The API key's HMAC: `GET /v1/account` signed with the trade-only key answered. The same
  key on `provision_address` answers `key_doesnt_have_scope` (no transfer scope).
- `deposit-plan`: each `provision_address` call makes a new address, and Ondo caps an
  account at 10 (`deposit_address_limit_reached`, 2026-11-30). Its answer labels the address
  `chain: avax-c-chain` whatever `network` was asked for, but
  `POST /v1/wallet/deposit_address/list` files the same address under `ethereum`, `arbitrum`
  and `avalanche` alike. So the helper lists first and reuses the account's `ethereum` row,
  provisions only when there is none, and trusts the list, not the label. A real deposit
  confirmed it (2026-11-30): 2.97 USDC sent on Ethereum to the listed address showed in
  `deposits` within a minute, counted 14 confirmations in about 3 minutes, and was then
  available; `venue.py precheck` showed it as `inTransitUsd` meanwhile. From staging's AWS servers, Cloudflare answers
  `provision_address` with a challenge page (403 HTML) before Ondo sees it. Without auth,
  the same challenge is on `withdraw` and both `address_book` challenge calls. Both points are
  with Ondo.
- `withdraw` on Ethereum, end to end (2026-11-30, andrew4): the `VenueAction` card, then
  the withdrawal-address card (Ondo's message reads `I authorize adding <address> as my
  withdrawal address`, sign-in shaped), then `POST /v1/withdraw`. $1 USDC reached the wallet
  on Ethereum about 40 seconds later; Ondo took its $1 fee from the balance on top. Ondo's
  list says `WITHDRAWAL_PENDING`, then `WITHDRAWAL_SUCCESS` (the helper says `pending`,
  `complete`). `get_withdrawal_status` for an unknown id errors (`withdrawal_not_found`).
- `withdraw` on Solana is refused: `withdrawal_network_disabled`, "withdrawals of USDC on
  solana are currently disabled". Ondo does accept a Solana address in the address book.
- The deposit leg `acp trade ... --chain-out 1 --recipient <depositAddress>` delivered
  USDC to the Ondo deposit address on Ethereum (2026-11-30).

**Never run against Ondo:** a close, `stops`, `cancel`, the `acp trade` home leg to
Base, anything in a duty. They are built from the OpenAPI spec and exercised only against
the fake exchange in `tests/`. Before listing this skill, walk them on a funded account,
in order, and fix what differs.

Withdrawals go out on Ethereum only: Ondo's docs also name Arbitrum, but its API spec does
not, so the helper refuses it.

| Check | Why it is uncertain |
| --- | --- |
| `POST /v1/agreement` with `{termsVersion: 1, privacyVersion: 1}` | from the integration guide only; the path is not in the OpenAPI spec, and the account example shows `termsVersion: 2` |
| A reduce-only close as `limit` + `IOC` | `reduce_only_invalid_tif` exists; the helper falls back to Ondo's `market` type on it |
| An IOC order's answer already carries its fill | the helper re-reads once when it is still `pending` or `open` |
| `acp trade --chain-in 1 --chain-out 8453` brings the USDC home | the trading service lists its chains at runtime; only the opposite direction has run |
| Whether a new withdrawal address has a cooldown | none seen: the Ethereum withdrawal went out at once |
| `GET /v1/perps/fills` dates a position (`openedAt`) | from the OpenAPI spec only: `time` an ISO string, newest first, `side` buy or sell; a wrong guess leaves `openedAt` null |
| `clientOrderId` lookups (`client:<id>`) find filled and cancelled orders, not just open ones | the idempotency of `open` and `close` rests on it |
| The 1 request/second limit applies per account, and public reads share it | the helper paces every request at 1.1 s |
| Ondo's session token and the trade-only key fit the vault item (4096 bytes for the whole value) | never seen; a larger one makes the sign-in fail on the vault's refusal |

## How the pieces fit

| Piece | Where | Does |
| --- | --- | --- |
| Markets | `ondo.py markets`, `market` | Public reads: what Ondo lists, prices, leverage caps, funding, whether the real market is shut. |
| Account | `ondo.py status`, `login`; `session.mjs` | Has the wallet sign Ondo's sign-in (a card, or at once in a duty); accepts the terms once; asks Ondo for a trade-only key; keeps the session in the vault. |
| Account | `ondo.py account` | Balance, positions, open orders. |
| Funding | `ondo.py deposit-plan`, then `acp trade --recipient` | The account's deposit address; one approval card. |
| Quote | `ondo.py quote` | Sizes the order from the live book, bounds its price, estimates the liquidation price, writes the `liquidation_line` sentence, and says why it cannot trade. Places nothing. |
| Trading | `ondo.py open`, `close`, `stops`, `cancel` | Prepare an order. An immediate order is a limit IOC at the bound the owner saw, never a bare market order. |
| Approval | `acp wallet sign-typed-data`, then `ondo.py confirm` | The card, and the only command that changes anything at Ondo. In a duty the helper asks the duty's wallet and confirms in one command. |
| Withdrawing | `ondo.py withdraw`, then `acp trade` | To the owner's wallet on Ethereum (the only chain Ondo pays out on here), then on to USDC on Base. |

## Safety model

- **The model never picks a number.** It passes the owner's market, side, dollars and
  leverage to `quote` and offers only its fields. A quote that is not `tradeable` is
  told with its `reasons`.
- **Four checks before an open** (`SKILL.md`): they chose it, the quote is tradeable,
  they said yes after hearing the liquidation price, and the quote is from this turn.
- **Risk is said as the liquidation price,** never as a dollar loss. With other positions
  open the price cannot be worked out before the fill, and the quote says so.
- **Every order is bounded.** `open` refuses a `--worst-price` more than 5% past the
  market (a stale quote) or one the market has already passed.
- **One key per errand, checked at Ondo.** The key becomes the order's `clientOrderId`
  and the withdrawal's `customer_withdrawal_id`; a re-run finds the first one and sends
  nothing.
- **An open never flips a position.** One against an existing position is refused.
- **Only two messages are ever put up for the wallet to sign**, each checked first: Ondo's sign-in
  for the wallet's own address on Ondo's own host, and an address-book entry naming that
  wallet and no other.
- **A duty acts only as its own wallet.** It has its own Ondo account, ignores any other
  `--owner`, and signs by itself only where the owner set that duty to.

## Testing

```sh
node --test tests/*.test.mjs
python3 -m unittest discover -s tests -v
python3 scripts/ondo.py markets --kind Index
python3 scripts/ondo.py market --market NVDA
```

`tests/test_ondo.py` replaces the helper's one HTTP function with a small fake exchange
and the vault and Butler's own commands with `tests/local_vault.py`, and covers the hashing vectors, the
sign-in card (waiting, finishing, lapsing after Ondo's five minutes, rejected), the trade-only
key, the login's refusals, quotes, the approval gate
(another wallet's signature, an edited action, a lapsed card), order bodies, replays,
and withdrawals. `DutyTest` covers a duty signing by itself and one that does not. `SessionScriptTest` runs the
helper against the real `session.mjs` (skipped without `node`), and
`node --test tests/*.test.mjs` covers `session.mjs` alone. `ONDO_PERPS_HOME` moves the state folder.

`tests/agent_eval/run.py` runs whole conversations with a real virtuals-agent container
(browse, onboard, open, limit, close, stop, deposit, withdraw, and the asks it must not
act on) and writes each transcript to `~/virtuals/ondo-perps-agent-eval/latest/`. It
copies this skill in with the helper pointed at `tests/agent_eval/fake.py` (Ondo's public
reads proxied to production, the account simulated, cards approved by the runner) and
at `tests/dev-signer.mjs` for the vault. It needs Docker, an image built from
virtuals-agent (`docker build -t virtuals-agent:eval-ondo .`) and that repo's
`.env.development`. It calls the model, so it costs money; it is not in CI.

## Validating a change

```sh
curl -sSLO https://virtual-protocol.github.io/butler-skills/tools/validate.py
python3 validate.py --standalone .
```

CI runs the same and the unit tests. `SKILL.md`'s body is limited to 12,000 characters:
new detail goes into a reference file.

## Releasing

1. Bump `version` in `SKILL.md` and add the `CHANGELOG.md` entry.
2. Merge to `main` and tag `vX.Y.Z`. A published `name@version` is immutable.
3. In `butler-skills`, add or move the `ondoperps-xyz` row in `skills.json` to the tag
   (listing is maintainer-only).
4. The duty templates (`ondo-trade`, `ondo-delta-neutral`, `ondo-coin-hedge`) are listed in `SKILL.md`'s
   `metadata.butler.templates` and come with the skill: a link install, or butler-skills'
   index row for the skill, files them at the skill's version (`ondo-trade@<SKILL.md version>`).
   Their `recipe.json` carries no `version`; bumping the skill's `version` is what publishes a
   changed template.

## Layout

```
SKILL.md                              the procedure a butler follows
references/
  helper.md                           the helper's commands and the quote's fields
  account-key.md                      whose the account is (the wallet in play), and what the owner is told
  cards.md                            what each card shows, what is recorded, error lines
  account.md                          the account read, funding, withdrawing
  trading.md                          what to ask and say for each kind of order
  venue.md                            how Ondo behaves: cross margin, mark price, hours, funding
  duty.md                             filing a duty that trades Ondo by itself, and what it does each tick
scripts/
  ondo.py                             the helper, run in place
  session.mjs                         Ondo's session in the vault; run by ondo.py only
  portfolio.py                        the read-only account read behind the Platforms row
  venue.py                            precheck and withdraw for a duty wallet's teardown
templates/
  ondo-trade/                         duty template: open one position, close it at a target or stop
  ondo-delta-neutral/                 duty template: hold BTC or ETH here, hedged the other way on Hyperliquid
  ondo-coin-hedge/                    duty template: short BTC or ETH here, the coin itself held in the wallet
tests/
  test_template_ondo_trade.py         the template's duty.py against a stand-in bevo and helper
  test_template_ondo_delta_neutral.py that template's duty.py against stand-in bevo, helper and Hyperliquid
  test_template_ondo_coin_hedge.py    that template's duty.py against stand-in bevo, helper and wallet
  test_ondo.py                        the helper against a fake exchange
  test_portfolio.py                   portfolio.py's mapping and error codes, with no network
  test_venue.py                       venue.py against the fake exchange, vault and Butler
  local_vault.py                      an in-memory vault, a fake Butler and test signing, for test_ondo.py
  dev-signer.mjs                      a stand-in for the container's BEVO_SIGNER vault, for local runs
  session.test.mjs                    session.mjs alone
  agent_eval/                         whole conversations with a real virtuals-agent container
```

## Secret scan

Every commit runs `.githooks/secret-scan.sh` (enable it once with `git config core.hooksPath .githooks`; needs `brew install gitleaks`), and CI runs the same check on every push and PR. It blocks credential files, provider tokens, wallet private keys for any chain and seed phrases. What it checks and how to add an exception: bevo-server `docs/secret-scan.md`.
