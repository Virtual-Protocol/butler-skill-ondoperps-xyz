# Changelog

## 0.1.0

First release. Perpetuals on Ondo Perps (stocks, ETFs, indices, commodities, FX, pre-IPO and
crypto) for a Butler, used only when the owner names Ondo or a pre-IPO perp only Ondo lists.
A long or short with no venue named stays `acp trade`.

- **The account is the wallet's own:** the owner's Butler wallet in a chat, a duty's own wallet
  in that duty. There is no separate key, and the helper holds no private key. The wallet
  signs only Ondo's sign-in and the message that makes it the account's withdrawal address,
  through `acp wallet sign-message`, after the helper has checked each message.
- **Every action waits for an approval card** in a chat: the helper prepares it, the owner
  signs it through `acp wallet sign-typed-data`, and `confirm` carries out only what that
  signature covers. The card names a fixed verifying contract (`APPROVAL_ADDRESS`).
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
- **Funding:** `deposit-plan` asks Ondo for the account's deposit address on Ethereum
  (chain 1) under the session, then one `acp trade --chain-out 1 --recipient` card sends the
  USDC there. It waits for the owner's yes to the amount. The helper refuses an address
  Ondo gives for any other chain and does not print it.
- **Withdrawing:** to the owner's own wallet only. It lands on Arbitrum, and the move home to
  Base is filed as soon as it is complete. The first withdrawal also needs the wallet made
  the account's withdrawal address, a card that is said up front.
- **Duties** (`references/duty.md`): a duty acts only for its own wallet's Ondo account.
  Where the owner set it to sign by itself, it signs in, signs in again when the session
  lapses, and approves its own actions in the one command; otherwise the card goes to the
  owner.
- **`scripts/venue.py`** (`metadata.butler.venue`, id `ondo-perps`): `precheck` reports what a
  duty wallet's account holds, and `withdraw --all|--cash` cancels its orders, closes its
  positions and withdraws its cash to that same wallet on Arbitrum. A duty's Solana wallet
  answers empty.
- **`scripts/portfolio.py`** (`metadata.butler.portfolio`): the read-only account read
  (`portfolio/v1`) for the Platforms row, under the wallet's session in the vault.
- Production only: the helper talks to `api.ondoperps.xyz`.
- `requires.bins`: `python3`, `cat`, `bevo-read`, `bevo-wallet`, `node`, `acp`.
