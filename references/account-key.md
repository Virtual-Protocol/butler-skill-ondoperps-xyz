# Whose the Ondo account is

Ondo Perps signs a wallet in with a signed message, and the account belongs to the wallet
that signed it. Here that is **the wallet in play**:

- In a chat, **the owner's own Butler wallet**. Each sign-in is a card they approve.
- In a duty, **that duty's own wallet**, with an Ondo account of its own, apart from the
  owner's. Where the owner set the duty to sign by itself, it signs in with no card.

No key for the account is on this butler. The wallet signs through Butler, and only two
of Ondo's messages, each checked first.

## What that means for the owner

Say this, plainly, before the first `login --accept-terms`, and go on only after a yes:

- Their Butler wallet signs in to Ondo, which opens an Ondo Perps account in that
  wallet's name.
- Signing in accepts Ondo's Terms of Use and Privacy Policy on their behalf.
- Ondo Perps is not available to people or residents of the U.S., Panama and the other
  places Ondo prohibits. If that is them, it ends here.
- Money gets in by a USDC transfer they approve on a card, and gets out only to that
  same wallet.
- Every action at Ondo - opening the account, each order, each stop, each withdrawal -
  is a card they approve in the app first.

For a duty, say it when the duty is set up: the duty's wallet gets its own Ondo account,
funded from and withdrawn to that wallet, and the duty trades and withdraws there
without asking each time.

## What the wallet signs, and when the owner is asked

| Message | When | In a chat | In a duty that signs by itself |
| --- | --- | --- | --- |
| Ondo's sign-in | the first `login --accept-terms`: opens the account, accepts Ondo's terms, moves no money | a card | signed at once |
| Ondo's sign-in | `login`, only when there is no API key (or an old trade-only one) and Ondo's session has run out, or before the first withdrawal once it has (Ondo adds a withdrawal address only under its session) | a card | signed at once, unasked |
| The withdrawal address | makes the wallet its own account's withdrawal address: in a chat at the first withdrawal; in a duty at its first sign-in, while the session is fresh | a card | signed at once |

A sign-in naming any other site or address, or an address-book message naming any
address but the wallet's own, is never put up for signing; the helper answers *"not the
one this helper knows; nothing was signed"*. That means Ondo changed how it signs in:
stop and say so.

Ondo's sign-in message is good for five minutes. A card approved later than
`approveWithinSeconds` is too late: running `login` again starts a fresh one. Say so
rather than letting them approve a stale card.

## What stays on this butler

In Butler's vault, as the item `ondo.<wallet>`, one per wallet and never in a file:

- **An API key**, made at the sign-in (`apiKeyScopes: ["trade", "transfer"]`). Every
  action at Ondo is made on it: reads, orders, stops, deposit addresses and withdrawals.
  Ondo shows it no expiry. Without it nothing is done at Ondo: `login` refuses when Ondo
  gives none, and a run of the same command a few minutes later makes it with no new card
  while the sign-in lasts. With it, the owner is not asked to sign in again, and is asked
  for every action on its card as before.
- **Ondo's session**, 24 hours long, used only where Ondo takes nothing else: making
  the key, accepting the terms, and adding a withdrawal address. A withdrawal goes only to
  an address in Ondo's address book, and adding one needs the session and the wallet's own
  signature, so the key pays out to the wallet and nowhere else.
- There is one key per Ondo account. Signing in again from a new or reset Butler makes a new
  key and deletes the one before it.
- A key made by an earlier version is **trade-only**, and nothing is done on it. While the
  session lasts the next command replaces it with no card; after, `login` does.

Never look for either, and never run `session.mjs` yourself. A Butler whose vault has
not been restored yet simply has no session: `login` makes a new one.

## What `login.action` means

| `action` | State | Do |
| --- | --- | --- |
| `open-account` | this wallet has never signed in to Ondo from here | nothing, unless they want to fund or trade: then `SKILL.md` step 2 |
| `login` | no API key (or an old trade-only one), and the session ran out | `login`: a card. Nothing can be read until they approve |
| `ready` | the API key is there, or the session is live and the next command makes it (`apiKey` says which) | nothing |

## The approval for orders

Ondo takes orders on the API key, with no signature of their own, so the helper
holds each one back itself: `open`, `close`, `stops`, `cancel` and `withdraw` only
**prepare** - they check the action, keep it, and print typed data and a plain reading.
`SKILL.md` step 9 files those as a card the owner signs with their wallet, and `confirm`
refuses unless that signature is the account's wallet's, over the action exactly as
prepared, and under 30 minutes old. In a duty that signs by itself the helper asks the
duty's wallet for that signature and confirms in the same command.

Never edit the two files, and never pass `confirm` a signature from anywhere but that
card's outcome.

## Say to the owner

- *"I'll open an Ondo Perps account with your Butler wallet. Signing in accepts Ondo's
  Terms of Use and Privacy Policy for you, and Ondo is not open to people in the U.S.
  Money only ever comes back to that wallet. OK?"*
- *"There's a card in the app to open the account. Approve it in the next few minutes -
  Ondo's sign-in only lasts five."*
- *"Your Ondo account is open. It is empty: tell me how much USDC to put in."*
