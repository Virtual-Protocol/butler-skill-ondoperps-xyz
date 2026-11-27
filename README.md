# ondo-perps

The `ondo-perps` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
leveraged longs and shorts on [Ondo Perps](https://docs.ondoperps.xyz) (stocks, ETFs,
indices, commodities, FX, pre-IPO and crypto perpetuals), with funding, stops, closing
and withdrawing. This README is for the people maintaining the repo. A butler receives
`SKILL.md`, `references/**/*.md`, `scripts/**/*.py` and `scripts/**/*.mjs`.

- **Version:** 0.2.0 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `ondo-perps`. Not listed in the hub's `skills.json` yet.

## Where things live

Unlike `options-trading`, which files every venue action through a venue rail on
Butler's server, this skill talks to Ondo's API itself. **Butler's server holds no Ondo
code.** Every Ondo detail (the login, quotes, orders, stops, the account read,
withdrawals) is `scripts/ondo.py` against `api.ondoperps.xyz`. The rails it uses are
generic:

| Rail | Used for |
| --- | --- |
| `bevo-read assets`, `request` | their USDC per chain, a card's outcome |
| `acp trade` | the deposit (`--chain-out 42161 --recipient <Ondo deposit address>`: one bridge, delivered there), and home to Base after a withdrawal |
| `acp wallet sign-typed-data` | the owner's approval card for every order, stop, cancel and withdrawal |
| `acp wallet sign-message` | the wallet's signature on Ondo's sign-in and address-book messages (not shipped yet; below) |
| `bevo-wallet signer`, `bevo-wallet sign-typed-data` | which wallet signs here; a duty's own approval of an action |
| The Butler's vault (`BEVO_SIGNER`'s `getSecret` / `updateSecret`) | Ondo's session and trade-only key: one venue credential per wallet, `ondo.<wallet>` |

## The account is the wallet's own

Ondo signs a wallet in with ERC-4361, a `personal_sign` message, and the account belongs
to whichever wallet signed. This skill has that be **the wallet in play**: the owner's
Butler wallet in a chat, a duty's own wallet in that duty, read from `bevo-wallet signer`.
There is no separate account key (0.1.0 used a server-held one through
`bevo-wallet agent-key`, a command replaced on 2026-11-25).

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

`session_sandbox` holds the same for `ONDO_PERPS_ENV=sandbox`. The item's label, which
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

- `precheck` reports the account's withdrawable cash (less Ondo's fee), its positions and
  orders, and any deposit or withdrawal still on its way as in transit. A balance smaller
  than Ondo's withdrawal fee is a `held` row, which never blocks a delete. A wallet with
  no session in the vault is empty; an account that cannot be read is unreadable, never
  empty.
- `withdraw --all` cancels every order, closes every position at the market (within 5%),
  and withdraws the cash to the duty's own wallet on Arbitrum, the only address it ever
  names. `--cash` leaves positions open. It signs as the duty's wallet through
  `acp wallet sign-message --auto-execute` (Ondo's sign-in when the session has run out,
  and the withdrawal address the first time), and runs only for the wallet the Butler
  pinned (`BEVO_SIGNER_ADDRESS`). The pinned vault takes no writes, so a session renewed
  there lives for that run only.
- The cash is `pending` until Ondo pays out; the next precheck shows it in transit and
  the delete waits for it.

**Two things in the container stand between this and a working teardown:**

1. `precheck` needs the vault, read-only and pinned to the wallet, as `withdraw` gets it.
   On virtuals-agent `dev` it is still run with only `PATH` and `HOME`, so it answers
   unreadable for every wallet, which blocks every duty's delete on a butler that has
   this skill. The change is in an open pull request, not merged. Do not publish the
   skill before it is.
2. Once a duty stops, nothing can save a renewed session (the pinned vault is read-only).
   After Ondo's session runs out, about a day, `precheck` reads on the trade-only key.
   Whether that key may read `/v1/account` and the deposit and withdrawal lists is not
   known; if not, the venue turns unreadable until the owner chooses Delete anyway.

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

**Not run against Ondo at all:** anything behind a login. No account was created, on
production or the sandbox. `session.mjs` was run against `dev-signer.mjs` only, never
against a real Butler's vault, and no signature has come from a real `acp wallet sign-message`. That covers `login`, `account`, the authenticated half of
`quote`, `open`, `close`, `stops`, `cancel`, `deposit-plan`, `withdraw`. They are built
from the OpenAPI spec and exercised only against the fake exchange in `tests/`. Before
listing this skill, walk these on the sandbox (`ONDO_PERPS_ENV=sandbox`), in order, and
fix what differs:

| Check | Why it is uncertain |
| --- | --- |
| `complete_challenge` accepts a `0x`-prefixed 65-byte signature with `v` of 27/28 | the spec's example signature has no prefix |
| Ondo creates a trade-scoped API key for a new account (`POST /v1/api_keys`), and which endpoints that scope reaches | the docs say key creation is enabled in public beta; the helper falls back to the session when it is refused, and to "run `login`" on `key_doesnt_have_scope` |
| The API key's HMAC (`timestamp + METHOD + path-with-query + body`, hex, secret with its prefix) | built from Ondo's signing page; never sent |
| A new address can sign in without an invite code | the endpoint lists `invite_code_invalid`; the sandbox needs an invite |
| `POST /v1/agreement` with `{termsVersion: 1, privacyVersion: 1}` | from the integration guide only; the path is not in the OpenAPI spec, and the account example shows `termsVersion: 2` |
| `provision_address` takes `network: "arbitrum"` | not in the spec's enum |
| A reduce-only close as `limit` + `IOC` | `reduce_only_invalid_tif` exists; the helper falls back to Ondo's `market` type on it |
| An IOC order's answer already carries its fill | the helper re-reads once when it is still `pending` or `open` |
| `get_withdrawal_status` for an unknown `customer_withdrawal_id` errors rather than returning an empty result | used as the replay check |
| The address-book message's wording, and whether a new address has a cooldown | the helper refuses a message that lacks "withdrawal address" or names another address |
| `clientOrderId` lookups (`client:<id>`) find filled and cancelled orders, not just open ones | the idempotency of `open` and `close` rests on it |
| The 1 request/second limit applies per account, and public reads share it | the helper paces every request at 1.1 s |
| Ondo's session token and the trade-only key fit the vault item (4096 bytes for the whole value) | never seen; a larger one makes the sign-in fail on the vault's refusal |

The Butler side is also unrun: that `bevo-send --chain 42161` sends USDC from the
owner's wallet on Arbitrum to a bare address, and that `acp trade ... --chain-out 42161`
lands USDC there. Both are read off virtuals-agent's `send.mjs` and `butler.mjs`, not
tried.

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
| Withdrawing | `ondo.py withdraw`, then `acp trade` | To the owner's wallet on Arbitrum only (all Ondo pays out on), then straight on to Base. |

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

## Not built

- **Duty templates.** `options-trading` ships a lifecycle duty. Nothing here watches a
  position.
- **A builder code.** Ondo pays builders a per-order fee (`builderCode`, up to 10 bps)
  once a code is issued by builders@ondoperps.xyz. The order bodies do not carry one.
- **The plan's four standard sections** (Fee Collection, Approval Card Display,
  Activity Recording, Error Codes) are in `references/cards.md`: the registry's
  validator still allows exactly seven sections in `SKILL.md`.
- **Spot, non-USDC collateral, subaccounts, WebSocket streams** (so no cancel-all timer), and
  plain dollar-sized market buys, which Ondo takes with no price limit.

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
`node --test tests/*.test.mjs` covers `session.mjs` alone. `ONDO_PERPS_HOME` moves the state folder, and
`ONDO_PERPS_ENV=sandbox` points the helper at Ondo's sandbox with its own state folder.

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
3. In `butler-skills`, add or move the `ondo-perps` row in `skills.json` to the tag
   (listing is maintainer-only).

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
tests/
  test_ondo.py                        the helper against a fake exchange
  test_portfolio.py                   portfolio.py's mapping and error codes, with no network
  test_venue.py                       venue.py against the fake exchange, vault and Butler
  local_vault.py                      an in-memory vault, a fake Butler and test signing, for test_ondo.py
  dev-signer.mjs                      a stand-in for the container's BEVO_SIGNER vault, for local runs
  session.test.mjs                    session.mjs alone
  agent_eval/                         whole conversations with a real virtuals-agent container
```
