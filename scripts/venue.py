#!/usr/bin/env python3
"""Closing a duty wallet out of Ondo Perps, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json

`precheck` says what the wallet's Ondo account still holds and changes nothing. `withdraw`
cancels every order, with `--all` closes every position at the market, and sends the cash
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
# A deposit or withdrawal in any other state may still be on its way, so it counts as in transit.
SETTLED = ("complete", "completed", "confirmed", "credited", "success", "failed", "failure", "cancelled",
           "canceled", "rejected", "expired")


def _usd(value):
    return float(max(ondo.D(value or 0), Decimal(0)).quantize(CENT))


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _in_transit(rows):
    return sum((abs(ondo.D(r.get("size") or 0)) for r in rows or []
                if ondo.transfer_status(r.get("status")) not in SETTLED), Decimal(0))


def _sendable(balance, account):
    """What a withdrawal can move now: Ondo takes its fee on top of the amount."""
    free = ondo.D(balance.get("withdrawableMargin") or 0)
    fee = ondo.D(account.get("withdrawalFeeUSD") or 0)
    return ondo._floor(max(free - fee, Decimal(0)), ondo.USDC_STEP), free


def precheck(address, fetch=None):
    try:
        fetch = fetch or portfolio.session_fetch(address)
        if fetch is None:
            return _empty()
        balance = portfolio.get_balances(fetch)
        positions = [p for p in portfolio.get_positions(fetch)
                     if p.get("direction") in ("long", "short") and ondo.D(p.get("netQuantity") or 0) != 0]
        orders = portfolio.get_open_orders(fetch)
        account = fetch("/v1/account") or {}
        moving = _in_transit(fetch("/v1/wallet/deposits")) + _in_transit(fetch("/v1/wallet/withdrawals"))
    except portfolio.Failure as e:
        return _unreadable(f"Ondo Perps could not be read for this wallet ({e.code}): {e}")
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        return _unreadable("too many positions or orders to list")
    sendable, free = _sendable(balance, account)
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": float(sendable), "inTransitUsd": _usd(moving),
           "positions": [{"key": str(p["market"]),
                          "title": f"{p['market']} {p['direction']} {ondo._text(abs(ondo.D(p['netQuantity'])))}",
                          "valueUsd": _usd(p.get("usedMargin")), "closable": True} for p in positions],
           "orders": [{"key": str(o["orderId"]), "title": ondo._order_line(o), "reservedUsd": None} for o in orders]}
    # Less than Ondo's own fee can never be withdrawn; it is shown, and never holds a delete up.
    if sendable <= 0 and free >= CENT:
        out["held"] = [{"key": "dust", "title": "Ondo balance smaller than Ondo's withdrawal fee",
                        "valueUsd": _usd(free)}]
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

    for p in ondo._positions(address):
        name, value = str(p["market"]), _usd(p.get("usedMargin"))
        title = f"{name} {p['direction']} {ondo._text(abs(ondo.D(p['netQuantity'])))}"
        if not everything:
            out["kept"].append({"key": name, "title": title, "valueUsd": value, "reason": "position_kept"})
            continue
        if now() - started > BUDGET:
            out["pending"].append({"key": name, "title": title, "valueUsd": value, "approvalId": None})
            continue
        try:
            row = ondo.close_position(address, name, None, str(ondo.MAX_SLIPPAGE_PCT), f"teardown-{stamp}-{name}")
        except ondo.Refused as e:
            closed = "nobody is quoting" in str(e) or "closed" in str(e).lower()
            out["kept"].append({"key": name, "title": f"{title}: {e}"[:200], "valueUsd": value,
                                "reason": "not_closable" if closed else "close_failed"})
            continue
        if row.get("stillOpen"):
            out["kept"].append({"key": name, "title": f"{title}: only part of it filled", "valueUsd": value,
                                "reason": "close_failed"})
        else:
            out["moved"].append({"key": name, "title": f"closed {title}", "valueUsd": value, "txHash": None})

    account = ondo.call(address, "GET", "/v1/account")
    sendable, free = _sendable(ondo.call(address, "GET", "/v1/perps/balance"), account)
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
