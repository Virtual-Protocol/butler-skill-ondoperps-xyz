"""Open one Ondo Perps position from the duty's wallet, close it at the owner's target or stop, then finish.

Setup starts the moment the program does (the owner's funding card approved), not on the
first tick: the wallet signs in to Ondo, and when the account is short of the margin it sends
one deposit and waits for the credit. Then it quotes the owner's numbers fresh and opens at
the market. Every tick after that reads the position and closes all of it once its result
reaches TAKE_PROFIT_PCT (or falls to -STOP_LOSS_PCT), and finishes with one note.

Every open and close carries its own key. An answer that is not a clear success is looked up
at Ondo by that key (`order --key`) before anything is sent again, so one open never becomes
two. The deposit is sent once; a send the wallet could not cover yet is tried again later.

Settings: ONDO_SCRIPTS, MARKET, SIDE, MARGIN_USD, LEVERAGE, TAKE_PROFIT_PCT, PCT_OF,
STOP_LOSS_PCT, DEPOSIT_USD.
"""

import json
import math
import os
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

SCRIPTS = str(PARAMS.get("ONDO_SCRIPTS") or "").rstrip("/")
HELPER = SCRIPTS + "/ondo.py"
MARKET = str(PARAMS.get("MARKET") or "").strip()
SIDE = str(PARAMS.get("SIDE") or "").strip().lower()
PCT_OF = str(PARAMS.get("PCT_OF") or "").strip().lower()

# Ondo credits a little less than is sent (the bridge keeps under 1%), and the open's fee comes
# out of the same balance, so the default deposit carries this much over the margin.
DEPOSIT_OVER_MARGIN = 1.03
HELPER_TIMEOUT_S = 240
TRADE_TIMEOUT_S = 300
SETTLE_WAIT_S = 20
CREDIT_WAIT_S = 90 * 60
OPEN_REFUSALS_LIMIT = 5
UNCLEAR_LIMIT = 10
UNCLEAR = "no clear answer from the Ondo helper"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def cents_up(value):
    return math.ceil(round(value * 100, 6)) / 100


def plain(value):
    """A figure as the helper takes it: 0.00012, never 1.2e-04."""
    text = repr(float(value))
    if "e" in text or "E" in text:
        text = ("%.12f" % float(value)).rstrip("0").rstrip(".")
    return text


MARGIN = num(PARAMS.get("MARGIN_USD"))
LEVERAGE = num(PARAMS.get("LEVERAGE"))
TAKE_PROFIT = num(PARAMS.get("TAKE_PROFIT_PCT"))
STOP_LOSS = num(PARAMS.get("STOP_LOSS_PCT"))
DEPOSIT = num(PARAMS.get("DEPOSIT_USD")) or (cents_up(MARGIN * DEPOSIT_OVER_MARGIN) if MARGIN else None)


def key_for(kind, n):
    # Ondo takes a client order id of at most 64 characters; a duty id is a 36-character uuid.
    return "ot:%s:%s:%d" % (bevo.SERVICE_ID, kind, n)


def ondo(*args):
    """One helper command -> (answer, None) on exit 0, else (None, why).

    `why` is the helper's own `error:` line, or UNCLEAR when nothing readable came back. Even
    an `error:` line can follow a request Ondo received, so an open or close is never judged
    on it: it is looked up by its key."""
    r = bevo.run(["python3", HELPER, *args], timeout=HELPER_TIMEOUT_S)
    if r.exit_code == 0 and isinstance(r.raw, dict):
        return r.raw, None
    if r.exit_code == 1:
        for line in reversed((r.stderr or "").splitlines()):
            if line.startswith("error: "):
                return None, line[len("error: "):].strip()[:300]
    return None, UNCLEAR


def unclear(what, why):
    """A read with no clear answer: wait for the next tick, and fail only once it keeps happening."""
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, why, n))
    if n >= UNCLEAR_LIMIT:
        bevo.fail("%s: %s, %d checks in a row" % (what, why, n))
    bevo.status("unclear")


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Ondo helper is not at %s" % (HELPER if SCRIPTS else "ONDO_SCRIPTS (empty)")
    if not MARKET:
        return "MARKET is empty"
    if SIDE not in ("long", "short"):
        return "SIDE is long or short"
    if PCT_OF not in ("margin", "price"):
        return "PCT_OF is margin or price"
    if MARGIN is None or MARGIN < 1:
        return "MARGIN_USD is at least 1"
    if LEVERAGE is None or LEVERAGE < 1 or LEVERAGE != int(LEVERAGE):
        return "LEVERAGE is a whole number of at least 1"
    if TAKE_PROFIT is None or TAKE_PROFIT <= 0:
        return "TAKE_PROFIT_PCT is above 0"
    if STOP_LOSS is not None and STOP_LOSS <= 0:
        return "STOP_LOSS_PCT is above 0"
    if DEPOSIT is None or DEPOSIT < MARGIN:
        return "DEPOSIT_USD is at least MARGIN_USD"
    return None


def signed_in():
    if bevo.state.get("ready"):
        return True
    st, why = ondo("status")
    if st is None:
        if why == UNCLEAR:
            unclear("Ondo status", why)
        else:
            bevo.fail("Ondo status: %s" % why)
        return False
    if st.get("walletScope") and not bevo.state.get("scope"):
        bevo.state["scope"] = st["walletScope"]
        if st["walletScope"] == "main":
            bevo.notify("main_wallet")
    action = st.get("action")
    if action == "ready":
        bevo.state["ready"] = True
        return True
    args = ["login", "--accept-terms"] if action == "open-account" else ["login"]
    got, why = ondo(*args)
    if got is None:
        bevo.fail("Ondo sign-in: %s" % why)
        return False
    if got.get("done"):
        bevo.state["ready"] = True
        bevo.log("signed in to Ondo; withdrawal address %s" % got.get("withdrawalAddress"))
        return True
    if got.get("needsApproval"):
        # The main wallet's sign-in is always the owner's card; the same `login` finishes it.
        bevo.status("sign_in_card")
        return False
    bevo.fail("Ondo sign-in answered neither done nor a card")
    return False


def send_deposit():
    """The one deposit: deposit-plan's address, then an acp send to it on Ethereum."""
    attempt = int(bevo.state.get("deposit_try") or 0)
    pending = bevo.state.get("deposit_pending") or {"amount": "%.2f" % DEPOSIT, "key": key_for("deposit", attempt)}
    bevo.state["deposit_pending"] = pending
    plan, why = ondo("deposit-plan", "--amount", pending["amount"])
    if plan is None:
        bevo.fail("Ondo deposit address: %s" % why)
        return
    address = str(plan.get("depositAddress") or "")
    if not address.startswith("0x") or len(address) != 42 or plan.get("chainId") != 1:
        bevo.fail("Ondo deposit address: the plan named no Ethereum address")
        return
    r = bevo.run(
        ["acp", "trade", "--token-in", "usdc", "--amount-in", pending["amount"], "--token-out", "usdc",
         "--chain-out", "1", "--recipient", address, "--idempotency-key", pending["key"]],
        timeout=TRADE_TIMEOUT_S,
    )
    answer = r.raw if isinstance(r.raw, dict) else {}
    status, code = answer.get("status"), answer.get("code")
    bevo.log("deposit %s USDC: ok=%s status=%s code=%s" % (pending["amount"], r.ok, status, code))
    if r.ok is None or status in ("unknown_outcome", "not_found"):
        bevo.status("depositing")  # the same key and amount go again next tick
        return
    if answer.get("executed") or answer.get("asked") or r.ok or status == "accepted" or code == "IDEMPOTENT_IN_FLIGHT" \
            or status == "unknown" or code == "IDEMPOTENT_UNKNOWN_OUTCOME":
        bevo.state.update(deposit_pending=None, deposit_key=pending["key"], deposit_amount=pending["amount"],
                          deposit_at=time.time())
        bevo.status("depositing")
        return
    bevo.state["deposit_pending"] = None
    if code in ("pocket_pending", "pocket_empty", "wallet_short", "INSUFFICIENT_FUNDS"):
        # Nothing was filed: the funding card's USDC has not reached the wallet yet.
        bevo.state["deposit_try"] = attempt + 1
        bevo.status("waiting_funds")
        return
    bevo.done("deposit_failed", why=r.message or status or code or "refused")


def deposit_or_wait(quote):
    """The account is short of this open. Deposit once, then wait for Ondo's credit."""
    key = bevo.state.get("deposit_key")
    if not key:
        send_deposit()
        return
    fate = bevo.settled(key, route="trade", wait=SETTLE_WAIT_S, again=True)
    if fate == "approval":
        bevo.status("deposit_card")
        return
    if fate == "again":
        bevo.state.update(deposit_key=None, deposit_try=int(bevo.state.get("deposit_try") or 0) + 1)
        bevo.status("waiting_funds")
        return
    if fate == "dropped":
        bevo.done("deposit_failed", why=bevo.failure(key, route="trade") or "declined")
        return
    if fate == "waiting":
        bevo.status("depositing")
        return
    if fate in ("executed", "unknown") and not bevo.state.get("deposit_told"):
        bevo.state["deposit_told"] = True
        bevo.notify("deposited", amount=num(bevo.state.get("deposit_amount")), quiet=True)
    if time.time() - float(bevo.state.get("deposit_at") or time.time()) > CREDIT_WAIT_S:
        need = (num(quote.get("margin_usd")) or 0) + (num(quote.get("fee_usd")) or 0)
        bevo.done("short", available=num(quote.get("available_usd")), need=round(need, 2))
        return
    bevo.status("crediting")


def try_open():
    quote, why = ondo("quote", "--market", MARKET, "--side", SIDE, "--margin", plain(MARGIN),
                      "--leverage", str(int(LEVERAGE)))
    if quote is None:
        if why == UNCLEAR:
            unclear("Ondo quote", why)
        else:
            bevo.fail("Ondo quote: %s" % why)
        return
    bevo.state["unclear"] = 0
    name = quote.get("market") or MARKET
    held = ((quote.get("account") or {}).get("positions")) or []
    if any(p.get("market") == name for p in held):
        # Only on the owner's main wallet: a position this duty did not open is never added to.
        bevo.done("already_holding", market=name)
        return
    available = num(quote.get("available_usd"))
    need = (num(quote.get("margin_usd")) or 0) + (num(quote.get("fee_usd")) or 0)
    if not quote.get("tradeable"):
        if available is not None and need > available:
            deposit_or_wait(quote)
            return
        bevo.log("not tradeable now: %s" % "; ".join(str(r) for r in quote.get("reasons") or []))
        bevo.status("not_open")
        return
    n = int(bevo.state.get("open_try") or 0)
    pending = {"key": key_for("open", n), "market": name, "leverage": int(quote.get("leverage") or LEVERAGE)}
    bevo.state["open_pending"] = pending
    answer, why = ondo("open", "--market", name, "--side", SIDE, "--size", plain(quote["size"]),
                       "--leverage", str(pending["leverage"]), "--worst-price", plain(quote["worst_price"]),
                       "--key", pending["key"])
    if answer is not None and answer.get("needsApproval"):
        bevo.done("needs_auto")
        return
    if answer is not None and answer.get("done"):
        take_open(answer, pending)
        return
    bevo.state["open_pending"] = {**pending, "why": why}
    check_open()


def take_open(row, pending):
    filled = num(row.get("filledSize")) or 0
    status = str(row.get("status") or "")
    if status in ("open", "pending", "untriggered"):
        bevo.status("opening")  # an IOC not settled yet: `order --key` on the next tick
        return
    bevo.state.update(open_pending=None, unclear=0)
    if filled <= 0:
        # Nobody traded inside the price bound: nothing is held. A new quote and key next tick.
        bevo.state["open_try"] = int(bevo.state.get("open_try") or 0) + 1
        bevo.status("retrying")
        return
    price = num(row.get("avgFillPrice")) or num(row.get("price"))
    position = row.get("position") if isinstance(row.get("position"), dict) else {}
    bevo.state["opened"] = {"market": pending["market"], "size": filled, "price": price,
                            "leverage": pending["leverage"], "at": time.time()}
    worth = round(filled * price, 2) if price else None
    bevo.notify("opened", size=filled, price=price, position=worth,
                margin=round(worth / pending["leverage"], 2) if worth else None,
                liq=num(position.get("liquidationPrice")))
    bevo.status("holding", pct=0)


def check_open():
    """What an open under the pending key did, asked of Ondo by that key."""
    pending = bevo.state["open_pending"]
    row, why = ondo("order", "--key", pending["key"])
    if row is None:
        unclear("Ondo order %s" % pending["key"], why)
        return
    if row.get("found"):
        take_open(row, pending)
        return
    refusals = int(bevo.state.get("open_refusals") or 0) + 1
    bevo.state.update(open_pending=None, unclear=0, open_refusals=refusals,
                      open_try=int(bevo.state.get("open_try") or 0) + 1)
    reason = pending.get("why") or "refused"
    bevo.log("open %s placed nothing: %s" % (pending["key"], reason))
    if refusals >= OPEN_REFUSALS_LIMIT:
        bevo.done("open_failed", why=reason[:120])
        return
    bevo.status("retrying")


def result_pct(pos):
    if PCT_OF == "price":
        entry, mark = num(pos.get("entryPrice")), num(pos.get("markPrice"))
        if not entry or mark is None:
            return None
        move = (mark - entry) / entry * 100
        return move if SIDE == "long" else -move
    entry, size = num(pos.get("entryPrice")), num(pos.get("size"))
    lev = num(pos.get("leverage")) or float(bevo.state["opened"]["leverage"])
    pnl = num(pos.get("unrealizedPnlUsd"))
    if not entry or not size or pnl is None:
        return None
    return pnl / (entry * abs(size) / lev) * 100


def send_close(pos):
    opened = bevo.state["opened"]
    n = int(bevo.state.get("close_try") or 0)
    pending = {"key": key_for("close", n)}
    bevo.state["close_pending"] = pending
    args = ["close", "--market", opened["market"], "--key", pending["key"]]
    if bevo.state.get("scope") == "main":
        # On the owner's own account, only what this duty opened.
        args += ["--size", plain(min(abs(num(pos.get("size")) or 0), float(opened["size"])))]
    answer, why = ondo(*args)
    if answer is not None and answer.get("needsApproval"):
        bevo.done("needs_auto")
        return
    if answer is not None and answer.get("done"):
        take_close(answer)
        return
    bevo.log("close %s: %s" % (pending["key"], why))
    check_close()


def take_close(row):
    if str(row.get("status") or "") in ("open", "pending", "untriggered"):
        bevo.status("closing")
        return
    filled = num(row.get("filledSize")) or 0
    if filled > 0:
        closed = bevo.state.get("closed") or {"size": 0, "pnl": 0, "fee": 0}
        closed = {"size": closed["size"] + filled,
                  "pnl": closed["pnl"] + (num(row.get("realizedPnlUsd")) or 0),
                  "fee": closed["fee"] + (num(row.get("feeUsd")) or 0),
                  "price": num(row.get("avgFillPrice")) or closed.get("price")}
        bevo.state["closed"] = closed
    bevo.state.update(close_pending=None, unclear=0, close_try=int(bevo.state.get("close_try") or 0) + 1)
    if filled > 0 and not (num(row.get("stillOpen")) or 0) > 0 and row.get("stillOpen") is not None:
        finish_closed()
        return
    bevo.status("closing")  # the next tick reads what is left and closes it


def check_close():
    pending = bevo.state["close_pending"]
    row, why = ondo("order", "--key", pending["key"])
    if row is None:
        unclear("Ondo order %s" % pending["key"], why)
        return
    if row.get("found"):
        take_close(row)
        return
    bevo.state.update(close_pending=None, close_try=int(bevo.state.get("close_try") or 0) + 1)
    bevo.status("closing")


def finish_closed():
    closed = bevo.state.get("closed") or {}
    bevo.state["finished"] = True
    size, price = round(closed.get("size") or 0, 8), closed.get("price")
    pnl, fee = round(closed.get("pnl") or 0, 2), round(closed.get("fee") or 0, 2)
    bevo.log("closed at the %s" % bevo.state.get("closing"))
    if bevo.state.get("scope") == "main":
        bevo.done("closed_main", size=size, price=price, pnl=pnl, fee=fee)
    else:
        bevo.done("closed", size=size, price=price, pnl=pnl, fee=fee)


def watch():
    if bevo.state.get("close_pending"):
        check_close()
        return
    acct, why = ondo("account")
    if acct is None:
        if why == UNCLEAR:
            unclear("Ondo account", why)
        else:
            bevo.fail("Ondo account: %s" % why)
        return
    if acct.get("unreadable"):
        bevo.status("sign_in_card")
        return
    bevo.state["unclear"] = 0
    market = bevo.state["opened"]["market"]
    pos = next((p for p in acct.get("positions") or [] if p.get("market") == market), None)
    if pos is None:
        if bevo.state.get("closed"):
            finish_closed()
            return
        # Closed outside this duty: the owner, a stop of their own, or liquidation.
        bevo.done("gone", market=market)
        return
    if bevo.state.get("closing"):
        send_close(pos)
        return
    pct = result_pct(pos)
    if pct is None:
        unclear("the %s position's result" % market, "Ondo gave no entry or mark price")
        return
    if pct >= TAKE_PROFIT:
        bevo.state["closing"] = "target"
    elif STOP_LOSS is not None and pct <= -STOP_LOSS:
        bevo.state["closing"] = "stop"
    if bevo.state.get("closing"):
        bevo.log("closing %s at %.2f%%: %s" % (market, pct, bevo.state["closing"]))
        send_close(pos)
        return
    bevo.status("holding", pct=round(pct, 2))


def step():
    if bevo.state.get("finished"):
        return
    problem = settings_problem()
    if problem:
        bevo.done("bad_settings", why=problem)
        return
    if bevo.state.get("opened"):
        watch()
        return
    if not signed_in():
        return
    if bevo.state.get("open_pending"):
        check_open()
        return
    try_open()


# Set up at once: an hourly timer's first tick can be an hour after the owner approved.
step()

for tick in bevo.ticks():
    step()
