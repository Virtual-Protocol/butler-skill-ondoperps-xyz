#!/usr/bin/env python3
"""Closing a duty wallet out of Ondo Perps, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json [--idempotency-key <key>]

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
import hashlib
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

VENUE = ondo.COPY_VENUE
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
DELIVERED_KEEP_S = 1800
MOVES_MAX = 50
CASH_ONCE_TITLE = "cash comes out once every position is closed"
DUST_TITLE = "Ondo balance smaller than Ondo's withdrawal fee"
KEY_RE = re.compile(r"[A-Za-z0-9:_-]{1,96}")
LABEL_MAX = 64
ATTEMPTS_MAX = 20
LIVE_ORDER_STATES = ("open", "pending", "new", "untriggered", "partially_filled", "partiallyfilled")
WAIT_TITLE = "cash waits for the withdrawal already on its way to land"


def _usd(value):
    return float(max(ondo.D(value or 0), Decimal(0)).quantize(CENT))


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
           "positions": [], "orders": [], "held": [], "moves": []}
    out["steps"] = steps(out, [], [])
    return out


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


def _delivered(address, rec, stamp):
    at = rec.get("deliveredAt")
    if isinstance(at, (int, float)):
        return float(at)
    at = max(stamp, float(rec.get("at") or 0))
    try:
        ondo.transit_update(address, rec["ref"], deliveredAt=at)
    except ondo.Refused:
        pass
    return at


def _item(rec, txid=None, delivered=None):
    item = {"dir": "in" if rec["kind"] == "deposit" else "out", "usd": float(ondo.D(rec["usd"])),
            "at": float(rec.get("at") or 0), "ref": str(rec["ref"])}
    if rec.get("txid") or txid:
        item["txHash"] = str(rec.get("txid") or txid)
    if rec.get("tradeId"):
        item["tradeId"] = str(rec["tradeId"])
    if isinstance(rec.get("wallet"), dict):
        item["wallet"] = dict(rec["wallet"])
    if delivered is not None:
        item["deliveredAt"] = delivered
    return item


def _row_ref(kind, row):
    return "ondo-" + str(row.get("withdrawal_id") or row.get("txid") or f"{row.get('time')}-{row.get('size')}")


def in_transit(address, fetch, now=None):
    """Money sent to or from Ondo that has not landed yet, as `{"usd", "items"}`. Each deposit or withdrawal this
    skill sent is a record, settled by Ondo's own final status (a deposit by a credited row of about its amount,
    one row proving one record; a withdrawal by its id, from the list or from Ondo's status for the key it was
    sent under). A settled record stays listed as delivered for DELIVERED_KEEP_S. Anything Ondo lists that is not
    final and has no record counts too, and a deposit Ondo credited lately with no record is listed delivered. A
    record Ondo marks failed, or still open past TRANSIT_LIMIT_S, is unreadable: the money is somewhere nobody
    has confirmed."""
    deposits = fetch("/v1/wallet/deposits") or []
    withdrawals = fetch("/v1/wallet/withdrawals") or []
    stamp = (now or time.time)()
    used_deposits, used_withdrawals = set(), set()
    moving, items = Decimal(0), []
    for rec in sorted(ondo.transit_records(address), key=lambda r: float(r.get("at") or 0)):
        usd, sent = ondo.D(rec["usd"]), float(rec.get("at") or 0)
        txid = None
        if rec["kind"] == "deposit":
            low, high = usd * ondo.WAIT_MATCH[0], usd * ondo.WAIT_MATCH[1]
            hit = next((i for i, d in enumerate(deposits) if i not in used_deposits
                        and low <= ondo.D(d.get("size") or 0) <= high
                        and (_row_time(d) is None or _row_time(d) >= sent - 600)), None)
            state = None if hit is None else ondo.transfer_status(deposits[hit].get("status"))
            if hit is not None:
                used_deposits.add(hit)
                txid = deposits[hit].get("txid")
        else:
            hit = next((i for i, w in enumerate(withdrawals) if rec.get("id") and str(w.get("withdrawal_id")) == str(rec["id"])), None)
            state, found = (None, False)
            if hit is not None:
                used_withdrawals.add(hit)
                state, found = ondo.transfer_status(withdrawals[hit].get("status")), True
                txid = withdrawals[hit].get("txid")
            else:
                try:
                    got = fetch("/v1/get_withdrawal_status", {"customer_withdrawal_id": rec["ref"]}) or {}
                    state, found = ondo.transfer_status(got.get("withdrawal_status")), True
                    txid = got.get("txid")
                    row = next((i for i, w in enumerate(withdrawals)
                                if got.get("withdrawal_id") and str(w.get("withdrawal_id")) == str(got["withdrawal_id"])), None)
                    if row is not None:
                        used_withdrawals.add(row)
                except portfolio.Failure as e:
                    if "not_found" not in str(e):
                        raise
                    if stamp - sent > NEVER_SENT_S:
                        continue
        if state in OK_STATES:
            done = _delivered(address, rec, stamp)
            if stamp - done < DELIVERED_KEEP_S:
                items.append(_item(rec, txid, done))
            continue
        if state in BAD_STATES:
            raise _lost(rec, f"is marked {state} by Ondo")
        if stamp - sent > TRANSIT_LIMIT_S:
            raise _lost(rec, "has not landed after 2 hours")
        moving += usd
        items.append(_item(rec, txid))
    for kind, rows, used in (("deposit", deposits, used_deposits), ("withdrawal", withdrawals, used_withdrawals)):
        for i, r in enumerate(rows):
            if i in used:
                continue
            state, at, usd = ondo.transfer_status(r.get("status")), _row_time(r), abs(ondo.D(r.get("size") or 0))
            row = {"kind": kind, "usd": usd, "ref": _row_ref(kind, r), "at": at if at is not None else stamp,
                   "txid": r.get("txid")}
            if state not in SETTLED:
                moving += usd
                items.append(_item(row))
            elif kind == "deposit" and state in OK_STATES and at is not None and 0 <= stamp - at < DELIVERED_KEEP_S:
                items.append(_item(row, delivered=at))
    return {"usd": moving, "items": sorted(items, key=lambda i: i["at"])}


MOVE_ID = re.compile(r"[^A-Za-z0-9:_.-]")


def _move_id(*parts):
    return MOVE_ID.sub("-", ":".join(str(p) for p in parts))[:80]


def moves_of(items):
    out = []
    for i in items:
        move = {"id": _move_id("dep" if i["dir"] == "in" else "wd", i["ref"]), "dir": i["dir"],
                "usd": round(max(i["usd"], 0.0), 2), "startedAt": portfolio._iso(i["at"])}
        if i.get("deliveredAt") is not None:
            move["deliveredAt"] = portfolio._iso(max(i["deliveredAt"], i["at"]))
        wallet = i.get("wallet")
        if wallet and isinstance(wallet.get("balance"), (int, float)) and isinstance(wallet.get("at"), (int, float)):
            move["wallet"] = {"chainId": 1, "token": ondo.USDC_ETHEREUM, "balance": max(float(wallet["balance"]), 0.0),
                              "at": portfolio._iso(wallet["at"])}
        if i.get("tradeId"):
            move["tradeId"] = str(i["tradeId"])[:120]
        if isinstance(i.get("txHash"), str) and 0 < len(i["txHash"]) <= 120:
            move["txHash"] = i["txHash"]
        out.append(move)
    return out[-MOVES_MAX:]


STEP_LABELS = {"cancel_orders": "Cancel open orders", "close_positions": "Close positions",
               "withdraw": "Withdraw USDC to this wallet on Ethereum"}


def steps(view, items, reasons):
    orders, positions = view["orders"], view["positions"]
    rows = []

    def add(key, state, **extra):
        rows.append({"key": key, "label": STEP_LABELS[key], "state": state, **extra})

    add("cancel_orders", "current" if orders else "skipped", count=len(orders))
    if positions:
        extra = {"count": len(positions)}
        if reasons:
            extra["reason"] = reasons[0]
        add("close_positions", "pending" if orders else "current", **extra)
    else:
        add("close_positions", "skipped", count=0)
    cash = view["freeUsd"]
    leaving = [i for i in items if i["dir"] == "out" and i.get("deliveredAt") is None]
    arriving = sum(i["usd"] for i in items if i["dir"] == "in" and i.get("deliveredAt") is None)
    if leaving:
        add("withdraw", "current", usd=round(sum(i["usd"] for i in leaving) + cash, 2),
            since=portfolio._iso(min(i["at"] for i in leaving)))
    elif cash > 0 or arriving > 0:
        add("withdraw", "pending" if orders or positions or arriving > 0 else "current", usd=round(cash + arriving, 2))
    elif any(h["key"] == "dust" for h in view["held"]):
        add("withdraw", "skipped", usd=0, reason="below_minimum")
    else:
        add("withdraw", "skipped", usd=0)
    return rows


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


def position_worth(p):
    return _usd(ondo.D(p.get("usedMargin") or 0) + ondo.D(p.get("unrealizedPnl") or 0))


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
        rows.append({"key": market, "title": f"{market} {side} {ondo._text(qty)}", "valueUsd": position_worth(p),
                     "size": -size if side == "short" else size, "fairPrice": fair, "fairSource": source, "closePrice": close,
                     "entryPrice": portfolio._num(p.get("averageEntryPrice"), 0), "expiresAt": None,
                     "closable": closable, "reason": reason, "side": side, "raw": p})
    return rows


def _entry(balance, account, rows):
    """What the account is worth, split so it adds up to Ondo's equity (`marginBalance`): each position is its
    margin plus its unrealised profit or loss (never below 0), and `freeUsd` is the rest, resting orders' margin
    included. Ondo's withdrawal fee comes on top of a withdrawal, so it is not taken off. An account with no
    position and no more than the fee is held as dust."""
    equity = max(ondo.D(balance.get("marginBalance") or 0), Decimal(0))
    values = [ondo.D(str(r["valueUsd"])) for r in rows]
    total = sum(values, Decimal(0))
    if total > equity:
        values = [ondo._floor(v * equity / total, CENT) for v in values] if total > 0 else values
        total = sum(values, Decimal(0))
    free = max(equity - total, Decimal(0)).quantize(CENT)
    held = []
    fee = ondo.D(account.get("withdrawalFeeUSD") or 0)
    if not rows and CENT <= free <= fee:
        held.append({"key": "dust", "title": DUST_TITLE, "valueUsd": float(free)})
        free = Decimal(0)
    return float(free), [float(v) for v in values], held


def close_out(address, fetch=None, book=None, now=None):
    """The one reading `portfolio` and `precheck` both print. None when this butler holds no Ondo account for
    the wallet; raises portfolio.Failure when Ondo cannot be read. Money in transit is read first, so a transfer
    that lands between the reads is never counted twice. `freeUsd` plus the positions' `valueUsd` is the
    account's equity; money still moving is `moves`, and `inTransitUsd` is what of it has not landed."""
    fetch = fetch or portfolio.session_fetch(address)
    if fetch is None:
        if ondo.transit_records(address):
            raise portfolio.Failure("NO_CREDENTIAL", "money was sent to or from Ondo for this wallet, but this "
                                                      "butler holds no sign-in for it")
        return None
    moving = in_transit(address, fetch, now)
    balance = portfolio.get_balances(fetch)
    positions = [p for p in portfolio.get_positions(fetch)
                 if p.get("direction") in ("long", "short") and ondo.D(p.get("netQuantity") or 0) != 0]
    orders = portfolio.get_open_orders(fetch)
    account = fetch("/v1/account") or {}
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        raise portfolio.Failure("UNEXPECTED", "too many positions or orders to list")
    rows = position_rows(positions, book or ondo._book)
    free, values, held = _entry(balance, account, rows)
    for row, value in zip(rows, values):
        row["valueUsd"] = value
    moves = moves_of(moving["items"])
    view = {"freeUsd": free,
            "inTransitUsd": round(sum(m["usd"] for m in moves if "deliveredAt" not in m), 2),
            "positions": [{k: v for k, v in r.items() if k not in ("reason", "side", "raw")} for r in rows],
            "orders": [{"key": str(o["orderId"]), "title": ondo._order_line(o), "reservedUsd": None} for o in orders],
            "held": held, "holdUntil": None, "moves": moves}
    sent_to = ondo.deposit_to(address)
    if sent_to:
        view["depositTo"] = sent_to
    view["steps"] = steps(view, moving["items"], [r["reason"] for r in rows if not r["closable"] and r["reason"]])
    view.update({"_balance": balance, "_positions": positions, "_orders": orders, "_account": account})
    return view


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
                          "closable": p["closable"]} for p in view["positions"]],
           "steps": view["steps"], "moves": view["moves"]}
    if view["held"]:
        out["held"] = view["held"]
    if view.get("depositTo"):
        out["depositTo"] = view["depositTo"]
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


# A copy Stop's key: its orders' labels start with the label bevo-server sanctions the exit by
# (`cp-` and the first 20 hex of the key's sha256), so the verifier knows them for the exit's.
COPY_EXIT_PREFIX = "copyexit:"


def _label(key, stamp, part, n=1):
    if key is None:
        return f"teardown-{stamp}-{part}"
    base = "cp-" + hashlib.sha256(key.encode()).hexdigest()[:20] if key.startswith(COPY_EXIT_PREFIX) else key
    label = f"{base}-{part}-{n}"
    if len(label) > LABEL_MAX:
        label = f"{hashlib.sha256(key.encode()).hexdigest()[:24]}-{part}-{n}"
    return label[:LABEL_MAX]


def _close_label(address, key, stamp, name):
    if key is None:
        return _label(None, stamp, name), None
    for n in range(1, ATTEMPTS_MAX + 1):
        label = _label(key, stamp, name, n)
        order = ondo._order_by_key(address, ondo._client_id(label))
        if order is None:
            return label, None
        if str(order.get("status") or "").lower() in LIVE_ORDER_STATES:
            return None, "a close placed under this key is still open at Ondo"
    return None, f"{ATTEMPTS_MAX} closes were already placed under this key"


def _withdrawal_usd(address, rec, got, rows):
    if rec:
        return ondo.D(rec["usd"])
    for field in ("amount", "size"):
        if got.get(field) not in (None, ""):
            return abs(ondo.D(got[field]))
    if got.get("withdrawal_id"):
        if rows[0] is None:
            rows[0] = ondo.call(address, "GET", "/v1/wallet/withdrawals") or []
        row = next((w for w in rows[0] if str(w.get("withdrawal_id")) == str(got["withdrawal_id"])), None)
        if row:
            return abs(ondo.D(row.get("size") or 0))
    return Decimal(0)


def _key_withdrawals(address, key, stamp, remote=True):
    records = {r["ref"]: r for r in ondo.transit_records(address) if r.get("kind") == "withdrawal"}
    rows = [None]
    sent, still_open, free_label = Decimal(0), False, None
    for n in range(1, ATTEMPTS_MAX + 1):
        label = _label(key, stamp, "withdraw", n)
        rec = records.get(ondo._client_id(label))
        if not remote:
            if rec is None:
                break
            sent += ondo.D(rec["usd"])
            continue
        try:
            got = ondo.call(address, "POST", "/v1/get_withdrawal_status",
                            {"customer_withdrawal_id": ondo._client_id(label)}) or {}
        except ondo.ApiError as e:
            if "not_found" not in e.code:
                raise
            got = None
        if got is None or not got.get("withdrawal_id"):
            if rec is not None and stamp - float(rec.get("at") or 0) <= NEVER_SENT_S:
                sent += ondo.D(rec["usd"])
                still_open = True
                continue
            free_label = label
            break
        state = ondo.transfer_status(got.get("withdrawal_status"))
        if state in BAD_STATES:
            continue
        sent += _withdrawal_usd(address, rec, got, rows)
        if state not in OK_STATES:
            still_open = True
    if remote and not still_open:
        if rows[0] is None:
            rows[0] = ondo.call(address, "GET", "/v1/wallet/withdrawals") or []
        still_open = any(ondo.transfer_status(w.get("status")) not in SETTLED for w in rows[0])
    return {"sent": float(sent), "open": still_open, "next": free_label}


def _finish(out, sent, history=None):
    out["empty"] = not out["pending"] and all(k["reason"] == "below_minimum" for k in out["kept"])
    out["withdrawalSent"] = round(sent + (history["sent"] if history else 0.0), 6)
    return out


def done_nothing(everything):
    return {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": [],
            "empty": True, "withdrawalSent": 0}


def withdraw(address, everything, now=time.time, key=None):
    if key is not None and not KEY_RE.fullmatch(key):
        raise ondo.Refused("--idempotency-key is 1 to 96 letters, digits, `:`, `_` or `-`")
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    # Teardown runs outside the duty's own session: the wallet still signs as the duty, by itself.
    ondo.IN_DUTY = True
    ondo.KEYS_PERSIST = False
    ondo._vault = _memory_vault(ondo._vault)
    if not ondo._session(address).get("termsAccepted"):
        return _finish(out, 0.0, _key_withdrawals(address, key, stamp, remote=False) if key else None)

    live = ondo._live_orders(address)
    if live:
        got = ondo.cancel_many(address, False, None, [o["orderId"] for o in live], _label(key, stamp, "cancel"))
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
        label, waiting = _close_label(address, key, stamp, name)
        if label is None:
            out["kept"].append({"key": name, "title": f"{title}: {waiting}"[:200], "valueUsd": value,
                                "reason": "close_failed"})
            continue
        bound = worst_price(row["side"], abs(row["size"]), row["fairPrice"])
        try:
            done = ondo.close_position(address, name, None, None, label, worst=bound)
        except ondo.Refused as e:
            closed = "nobody is quoting" in str(e) or "closed" in str(e).lower()
            out["kept"].append({"key": name, "title": f"{title}: {e}"[:200], "valueUsd": value,
                                "reason": "not_closable" if closed else "close_failed"})
            continue
        if done.get("replayed"):
            out["kept"].append({"key": name, "title": f"{title}: a close was already placed under this key"[:200],
                                "valueUsd": value, "reason": "close_failed"})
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

    history = _key_withdrawals(address, key, stamp) if key else None
    if out["pending"]:
        return _finish(out, 0.0, history)

    account = ondo.call(address, "GET", "/v1/account")
    sendable, free = _sendable(ondo.call(address, "GET", "/v1/perps/balance"), account)
    if everything and out["kept"]:
        if sendable > 0:
            out["pending"].append({"key": "cash", "title": CASH_ONCE_TITLE, "valueUsd": float(sendable),
                                   "approvalId": None})
        return _finish(out, 0.0, history)
    if sendable <= 0:
        if free >= CENT:
            out["kept"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": _usd(free), "reason": "below_minimum"})
        return _finish(out, 0.0, history)
    cash = {"key": "cash", "title": "USDC to this wallet on Ethereum", "valueUsd": float(sendable)}
    if history and history["open"]:
        out["pending"].append({**cash, "title": WAIT_TITLE, "approvalId": None})
        return _finish(out, 0.0, history)
    if history and history["next"] is None:
        out["kept"].append({**cash, "title": f"{ATTEMPTS_MAX} withdrawals were already filed under this key",
                            "reason": "refused"})
        return _finish(out, 0.0, history)
    label = history["next"] if history else _label(None, stamp, "withdraw")
    try:
        got = ondo.withdraw(address, ondo._text(sendable), None, label)
    except ondo.Refused as e:
        out["kept"].append({**cash, "title": f"{cash['title']}: {e}"[:200], "reason": "refused"})
        return _finish(out, 0.0, history)
    if got.get("replayed"):
        out["pending"].append({**cash, "title": WAIT_TITLE, "approvalId": None})
        return _finish(out, 0.0, history)
    if got.get("needsApproval"):
        # The duty's wallet did not sign by itself, so nothing was sent and the money is still at Ondo.
        out["kept"].append({**cash, "title": f"{cash['title']}: the wallet did not sign by itself", "reason": "refused"})
        return _finish(out, 0.0, history)
    out["moved"].append({**cash, "txHash": str(got["txid"]) if got.get("txid") else None})
    return _finish(out, float(sendable), history)


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise ondo.Refused("the command is precheck or withdraw")
    cmd, address, mode, key, i = argv[0], None, None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg == "--idempotency-key" and cmd == "withdraw" and key is None and i + 1 < len(argv):
            key, i = argv[i + 1], i + 1
            if not KEY_RE.fullmatch(key):
                raise ondo.Refused("--idempotency-key is 1 to 96 letters, digits, `:`, `_` or `-`")
        elif arg != "--json":
            raise ondo.Refused(f"unknown argument {arg}")
        i += 1
    # The Butler asks about a duty's Solana wallet too; Ondo has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all", key
    if cmd == "withdraw" and key is not None and address is None and mode is None:
        # An older copy program runs the exit with its key alone: the pinned wallet, everything.
        address, mode = os.environ.get("BEVO_SIGNER_ADDRESS"), "--all"
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise ondo.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise ondo.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise ondo.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, address.lower(), mode == "--all", key


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        legacy = "--idempotency-key" in argv and "--address" not in argv
        cmd, address, everything, key = _args(argv)
        if address is None:
            out = _empty() if cmd == "precheck" else done_nothing(everything)
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything, key=key)
        if cmd == "withdraw" and address and key and key.startswith(COPY_EXIT_PREFIX) and out.get("empty"):
            # The copy's next setup leaves the withdrawal coming home in the wallet alone.
            ondo._write_private(os.path.join(ondo.HOME, "copy-exited-%s.json" % address.lower()), {"at": time.time()})
        if legacy and cmd == "withdraw":
            out = {"ok": True, **out, "holdUntil": None}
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
