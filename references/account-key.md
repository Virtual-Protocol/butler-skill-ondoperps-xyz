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
| Ondo's sign-in | `login`, only when Ondo's session has run out **and** Ondo gave no trade-only key, or before a withdrawal | a card | signed at once, unasked |
| The withdrawal address | the first withdrawal: makes the wallet its own account's withdrawal address | a card | signed at once |

A sign-in naming any other site or address, or an address-book message naming any
address but the wallet's own, is never put up for signing; the helper answers *"not the
one this helper knows; nothing was signed"*. That means Ondo changed how it signs in:
stop and say so.

Ondo's sign-in message is good for five minutes. A card approved later than
`approveWithinSeconds` is too late: running `login` again starts a fresh one. Say so
rather than letting them approve a stale card.

## What stays on this butler

In Butler's vault, as the item `ondo.<wallet>`, one per wallet and never in a file:

- **Ondo's session**, about a day long. It can read, trade and withdraw - but a
  withdrawal can only go to an address already in Ondo's address book, and adding one
  takes the wallet's signature.
- **A trade-only key**, when Ondo grants one at the first sign-in (`tradeOnlyKey: true`).
  It does not expire, reads and trades after the session has run out, and **cannot
  withdraw**. With it, the owner is not asked to sign in again for everyday use.

Never look for either, and never run `session.mjs` yourself. A Butler whose vault has
not been restored yet simply has no session: `login` makes a new one.

## What `login.action` means

| `action` | State | Do |
| --- | --- | --- |
| `open-account` | this wallet has never signed in to Ondo from here | nothing, unless they want to fund or trade: then `SKILL.md` step 2 |
| `login` | the session ran out and there is no trade-only key | `login`: a card. Nothing can be read until they approve |
| `ready` | signed in, or working on the trade-only key | nothing. `session` says which; on the trade-only key a withdrawal needs `login` first |

## The approval for orders

Ondo takes orders under the session, with no signature of their own, so the helper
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
