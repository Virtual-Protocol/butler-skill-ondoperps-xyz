"""Hold one market delta-neutral from the duty's own wallet: a position on Ondo Perps and the same
size the other way on Hyperliquid, so the price cancels out and what is left is Ondo's rewards.

Every tick starts from what the two accounts hold now and moves them toward where they should be.
Nothing is decided from what an earlier command answered, so a lost answer, a restart or a partial
fill is put right by the next read and never by sending something again blind.

  setup   the helper's `ready` signs in and deposits into Ondo; the same amount goes to Hyperliquid
  run     Ondo opens first (the thinner book) and Hyperliquid follows whatever Ondo holds
  close   Ondo closes and Hyperliquid follows it to nothing; the cash stays at the venues

While it runs it closes both sides at the loss limit, at the end date, or once the price has moved
far enough to take half of one side's margin. With WEEKLY_VOLUME_USD it also rests one order at
the top of Ondo's book, working the Ondo side between 80% and 100% of the hedge.

Once a side is open the program never ends itself with one still open: an order that was not
signed, a read that failed or a refusal is tried again on the next tick.

Settings: ONDO_SCRIPTS, MARKET, MARGIN_USD, LEVERAGE, ONDO_SIDE, MAX_LOSS_PCT, RUN_DAYS,
WEEKLY_VOLUME_USD, QUOTE_USD.
"""

import json
import math
import os
import random
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

DEPOSIT_OVER = 1.05      # each venue gets its margin plus this, for the bridge and the venue's fees
HL_MIN_USD = 15          # Hyperliquid opens or adds nothing smaller
MARGIN_LOST = 0.5        # close both once a move has taken this share of one side's margin
BAND_LOW = 0.8           # smart volume never takes the Ondo side under this share of the hedge
QUOTE_NEAR_BPS = 5       # a resting order further than this from the top of its side is replaced
QUOTE_MIN_USD = 40       # 60% of it, the smallest order rested, is still over HL_MIN_USD
SETUP_WAIT_S = 3 * 3600  # both venues funded by then, or it ends with nothing opened
WEEK_S = 7 * 86400
SETTLE_WAIT_S = 20
HELPER_TIMEOUT_S = 300
UNCLEAR_LIMIT = 10
OPEN_TRIES = 5           # Ondo opens that filled nothing before it gives up
HEDGE_TRIES = 3          # hedges Hyperliquid refused in a row before the Ondo side is closed too
UNCLEAR = "no clear answer from the Ondo helper"
NOT_SIGNED = "the duty's wallet did not sign it"
BASE, HYPERLIQUID = "8453", "1337"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def plain(value):
    """A figure as a command takes it: 20, 0.00012, never 20.0 or 1.2e-04."""
    value = round(float(value), 8)
    if value == int(value):
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text:
        text = ("%.8f" % value).rstrip("0").rstrip(".")
    return text


def setting(name, default=None):
    value = num(PARAMS.get(name))
    return default if value is None else value


SCRIPTS = str(PARAMS.get("ONDO_SCRIPTS") or "").rstrip("/")
HELPER = SCRIPTS + "/ondo.py"
MARKET = str(PARAMS.get("MARKET") or "").strip().upper()
ONDO_MARKET = MARKET + "-USD.P"
ONDO_SIDE = str(PARAMS.get("ONDO_SIDE") or "short").strip().lower()
SIGN = 1 if ONDO_SIDE == "long" else -1  # sizes are signed, + is long; Hyperliquid holds the other way
MARGIN = setting("MARGIN_USD")
LEVERAGE = setting("LEVERAGE", 2)
MAX_LOSS = setting("MAX_LOSS_PCT", 3)
RUN_DAYS = setting("RUN_DAYS")
WEEKLY_VOLUME = setting("WEEKLY_VOLUME_USD")
QUOTE = setting("QUOTE_USD")
if QUOTE is None and WEEKLY_VOLUME is not None and MARGIN and LEVERAGE:
    QUOTE = max(QUOTE_MIN_USD, 0.05 * MARGIN * LEVERAGE)


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Ondo helper is not at %s" % (HELPER if SCRIPTS else "ONDO_SCRIPTS (empty)")
    if MARKET not in ("BTC", "ETH"):
        return "MARKET is BTC or ETH"
    if ONDO_SIDE not in ("long", "short"):
        return "ONDO_SIDE is long or short"
    if MARGIN is None or MARGIN < 50:
        return "MARGIN_USD is at least 50"
    if LEVERAGE != int(LEVERAGE) or not 1 <= LEVERAGE <= 5:
        return "LEVERAGE is a whole number from 1 to 5"
    if not 0 < MAX_LOSS < 100:
        return "MAX_LOSS_PCT is between 0 and 100"
    if RUN_DAYS is not None and RUN_DAYS <= 0:
        return "RUN_DAYS is above 0"
    if WEEKLY_VOLUME is None:
        return "QUOTE_USD goes with WEEKLY_VOLUME_USD" if QUOTE is not None else None
    if WEEKLY_VOLUME <= 0:
        return "WEEKLY_VOLUME_USD is above 0"
    if QUOTE < QUOTE_MIN_USD:
        return "QUOTE_USD is at least %d" % QUOTE_MIN_USD
    if QUOTE > (1 - BAND_LOW) * MARGIN * LEVERAGE:
        return "an order of $%s is more than a fifth of the position: smart volume needs a bigger one" % plain(QUOTE)
    return None


def next_step():
    """A number no earlier order of this duty carried, saved before the order it names is sent."""
    n = int(bevo.state.get("n") or 0) + 1
    bevo.state["n"] = n
    return n


def unclear(what, why):
    """No clear answer: do nothing this tick. Returns None."""
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, why, n))
    if n % UNCLEAR_LIMIT == 0:
        # Told once in ten, never every tick: failures in a row pause a duty, and a paused duty
        # watches neither side.
        bevo.fail("%s: %s, %d checks in a row" % (what, why, n))
    bevo.status("unclear")
    return None


def ondo(*args):
    """One helper command -> (answer, None) on exit 0, else (None, why): the helper's own `error:`
    line, NOT_SIGNED, or UNCLEAR when nothing readable came back."""
    r = bevo.run(["python3", HELPER, *[str(a) for a in args]], timeout=HELPER_TIMEOUT_S)
    if r.exit_code == 0 and isinstance(r.raw, dict):
        # Still asking for an approval: nothing happened at Ondo.
        return (None, NOT_SIGNED) if r.raw.get("needsApproval") else (r.raw, None)
    if r.exit_code == 1:
        for line in reversed((r.stderr or "").splitlines()):
            if line.startswith("error: "):
                return None, line[len("error: "):].strip()[:300]
    return None, UNCLEAR


def send_ondo(kind, *args):
    """One order or cancel to Ondo under a key of its own. Its answer decides nothing: the next
    read of the account does."""
    # Ondo takes a client order id of at most 64 characters; a duty id is a 36-character uuid.
    got, why = ondo(*args, "--key", "dn:%s:%s:%d" % (bevo.SERVICE_ID, kind, next_step()))
    if got is None:
        bevo.state["ondo_why"] = why[:120]
        bevo.log("Ondo %s: %s" % (kind, why))


def read_ondo():
    """The Ondo account: what it is worth, this market's position and the orders resting on it.
    None when it cannot be read: an unreadable account is never taken for an empty one."""
    got, why = ondo("account")
    equity = num((got or {}).get("equityUsd"))
    if equity is None:
        return unclear("Ondo account", why or "not readable")
    size, mark = 0.0, None
    for p in got.get("positions") or []:
        if p.get("market") == ONDO_MARKET:
            size, mark = num(p.get("size")), num(p.get("markPrice"))
            if size is None or not mark:
                return unclear("Ondo position", "no size or price")
            size = abs(size) if p.get("side") == "long" else -abs(size)
    resting = [o for o in got.get("openOrders") or []
               if o.get("market") == ONDO_MARKET and o.get("triggerPrice") is None]
    return {"equity": equity, "size": size, "mark": mark, "resting": resting}


def read_hyperliquid():
    """(what the duty wallet's Hyperliquid account is worth, this market's position), or None."""
    r = bevo.run(["acp", "trade", "hl-status", "--json"], timeout=60)
    raw = r.raw if r.exit_code == 0 and isinstance(r.raw, dict) else {}
    value = num(raw.get("accountValue"))
    # An answer with no `wallet` is the owner's main account, which this duty never trades.
    if value is None or not raw.get("wallet"):
        return unclear("Hyperliquid account", "not readable")
    size = 0.0
    for p in raw.get("positions") or []:
        if str(p.get("token") or "").upper() == MARKET:
            size = num(p.get("size"))
            if size is None:
                return unclear("Hyperliquid position", "no size")
    return value, size


def settle(wait=0):
    """Ask what became of the Hyperliquid orders. True once none is still out: until then nothing
    more is sent there, since a read of the account may not show them yet."""
    for done in bevo.orders.settle(wait=wait):
        if done.fate == "bought":
            bevo.state["hl_fails"] = 0
        elif done.fate in ("refused", "dropped"):
            bevo.state.update(hl_fails=int(bevo.state.get("hl_fails") or 0) + 1,
                              hl_why=str(done.reason or done.fate)[:120])
            bevo.log("Hyperliquid %s %s: %s" % (done.ref, done.fate, done.reason))
    out = bevo.orders.open
    return not (out.placed or out.queued)


def trade_ondo(kind, *args):
    """Send Ondo one order that fills now or not at all, then read the account again: what it holds
    afterwards is the answer, whatever the command said."""
    send_ondo(kind, *args)
    return read_ondo()


def follow(ondo_size, hl_size, mark):
    """Make Hyperliquid hold what Ondo holds, the other way. The only place that leg is traded."""
    gap = -ondo_size - hl_size
    if not gap or (ondo_size and abs(gap) * mark < HL_MIN_USD):
        return
    argv = ["acp", "trade", "--side", "long" if gap > 0 else "short", "--token", MARKET]
    if hl_size and (gap > 0) != (hl_size > 0):
        # Against what it holds: a reduce-only close in the asset, never past the position.
        argv += ["--size", plain(min(abs(gap), abs(hl_size))), "--reduce-only"]
    else:
        argv += ["--amount-usdc", plain(round(abs(gap) * mark, 2)), "--leverage", str(int(LEVERAGE))]
    bevo.orders.place("hedge:%d" % next_step(), argv)
    settle(SETTLE_WAIT_S)


def set_up():
    """True once Ondo and Hyperliquid each hold the margin. Ondo's deposit leaves the wallet first;
    Hyperliquid's is sent once it has, so the two never reach for the same dollars. Nothing is
    open yet, so this is the one phase that may end the duty."""
    state = bevo.state
    if not state.get("setup_at"):
        state["setup_at"] = time.time()
    late = time.time() - state["setup_at"] > SETUP_WAIT_S
    deposit = plain(round(MARGIN * DEPOSIT_OVER, 2))
    # The open's fee comes out of the same balance as its margin.
    need = plain(math.ceil(MARGIN * (1 + 0.001 * LEVERAGE) * 100) / 100)
    got, why = ondo("ready", "--need", need, "--deposit", deposit, "--key", "dn:%s:setup" % bevo.SERVICE_ID,
                    "--accept-terms")
    if got is None:
        if why == NOT_SIGNED:
            bevo.done("needs_auto")
        if why == UNCLEAR:
            unclear("Ondo setup", why)
        else:
            bevo.fail("Ondo setup: %s" % why)
        return False
    if got.get("walletScope") == "main":
        bevo.done("main_wallet")
    ready = got.get("status")
    if ready == "deposit_card" or bevo.orders.open.approval:
        bevo.done("needs_auto")  # a card is with the owner: this wallet does not sign by itself
    if ready in ("deposit_failed", "short") or (late and ready != "ready"):
        bevo.done("ondo_unfunded", why=got.get("why") or "Ondo had not credited the deposit in time")
    if ready not in ("signing_in", "withdrawal_address", "waiting_funds"):
        # Sent once, by its ref. From Base by name: left to choose, the route could take the USDC
        # that is on its way to Ondo through Ethereum.
        if bevo.orders.place("fund", ["acp", "trade", "--token-in", "usdc", "--amount-in", deposit, "--chain-in",
                                      BASE, "--token-out", "usdc", "--chain-out", HYPERLIQUID]) != "known":
            settle(SETTLE_WAIT_S)
        if state.get("hl_fails"):
            bevo.done("hl_unfunded", why=state.get("hl_why") or "the deposit was refused")
        hl = read_hyperliquid()
        if hl is None:
            return False
        if hl[0] >= MARGIN and ready == "ready":
            return True
        if hl[0] < MARGIN and late:
            bevo.done("hl_unfunded", why="Hyperliquid had not credited the deposit in time")
    state["unclear"] = 0
    bevo.status("funding")
    return False


def open_ondo():
    """The Ondo side, opened at the market inside the helper's price bound. Returns the account
    as it then stands, or None when it could not be read or nothing filled."""
    now = trade_ondo("open", "open", "--market", MARKET, "--side", ONDO_SIDE, "--margin", plain(MARGIN),
                     "--leverage", str(int(LEVERAGE)))
    if now is None or now["size"] * SIGN > 0:
        return now
    tries = int(bevo.state.get("open_tries") or 0) + 1
    bevo.state["open_tries"] = tries
    if tries >= OPEN_TRIES:
        bevo.done("open_failed", why=bevo.state.get("ondo_why") or "nothing filled inside the price bound")
    bevo.status("opening")
    return None


def quote(now, held, size):
    """Smart volume: one order resting at the top of Ondo's book, walking the Ondo side down to
    BAND_LOW of the hedge and back up. `follow` hedges whatever filled on the next tick."""
    state = bevo.state
    week = int((time.time() - state["started"]) // WEEK_S)
    if week != state.get("week"):
        if state.get("week") is not None:
            bevo.notify("week", volume=round(state["volume"]), target=WEEKLY_VOLUME, quiet=True)
        state.update(week=week, volume=0)
    # The Ondo side moved since the last tick only where a resting order filled.
    state.update(volume=state["volume"] + abs(held - state["last"]) * now["mark"], last=held)
    # Nothing rests once the week's volume is made, or while Hyperliquid is refusing the hedge.
    if state["volume"] >= WEEKLY_VOLUME or state.get("hl_fails"):
        if now["resting"]:
            send_ondo("cancel", "cancel", "--all", "--market", MARKET)
        return
    # Seeded by this duty and this step, so no two farms send the same size at the same moment.
    rng = random.Random("%s:%s" % (bevo.SERVICE_ID, state.get("n")))
    if not now["resting"]:
        bevo.sleep(rng.uniform(1, 20))
    book, why = ondo("market", "--market", MARKET)
    bid, ask, step = (num((book or {}).get(name)) for name in ("bid", "ask", "sizeStep"))
    if not bid or not ask or not step or bid >= ask:
        bevo.log("Ondo book: %s" % (why or "no two-sided price"))
        return
    if now["resting"]:
        def far(order):
            best = bid if order.get("side") == "buy" else ask
            return abs((num(order.get("price")) or 0) - best) > best * QUOTE_NEAR_BPS / 10000
        if any(far(order) for order in now["resting"]):
            send_ondo("cancel", "cancel", "--all", "--market", MARKET)
        return  # one order at a time: the next goes in on a tick that finds none resting
    amount = math.floor(QUOTE * rng.uniform(0.6, 1.0) / now["mark"] / step) * step
    can_shrink = held - amount >= BAND_LOW * size - 1e-9
    can_grow = held + amount <= size + 1e-9
    down = bool(state.get("down", True))
    if not (can_shrink if down else can_grow):
        down = not down
    if amount <= 0 or not (can_shrink if down else can_grow):
        return
    state["down"] = down
    price = plain(bid if down == (ONDO_SIDE == "short") else ask)  # the top of its own side, so it rests
    if down:
        send_ondo("quote", "close", "--market", MARKET, "--size", plain(amount), "--limit", price)
    else:
        send_ondo("quote", "open", "--market", MARKET, "--side", ONDO_SIDE, "--size", plain(amount),
                  "--leverage", str(int(LEVERAGE)), "--limit", price, "--post-only")


def run(now, hl):
    state = bevo.state
    value, hl_size = hl
    if state.get("base") is None:
        # What the two accounts are worth before anything opens: every fee and funding payment
        # after this shows up as a change in it, which is what the loss limit measures.
        state.update(base=round(now["equity"] + value, 2), started=time.time())
    held = now["size"] * SIGN
    if state.get("size") is None:
        if held <= 0:
            now = open_ondo()
            if now is None:
                return
            held = now["size"] * SIGN
        # What Ondo filled is the hedge's size, and its price is where a move is measured from.
        state.update(size=held, last=held, entry=now["mark"])
    size = state["size"]

    why = None
    if held <= 0:
        why = "gone"
    elif RUN_DAYS is not None and time.time() - state["started"] >= RUN_DAYS * 86400:
        why = "time"
    elif state["base"] - (now["equity"] + value) >= state["base"] * MAX_LOSS / 100:
        why = "loss"
    elif int(state.get("hl_fails") or 0) >= HEDGE_TRIES:
        why = "unhedged"
    elif abs(now["mark"] / state["entry"] - 1) * LEVERAGE >= MARGIN_LOST:
        why = "moved"
    if why:
        state.update(phase="close", why=why)
        close(now, hl)
        return

    follow(now["size"], hl_size, now["mark"])
    if not state.get("told") and abs(now["size"] + hl_size) * now["mark"] < HL_MIN_USD:
        state["told"] = True  # said once Hyperliquid is seen holding the other side
        worth = round(size * state["entry"], 2)
        bevo.notify("opened", side=ONDO_SIDE, size=size, price=state["entry"], position=worth,
                    margin=round(worth / LEVERAGE, 2))
    if WEEKLY_VOLUME is None:
        bevo.status("holding", size=held)
        return
    quote(now, held, size)
    bevo.status("quoting", volume=round(state["volume"]))


def close(now, hl):
    state = bevo.state
    value, hl_size = hl
    if now["resting"]:
        send_ondo("cancel", "cancel", "--all", "--market", MARKET)
    elif now["size"]:
        now = trade_ondo("close", "close", "--market", MARKET)
        if now is None:
            return
    if not now["size"] and not now["resting"] and not hl_size:
        finish(round(now["equity"] + value, 2))
    follow(now["size"], hl_size, now["mark"])
    checks = int(state.get("closing") or 0) + 1
    state["closing"] = checks
    if checks % UNCLEAR_LIMIT == 0:
        bevo.fail("still closing after %d checks: Ondo holds %s and Hyperliquid %s" %
                  (checks, plain(now["size"]), plain(hl_size)))
    bevo.status("closing")


def finish(value):
    """Both sides are flat. The cash stays at the two venues: deleting the duty brings it home."""
    why, result = bevo.state.get("why"), round(value - bevo.state["base"], 2)
    bevo.state["phase"] = "done"
    if why == "time":
        bevo.done("closed_time", value=value, result=result)
    elif why == "loss":
        bevo.done("closed_loss", value=value, result=result, limit=MAX_LOSS)
    elif why == "moved":
        bevo.done("closed_moved", value=value, result=result)
    elif why == "unhedged":
        bevo.done("closed_unhedged", value=value, result=result, why=bevo.state.get("hl_why") or "it was refused")
    else:
        bevo.done("closed_gone", value=value, result=result)


def step():
    phase = bevo.state.get("phase") or "setup"
    if phase == "done":
        return
    if phase == "setup":
        problem = settings_problem()
        if problem:
            bevo.done("bad_settings", why=problem)
    settled = settle()
    if phase == "setup":
        if not set_up():
            return
        phase = "run"
        bevo.state["phase"] = phase
    if not settled:
        unclear("Hyperliquid order", "still out")
        return
    now = read_ondo()
    hl = read_hyperliquid() if now is not None else None
    if hl is None:
        return
    bevo.state["unclear"] = 0
    if phase == "run":
        run(now, hl)
    else:
        close(now, hl)


# Set up at once: the first tick can be a minute after the owner approved.
step()

for tick in bevo.ticks():
    step()
