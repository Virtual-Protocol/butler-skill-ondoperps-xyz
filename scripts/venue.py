#!/usr/bin/env python3
"""Closing a duty wallet out of Ondo Perps, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json

`precheck` says what the wallet's Ondo account still holds and changes nothing; it prints what
`close_out` reads, the same reading `portfolio.py` carries as `closeOut`. `withdraw` cancels every
order, with `--all` closes every position that the book can take within 10% of fair value or $1 over it
(a bounded order; the rest are kept as `price_too_far` or `no_counterparty`), and then sends the cash
to that same wallet on Ethereum, never anywhere else. It is safe to run again: each run
starts from what Ondo holds now.

Ondo shows an account only to its own sign-in, so both read the session ondo.py keeps in the
vault for the wallet. `withdraw` signs as the duty's wallet, hands-free, and only as the one
the Butler pinned.
"""
import json
import os
import re
import sys
import time
from decimal import Decimal

# A `__pycache__` beside the scripts would read as a changed install, which the Butler refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ondo  # noqa: E402
import portfolio  # noqa: E402

VENUE = "ondo-perps"
ROWS_MAX = 200
CENT = Decimal("0.01")
# The Butler kills a venue command at 120 s; what is not done by then is done on the next run.
BUDGET = 90
CLOSE_TOLERANCE = 0.10
CLOSE_ABS_USD = 1.0
# Ondo pays a withdrawal and credits a deposit within minutes; past this a transfer is no longer in transit
# but lost or stuck, and the venue is unreadable until someone looks.
TRANSIT_LIMIT_S = 2 * 3600
NEVER_SENT_S = 900
OK_STATES = ("complete", "completed", "confirmed", "credited", "success")
BAD_STATES = ("failed", "failure", "cancelled", "canceled", "rejected", "expired")
SETTLED = OK_STATES + BAD_STATES
CASH_ONCE_TITLE = "cash comes out once every position is closed"
DUST_TITLE = "Ondo balance smaller than Ondo's withdrawal fee"


def _usd(value):
    return float(max(ondo.D(value or 0), Decimal(0)).quantize(CENT))


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _sendable(balance, account):
    """What a withdrawal can move now: Ondo takes its fee on top of the amount."""
    free = ondo.D(balance.get("withdrawableMargin") or 0)
    fee = ondo.D(account.get("withdrawalFeeUSD") or 0)
    return ondo._floor(max(free - fee, Decimal(0)), ondo.USDC_STEP), free


def _when(at):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))


def _lost(rec, why):
    return portfolio.Failure("UNEXPECTED", f"the {rec['kind']} of ${ondo.D(rec['usd']):.2f} sent at "
                                           f"{_when(float(rec['at']))} {why}"[:200])


def _row_time(row):
    return ondo._fill_time(row.get("time"))


def in_transit(address, fetch, now=None):
    """Dollars sent to or from Ondo that have not landed yet. Each deposit or withdrawal this skill sent is
    a record, settled by Ondo's own final status (a deposit by a credited row of about its amount, one row
    proving one record; a withdrawal by its id, from the list or from Ondo's status for the key it was sent
    under). Anything Ondo lists that is not final and has no record counts too. A record Ondo marks failed,
    or still open past TRANSIT_LIMIT_S, is unreadable: the money is somewhere nobody has confirmed."""
    deposits = fetch("/v1/wallet/deposits") or []
    withdrawals = fetch("/v1/wallet/withdrawals") or []
    stamp = (now or time.time)()
    used_deposits, used_withdrawals = set(), set()
    moving = Decimal(0)
    for rec in sorted(ondo.transit_records(address), key=lambda r: float(r.get("at") or 0)):
        usd, sent = ondo.D(rec["usd"]), float(rec.get("at") or 0)
        if rec["kind"] == "deposit":
            low, high = usd * ondo.WAIT_MATCH[0], usd * ondo.WAIT_MATCH[1]
            hit = next((i for i, d in enumerate(deposits) if i not in used_deposits
                        and low <= ondo.D(d.get("size") or 0) <= high
                        and (_row_time(d) is None or _row_time(d) >= sent - 600)), None)
            state = None if hit is None else ondo.transfer_status(deposits[hit].get("status"))
            if hit is not None:
                used_deposits.add(hit)
        else:
            hit = next((i for i, w in enumerate(withdrawals) if rec.get("id") and str(w.get("withdrawal_id")) == str(rec["id"])), None)
            state, found = (None, False)
            if hit is not None:
                used_withdrawals.add(hit)
                state, found = ondo.transfer_status(withdrawals[hit].get("status")), True
            else:
                try:
                    got = fetch("/v1/get_withdrawal_status", {"customer_withdrawal_id": rec["ref"]}) or {}
                    state, found = ondo.transfer_status(got.get("withdrawal_status")), True
                    row = next((i for i, w in enumerate(withdrawals)
                                if got.get("withdrawal_id") and str(w.get("withdrawal_id")) == str(got["withdrawal_id"])), None)
                    if row is not None:
                        used_withdrawals.add(row)
                except portfolio.Failure as e:
                    if "not_found" in str(e) and stamp - sent > NEVER_SENT_S:
                        continue
        if state in OK_STATES:
            continue
        if state in BAD_STATES:
            raise _lost(rec, f"is marked {state} by Ondo")
        if stamp - sent > TRANSIT_LIMIT_S:
            raise _lost(rec, "has not landed after 2 hours")
        moving += usd
    for rows, used in ((deposits, used_deposits), (withdrawals, used_withdrawals)):
        moving += sum((abs(ondo.D(r.get("size") or 0)) for i, r in enumerate(rows)
                       if i not in used and ondo.transfer_status(r.get("status")) not in SETTLED), Decimal(0))
    return moving


def _levels(book, market):
    try:
        return book(market)
    except (ondo.Refused, OSError, ValueError):
        return None, None


def close_verdict(side, size, fair, close, whole):
    """Whether closing the whole position is acceptable: what the book costs against fair value is at most
    10% of the position's fair value, or at most $1. Returns (closable, kept reason or None)."""
    if close is None or not whole:
        return False, "no_counterparty"
    if not fair or fair <= 0 or not size:
        return False, "price_too_far"
    over = max((fair - close) if side == "long" else (close - fair), 0.0) * size
    if over <= max(CLOSE_TOLERANCE * fair * size, CLOSE_ABS_USD) + 1e-9:
        return True, None
    return False, "price_too_far"


def worst_price(side, size, fair):
    """The price a bounded close must not be filled beyond: the most the close rule allows over fair value."""
    room = max(CLOSE_TOLERANCE * fair, CLOSE_ABS_USD / size)
    return fair - room if side == "long" else fair + room


def position_rows(positions, book):
    books, rows = {}, []
    for p in positions:
        market = str(p["market"])
        if market not in books:
            books[market] = _levels(book, market)
        bids, asks = books[market]
        side = p["direction"]
        qty = abs(ondo.D(p["netQuantity"]))
        levels = asks if side == "short" else bids
        close = float(levels[0][0]) if levels else None
        whole = bool(levels) and sum((q for _, q in levels), Decimal(0)) >= qty
        mark = portfolio._num(p.get("markPrice"), 0)
        if mark:
            fair, source = mark, "mark"
        elif bids and asks:
            fair, source = float((bids[0][0] + asks[0][0]) / 2), "mid"
        else:
            fair, source = None, None
        size = float(qty)
        if bids is None and asks is None:
            closable, reason = False, "close_failed"
        else:
            closable, reason = close_verdict(side, size, fair, close, whole)
        rows.append({"key": market, "title": f"{market} {side} {ondo._text(qty)}", "valueUsd": _usd(p.get("usedMargin")),
                     "size": -size if side == "short" else size, "fairPrice": fair, "fairSource": source, "closePrice": close,
                     "entryPrice": portfolio._num(p.get("averageEntryPrice"), 0), "expiresAt": None,
                     "closable": closable, "reason": reason, "side": side, "raw": p})
    return rows


def close_out(address, fetch=None, book=None, now=None):
    """The one reading `portfolio` and `precheck` both print. None when this butler holds no Ondo account for
    the wallet; raises portfolio.Failure when Ondo cannot be read. `freeUsd` is the account's own cash that a
    withdrawal can move, less Ondo's fee; money still moving is `inTransitUsd`."""
    fetch = fetch or portfolio.session_fetch(address)
    if fetch is None:
        if ondo.transit_records(address):
            raise portfolio.Failure("NO_CREDENTIAL", "money was sent to or from Ondo for this wallet, but this "
                                                      "butler holds no sign-in for it")
        return None
    balance = portfolio.get_balances(fetch)
    positions = [p for p in portfolio.get_positions(fetch)
                 if p.get("direction") in ("long", "short") and ondo.D(p.get("netQuantity") or 0) != 0]
    orders = portfolio.get_open_orders(fetch)
    account = fetch("/v1/account") or {}
    moving = in_transit(address, fetch, now)
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        raise portfolio.Failure("UNEXPECTED", "too many positions or orders to list")
    sendable, free = _sendable(balance, account)
    rows = position_rows(positions, book or ondo._book)
    held = []
    if sendable <= 0 and free >= CENT:
        held.append({"key": "dust", "title": DUST_TITLE, "valueUsd": _usd(free)})
    return {"freeUsd": float(sendable), "inTransitUsd": _usd(moving),
            "positions": [{k: v for k, v in r.items() if k not in ("reason", "side", "raw")} for r in rows],
            "orders": [{"key": str(o["orderId"]), "title": ondo._order_line(o), "reservedUsd": None} for o in orders],
            "held": held, "holdUntil": None,
            "_balance": balance, "_positions": positions, "_orders": orders}


def public(view):
    return {k: v for k, v in view.items() if not k.startswith("_")}


def precheck(address, fetch=None, book=None, now=None):
    try:
        view = close_out(address, fetch, book, now)
    except portfolio.Failure as e:
        return _unreadable(f"Ondo Perps could not be read for this wallet ({e.code}): {e}")
    if view is None:
        return _empty()
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": view["freeUsd"],
           "inTransitUsd": view["inTransitUsd"], "orders": view["orders"],
           "positions": [{"key": p["key"], "title": p["title"], "valueUsd": p["valueUsd"],
                          "closable": p["closable"]} for p in view["positions"]]}
    if view["held"]:
        out["held"] = view["held"]
    return out


def _memory_vault(real):
    """The pinned vault takes no writes, so a session signed in for this run lives in memory only."""
    def vault(cmd, owner, *args, send=None):
        if cmd != "set":
            return real(cmd, owner, *args, send=send)
        try:
            return real(cmd, owner, *args, send=send)
        except ondo.Refused:
            return {"ok": True}
    return vault


def withdraw(address, everything, now=time.time):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    # Teardown runs outside the duty's own session: the wallet still signs as the duty, by itself.
    ondo.IN_DUTY = True
    ondo.KEYS_PERSIST = False
    ondo._vault = _memory_vault(ondo._vault)
    if not ondo._session(address).get("termsAccepted"):
        return out

    live = ondo._live_orders(address)
    if live:
        got = ondo.cancel_many(address, False, None, [o["orderId"] for o in live], f"teardown-{stamp}-cancel")
        for f in got.get("notCancelled") or []:
            out["kept"].append({"key": str(f.get("orderId")), "title": f"order not cancelled ({f.get('why')})",
                                "valueUsd": 0, "reason": "close_failed"})

    held = [p for p in ondo._positions(address) if p.get("direction") in ("long", "short")]
    shown = position_rows(held, ondo._book)
    for row in shown:
        p, name, value, title = row["raw"], row["key"], row["valueUsd"], row["title"]
        if not everything:
            out["kept"].append({"key": name, "title": title, "valueUsd": value, "reason": "position_kept"})
            continue
        if not row["closable"]:
            out["kept"].append({"key": name, "title": title, "valueUsd": value, "reason": row["reason"]})
            continue
        if now() - started > BUDGET:
            out["pending"].append({"key": name, "title": title, "valueUsd": value, "approvalId": None})
            continue
        bound = worst_price(row["side"], abs(row["size"]), row["fairPrice"])
        try:
            done = ondo.close_position(address, name, None, None, f"teardown-{stamp}-{name}", worst=bound)
        except ondo.Refused as e:
            closed = "nobody is quoting" in str(e) or "closed" in str(e).lower()
            out["kept"].append({"key": name, "title": f"{title}: {e}"[:200], "valueUsd": value,
                                "reason": "not_closable" if closed else "close_failed"})
            continue
        if done.get("stillOpen"):
            left = ondo.D(done["stillOpen"])
            filled = ondo.D(done.get("filledSize") or 0)
            share = float(left / (left + filled)) if left + filled > 0 else 1.0
            if filled > 0:
                out["moved"].append({"key": name, "title": f"closed part of {title}",
                                     "valueUsd": round(value * (1 - share), 2), "txHash": None})
            out["kept"].append({"key": name, "title": f"{title}: only part of it filled",
                                "valueUsd": round(value * share, 2), "reason": "price_too_far"})
        else:
            out["moved"].append({"key": name, "title": f"closed {title}", "valueUsd": value, "txHash": None})

    if out["pending"]:
        return out

    account = ondo.call(address, "GET", "/v1/account")
    sendable, free = _sendable(ondo.call(address, "GET", "/v1/perps/balance"), account)
    if everything and out["kept"]:
        if sendable > 0:
            out["pending"].append({"key": "cash", "title": CASH_ONCE_TITLE, "valueUsd": float(sendable),
                                   "approvalId": None})
        return out
    if sendable <= 0:
        if free >= CENT:
            out["kept"].append({"key": "dust", "title": "Ondo balance smaller than Ondo's withdrawal fee",
                                "valueUsd": _usd(free), "reason": "below_minimum"})
        return out
    cash = {"key": "cash", "title": "USDC to this wallet on Ethereum", "valueUsd": float(sendable)}
    try:
        got = ondo.withdraw(address, ondo._text(sendable), None, f"teardown-{stamp}-withdraw")
    except ondo.Refused as e:
        out["kept"].append({**cash, "title": f"{cash['title']}: {e}"[:200], "reason": "refused"})
        return out
    if got.get("needsApproval"):
        # The duty's wallet did not sign by itself, so nothing was sent and the money is still at Ondo.
        out["kept"].append({**cash, "title": f"{cash['title']}: the wallet did not sign by itself", "reason": "refused"})
    elif got.get("txid"):
        out["moved"].append({**cash, "txHash": str(got["txid"])})
    else:
        out["pending"].append({**cash, "approvalId": None})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise ondo.Refused("the command is precheck or withdraw")
    cmd, address, mode, i = argv[0], None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg != "--json":
            raise ondo.Refused(f"unknown argument {arg}")
        i += 1
    # The Butler asks about a duty's Solana wallet too; Ondo has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all"
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise ondo.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise ondo.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise ondo.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, address.lower(), mode == "--all"


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything)
    except Exception as e:
        if cmd != "precheck":
            # Not the contract's shape on purpose: the Butler then treats the venue as not emptied.
            sys.stderr.write(f"error: {e}\n")
            return 1
        out = _unreadable(f"{type(e).__name__}: {e}")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
