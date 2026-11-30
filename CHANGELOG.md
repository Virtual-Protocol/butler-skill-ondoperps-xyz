# Changelog

## Unreleased

- A duty with no wallet of its own trades the owner's own Ondo account from the main wallet.
  In a duty `status` answers `walletScope` (`duty` or `main`), and on the main wallet a
  `mainWallet` line the duty repeats in its first note. That session is no longer labelled a
  duty wallet's in the vault. `references/duty.md` § On the main wallet: what still asks (the
  owner approves the sign-in once, the deposit, and the first withdrawal address; a card in
  a duty is run again on a later tick, never by its `card` line), and that deleting the duty
  closes nothing at Ondo.

## 0.2.0

- The Ondo account now belongs to the wallet in play, not to a separate key: the owner's own
  Butler wallet in a chat, a duty's own wallet in that duty. `bevo-wallet agent-key`, which
  0.1.0 was written against, no longer exists and is no longer called; `key-new` is gone and
  `key-status` is now `status` (`open-account`, `login`, `ready`).
- The wallet signs Ondo's own messages (its sign-in, and making the wallet its account's
  withdrawal address) through `acp wallet sign-message`. In a chat `login` and the first
  withdrawal's `confirm` answer `needsApproval` with the `card` line to run; the same command
  again reads the card's outcome and finishes. `pending_owner_authorization` and `requestId`
  are gone.
- Duties: a duty runs every command, for its own wallet's Ondo account (the wallet is read
  from `bevo-wallet signer`). Where the owner set the duty to sign by itself, `login` signs in
  at once, a lapsed session is signed in again unasked, and `open`, `close`, `stops`, `cancel`
  and `withdraw` are approved by the duty's wallet and carried out in the one command. Where
  they did not, the card goes to the owner (`filed: true`). The old refusal of `open`,
  `withdraw` and `confirm` in a duty is removed.
- Ondo's session and the trade-only key are kept in the Butler's vault, as the venue
  credential `ondo.<wallet>`, through the new `scripts/session.mjs` (no
  dependencies; it answers only to the helper, never on stdout). `~/.ondo-perps/session.json`
  is gone.
- The approval's typed data names a fixed verifying contract (`APPROVAL_ADDRESS`) instead of
  the account key's address, and `confirm` wants the signature of the account's own wallet.
- `requires.bins`: `node` in.
- New `scripts/portfolio.py`, declared as `metadata.butler.portfolio`:
  the read-only account read (`portfolio/v1`) the Butler's sync runs for the Platforms row,
  under the wallet's session in the vault. The hand-set `bevo-platforms set` line after a
  deposit is gone.
- The vault item's label is `Ondo Perps session (trading wallet)` or `(duty wallet)`; it no
  longer carries part of the wallet's address.
- Funding and then trading from a chat runs in order on the owner's wallet, a card each;
  `SKILL.md` says it is never made into a one-off duty.
- New `references/duty.md`, named from a `Duty usage` section in `SKILL.md`: what the owner
  agrees to before a duty is filed, filing it with its own new wallet and
  `"autoExecute": true`, how its program calls the helper, the one deposit, each tick, and
  closing out before it ends.
- New `scripts/venue.py`, declared as `metadata.butler.venue` (id
  `ondo-perps`): `precheck` reports what a duty wallet's Ondo account holds, and
  `withdraw --all|--cash` cancels its orders, closes its positions and withdraws its cash to
  that same wallet on Arbitrum, signing as the duty's wallet with no card. It needs a
  container that gives `precheck` the vault; see `README.md`, "Duties".

## 0.1.0

- `venue.py` answers empty for a duty's Solana wallet (the Butler asks about those too), instead of
  unreadable, which would have held up the duty's delete.
- A balance reply has a set shape (`references/account.md`): the account with
  its cross-margin note, then one line per position with size, entry, mark, margin and
  liquidation price. `account` adds `marginMode`, a `liquidationNote` when Ondo gives no
  liquidation price, and renames `marginRatioPct` to `liquidationGaugePct`.
- The quote's `bad_case` is now `liquidation_line`: the risk is said as where Ondo
  liquidates the position, never as dollars the owner could lose.
- A withdrawal comes home to Base: it lands on Arbitrum (all Ondo pays out on) and the
  move to Base is filed as soon as it is complete, with no new ask.
- From an end-to-end run with a real butler (`tests/agent_eval/`): a prepared action now
  answers the exact `card`, `check` and `confirm` lines, so the key is never retyped (the
  butler was filing cards under a different key than it prepared). `markets` without a
  filter is one line per market by kind. Funding waits for the owner's yes to the
  amount; Butler never suggests a market; the first withdrawal's second card is said up
  front; the Platforms row after a deposit is given. `market`/`markets` accept `--owner`.
- Used only when the owner names Ondo, or for a market Hyperliquid has no perp for: a
  long or short with no venue stays `acp trade`. Generic keywords (`long nvda`, ...)
  removed. Faster turns: the helper reads the owner itself (`--owner` optional), `quote`
  carries the account so a trade turn needs no `account` read, and `confirm` answers the
  position, liquidation price included.

- Order types: market (bounded), resting limit, post-only, limit now-or-never at the
  owner's price (`--ioc`), reduce-only closes now or resting at a price, stop loss and
  take profit on an order, on the whole position or on part of it, cancel one, several
  or all, up to 8 orders on one card, and TWAP with a required price limit.

- First version. Perpetuals on Ondo Perps from an account whose key Butler's server
  makes and keeps (its generic agent key); the helper holds no private key:
  open the account, fund it with USDC on Arbitrum, quote and open a long or a short at
  the owner's leverage, set a stop loss or take profit, place and cancel limit orders,
  close, and withdraw to the owner's wallet.
- Everything Ondo-specific is `scripts/ondo.py`; nothing in Butler's server knows about
  Ondo. Deposits and the trip home use the existing `acp trade` and `bevo-send` cards.
- Every action at Ondo waits for an approval card: the helper prepares it, the owner
  signs it through `acp wallet sign-typed-data`, and `confirm` carries out only what
  that signature covers.
- Needs `bevo-wallet agent-key` (`get`, `create`, `sign-message`, `request`), which
  is written but not yet shipped; `tests/local_signer.py` stands in for it in development.
- Built from Ondo's OpenAPI spec and integration guide. Public reads were run against
  production; nothing behind a login has been run against Ondo yet (`README.md` lists
  what to check on the sandbox before listing).
