#!/usr/bin/env python3
"""Copy trading on Ondo Perps (`metadata.butler.copy`).

    copytrade.py copy-setup --idempotency-key <key> [--usd <amount>]   a copy duty: account and funding
    copytrade.py copy --action <json> --idempotency-key <key>          a copy duty: one copied order
    copytrade.py copy-watch [--cursor <cursor>]                        a duty or the verifier: read only
    copytrade.py copy-grant [--resume <pending>] [--signature <sig>]   the verifier: a read-only key

A copy leaves Ondo through `venue.py withdraw` under its stop's key. Every answer is one JSON
line: `{"ok": true, ...}`, or `{"ok": false, "error": {"code", "message"}}` with exit 1 (a read
failed: run it again) or 2 (refused).

Nothing here files a card. A copy trades on its account's API key; only `copy-setup` signs, as the
copy's own wallet, Ondo's sign-in and its withdrawal address. The verifier's key is one Ondo made
with no scopes: it reads the account and can neither trade, move money nor make keys (probed live,
2026-12-15).
"""
import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import zlib
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ondo  # noqa: E402
from ondo import D, ApiError, Refused  # noqa: E402

VENUE = ondo.COPY_VENUE
MARKET = "perps"
MIN_DEPOSIT_USD = ondo.COPY_MIN_USD
# A copy is ready once this much is free at Ondo: well under what any deposit of the minimum credits,
# and well over the withdrawal fee an exit leaves behind.
READY_FREE_USD = Decimal(5)
# How long a copy waits for its funding to reach its wallet before it gives up as below the minimum.
FUNDING_WAIT_S = 30 * 60
# Just after an exit emptied the account, what lands in the wallet is its withdrawal on its way home.
EXIT_HOLD_S = 600
DEPOSIT_TRIES = 3
# An open fills within this much of the leader's price and of Ondo's mid price, whichever guards more.
OPEN_BAND = Decimal("0.01")
# A close fills within this much of the mid price, wider for each time the server sends a missed close again.
CLOSE_BANDS = (Decimal("0.01"), Decimal("0.02"), Decimal("0.03"), Decimal("0.05"), Decimal("0.08"), Decimal("0.12"))
# What is kept back of the free margin, for Ondo's rounding of fees and margin.
MARGIN_SLACK = Decimal("0.01")
KEY_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")
GRANT_KEY_NAME = "Butler copy read-only"
GRANT_PURPOSE = "Ondo Perps sign-in, to make a read-only key for copy trading (it cannot trade, move or withdraw)"

# copy-watch
WATCH_MAX_EVENTS = 60
WATCH_CURSOR_MAX = 4096
WATCH_PAGE = 1000
WATCH_MAX_PAGES = 10
# Each read goes this far back past the cursor, for a fill Ondo lists a moment late.
WATCH_OVERLAP_MS = 2000
WATCH_FIRST_LOOKBACK_MS = 86400 * 1000
# A fill this recent may not show in the positions yet: a first read waits for it.
WATCH_QUIET_MS = 15000
# Positions that do not match the fills for this long are taken as they are, and read on from there.
WATCH_REBASE_S = 600
# A liquidation's fills land within this long of Ondo's record of it.
LIQUIDATION_WINDOW_MS = 120000
SETTLED_OK = ("SUCCESS", "COMPLETE", "COMPLETED", "CONFIRMED")
SETTLED_BAD = ("FAILURE", "FAILED", "CANCELLED", "CANCELED")


class Unreadable(Exception):
    code = "unreadable"


class NoCredential(Unreadable):
    code = "no_credential"


class RateLimited(Unreadable):
    code = "rate_limited"


def verifying():
    return os.environ.get("BEVO_VERIFY") == "1"


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def cents(d):
    return D(d).quantize(Decimal("0.01"), ROUND_FLOOR)


def num(value):
    try:
        return D(value if value not in (None, "") else 0)
    except Refused:
        return Decimal(0)


def ms_of(value):
    t = ondo._fill_time(value)
    return int(t * 1000) if t is not None else 0


def label_of(key):
    """The order label a copy's key sanctions (bevo-server's `shortLabel`): Ondo's client order id."""
    return "cp-" + hashlib.sha256(key.encode()).hexdigest()[:20]


class State:
    """A command's progress under its key, so a rerun resumes it."""

    def __init__(self, kind, key):
        self.path = os.path.join(ondo.HOME, "copy-%s-%s.json" % (kind, hashlib.sha256(key.encode()).hexdigest()[:32]))
        data = ondo._read_json(self.path) or {}
        self.data = data if data.get("key") == key else {"key": key}

    def save(self):
        ondo._write_private(self.path, self.data)


def exited_at(owner):
    """When an exit last emptied this wallet's account (`venue.py withdraw` under a key)."""
    return float((ondo._read_json(exit_mark(owner)) or {}).get("at") or 0)


def exit_mark(owner):
    return os.path.join(ondo.HOME, "copy-exited-%s.json" % owner.lower())


def copy_owner():
    """The copy duty's own wallet; refused outside a duty."""
    if not os.environ.get("BEVO_SERVICE_ID") or not ondo.IN_DUTY:
        raise Refused("copy commands run only inside a duty that has its own wallet; nothing was done")
    owner = ondo._owner(None)
    if ondo.ON_MAIN:
        raise Refused("this duty signs with the owner's main wallet; a copy runs only on its own wallet")
    return owner


# ---- copy-setup ----------------------------------------------------------------------

SETTING_UP = {"ready": False, "reason": "setting_up"}


def copy_setup(key, usd):
    """The copy's account at Ondo signed in, its withdrawal address added and its funding deposited,
    one step per run, resumed under the same key. `--usd` caps what moves; the key keeps the budget of
    its first run. Ready once the deposit is credited, and ready from then on."""
    if not KEY_RE.match(key or ""):
        raise Refused("--idempotency-key: 1 to 128 letters, digits, `:`, `_`, `.` or `-`")
    budget = None if usd is None else cents(ondo._positive(usd, "--usd")) if D(usd) > 0 else Decimal(0)
    ondo.COPYING = True
    owner = copy_owner()
    st = State("setup", key)
    s = st.data
    if s.get("ready"):
        return {"ready": True}
    if "budget" not in s:
        s["budget"] = None if budget is None else str(budget)
        st.save()
    budget = None if s["budget"] is None else D(s["budget"])
    if budget is not None and budget < MIN_DEPOSIT_USD:
        return {"ready": False, "fatal": "below_minimum"}
    now = time.time()
    if now - exited_at(owner) < EXIT_HOLD_S:
        return SETTING_UP
    if not s.get("first_at"):
        s["first_at"] = now
        st.save()
    if "amount" not in s:
        wallet = ondo._duty_wallet(owner)
        if wallet is None:
            raise Refused("this duty's own wallet is not listed by `bevo-wallet list`; nothing was done")
        cash = ondo._usdc_on(wallet, 8453) + ondo._usdc_on(wallet, 1)
        waiting = now - s["first_at"] < FUNDING_WAIT_S
        if budget is not None and cash < budget - MIN_DEPOSIT_USD and waiting:
            return SETTING_UP  # the rest of the copy's funding may still be on its way
        amount = cents(cash if budget is None else min(cash, budget))
        if amount < MIN_DEPOSIT_USD:
            return SETTING_UP if waiting else {"ready": False, "fatal": "below_minimum"}
        s["amount"] = str(amount)
        st.save()
    got = ondo.ready(owner, str(READY_FREE_USD), s["amount"], key, accept_terms=True)
    status = got.get("status")
    if status == "ready":
        s["ready"] = time.time()
        st.save()
        return {"ready": True}
    if status == "deposit_failed":
        s["failures"] = int(s.get("failures") or 0) + 1
        s["last_error"] = str(got.get("why") or "")[:200]
        st.save()
        if s["failures"] >= DEPOSIT_TRIES:
            return {"ready": False, "fatal": "deposit_failed"}
    return {**SETTING_UP, "stage": status}


# ---- copy: one copied order ---------------------------------------------------------

def skipped(reason, why=None):
    return {"status": "skipped", "reason": reason, **({"detail": str(why)[:200]} if why else {})}


def expired(at):
    if not isinstance(at, str):
        return False
    t = ondo._fill_time(at)
    return t is not None and time.time() > t


def mid_price(name):
    bids, asks = ondo._book(name)
    if not bids or not asks:
        return None
    return (bids[0][0] + asks[0][0]) / 2


def leverage_now(owner, name):
    rows = ondo.call(owner, "GET", "/v1/perps/leverage?market=" + ondo.urllib.parse.quote(name)) or []
    row = next((r for r in rows if r.get("market") == name), None)
    return int(num(row.get("leverage"))) if row else None


def executed(order):
    filled = num(order.get("filledSize"))
    cost = num(order.get("filledCost"))
    return {"status": "executed", "fill": {"quantity": float(filled), "amountUsd": float(round(cost, 6)),
                                           "price": float(round(cost / filled, 8)), "venueRef": str(order["orderId"])}}


def settle(owner, order):
    """An IOC answers before it has matched: read it once more."""
    if order.get("status") in ("pending", "open"):
        time.sleep(1)
        order = ondo.call(owner, "GET", f"/v1/perps/orders/{order['orderId']}")
    return order


def plan_order(owner, action, label):
    """(the order's body, None) or (None, a skip reason) for this copy's share of the action."""
    verb, side = action.get("verb"), action.get("side")
    inst = action.get("instrument") if isinstance(action.get("instrument"), dict) else {}
    size = action.get("size") if isinstance(action.get("size"), dict) else {}
    if verb not in ("open", "close") or side not in ("long", "short") or action.get("market", MARKET) != MARKET:
        return None, "unsupported"
    try:
        pair = ondo._pair(str(inst.get("positionKey") or inst.get("name") or ""))
    except Refused:
        return None, "unsupported"
    name = pair["market"]
    if ondo._open_now(pair, ondo._contracts().get(name, {})):
        return None, "price_unknown"
    mid = mid_price(name)
    if not mid:
        return None, "price_unknown"
    step, tick = D(pair["baseIncrement"]), D(pair["quoteIncrement"])
    held = next((p for p in ondo._positions(owner) if p["market"] == name), None)
    if verb == "close":
        fraction = num(size.get("positionFraction"))
        if size.get("basis") not in (None, "position") or not 0 < fraction <= 1:
            return None, "fraction_unknown"
        if not held or held["direction"] != side:
            return None, "nothing_held"
        have = abs(D(held["netQuantity"]))
        qty = have if fraction >= Decimal("0.999") else ondo._floor(have * fraction, step)
        if qty <= 0:
            return None, "below_minimum"
        retry = max(0, int(num(action.get("retry"))))
        band = CLOSE_BANDS[min(retry, len(CLOSE_BANDS) - 1)]
        order_side = "sell" if side == "long" else "buy"
        price = ondo._floor(mid * (1 - band), tick) if order_side == "sell" else ondo._ceil(mid * (1 + band), tick)
        return {"market": name, "side": order_side, "type": "limit", "price": ondo._text(price), "size": ondo._text(qty),
                "timeInForce": "IOC", "reduceOnly": True, "clientOrderId": label,
                "builderCode": ondo.BUILDER_NO_FEE}, None
    fraction = num(size.get("cashFraction"))
    if size.get("basis") not in (None, "cash") or not 0 < fraction <= 1:
        return None, "fraction_unknown"
    if held and held["direction"] != side:
        return None, "opposite_held"  # it would net as a close nobody asked for
    leader = action.get("leaderFill") if isinstance(action.get("leaderFill"), dict) else {}
    lead = num(leader.get("priceUsd") if leader.get("priceUsd") is not None else leader.get("price"))
    if not lead > 0:
        return None, "price_unknown"
    try:
        lev = min(int(num(inst.get("leverage"))), ondo._max_leverage(pair))
    except (TypeError, ValueError):
        lev = 0
    if lev < 1:
        return None, "unsupported"
    buy = side == "long"
    bound = min(lead * (1 + OPEN_BAND), mid * (1 + OPEN_BAND)) if buy else max(lead * (1 - OPEN_BAND), mid * (1 - OPEN_BAND))
    if (buy and bound < mid) or (not buy and bound > mid):
        return None, "price_off_mark"  # the market has moved past the leader's price by more than the band
    bound = ondo._floor(bound, tick) if buy else ondo._ceil(bound, tick)
    bal = ondo.call(owner, "GET", "/v1/perps/balance")
    free = max(num(bal.get("availableMargin")) - MARGIN_SLACK, Decimal(0))
    book = action.get("book") if isinstance(action.get("book"), dict) else {}
    # The share is of the copy's whole cash: Ondo's free margin plus the server's count of the copy
    # wallet's (and its other skills') cash. Only what is at Ondo can be spent.
    spend = fraction * (max(num(book.get("cashUsd")), Decimal(0)) + free)
    rate = D(pair.get("takerFee") or 0) + ondo._builder_fee_bps(lev) / 10000

    def contracts(cash):
        return ondo._floor(cash / (1 / D(lev) + rate) / bound, step)

    qty = contracts(min(spend, free))
    if qty <= 0:
        return None, "venue_cash_short" if contracts(spend) > 0 else "below_minimum"
    return {"market": name, "side": "buy" if buy else "sell", "type": "limit", "price": ondo._text(bound),
            "size": ondo._text(qty), "timeInForce": "IOC", "clientOrderId": label,
            "builderCode": ondo._builder_code(lev), "_leverage": lev}, None


def copy(action_text, key):
    """One copied action, sized to this copy and sent at most once under its key: Ondo's client order
    id is the key's label, so a rerun finds the order it sent rather than send another. An order
    nobody took is not sent again here; the server sends a missed close again as a new action."""
    ondo.COPYING = True
    if not KEY_RE.match(key or ""):
        raise Refused("--idempotency-key: 1 to 128 letters, digits, `:`, `_`, `.` or `-`")
    owner = copy_owner()
    st = State("copy", key)
    s = st.data

    def answer(out):
        s["outcome"] = out
        st.save()
        return out

    if s.get("outcome"):
        return s["outcome"]
    label = label_of(key)
    if s.get("sent_at"):
        found = ondo._order_by_key(owner, label)
        if found:
            found = settle(owner, found)
            return answer(executed(found) if num(found.get("filledSize")) > 0 else skipped("not_filled"))
    try:
        action = json.loads(action_text)
        if not isinstance(action, dict):
            raise ValueError
    except (TypeError, ValueError):
        return answer(skipped("unsupported"))
    if expired(action.get("expiresAt")):
        return answer(skipped("expired"))
    if not ondo._session(owner).get("termsAccepted"):
        return answer(skipped("not_ready"))
    body, reason = plan_order(owner, action, label)
    if reason:
        return answer(skipped(reason))
    lev = body.pop("_leverage", None)
    if lev is not None and leverage_now(owner, body["market"]) != lev:
        ondo.call(owner, "POST", "/v1/perps/leverage", {"market": body["market"], "leverage": str(lev)})
    s["sent_at"] = time.time()
    st.save()
    try:
        order = ondo.call(owner, "POST", "/v1/perps/orders", body)
    except ApiError as e:
        if body.get("reduceOnly") and e.code == "reduce_only_invalid_tif":
            body = {k: v for k, v in body.items() if k not in ("price", "timeInForce")}
            order = ondo.call(owner, "POST", "/v1/perps/orders", {**body, "type": "market"})
        elif e.status and 400 <= e.status < 500:
            # An earlier send that did arrive makes this one a duplicate: its order is the answer.
            found = ondo._order_by_key(owner, label)
            if found:
                found = settle(owner, found)
                return answer(executed(found) if num(found.get("filledSize")) > 0 else skipped("not_filled"))
            return answer(skipped("venue_cash_short" if "margin" in str(e).lower() else "not_filled", e))
        else:
            raise Unreadable(f"Ondo did not take the order clearly ({e}); the same key is run again")
    except Refused as e:
        # Never reached Ondo, or its answer was lost: the rerun looks the order up by its label first.
        raise Unreadable(f"the order may not have reached Ondo ({e}); the same key is run again")
    order = settle(owner, order)
    if num(order.get("filledSize")) > 0:
        return answer(executed(order))
    return answer(skipped("not_filled", "nobody traded inside the price bound"))


# ---- copy-watch: what Ondo says the wallet holds and did ---------------------------

def encode_cursor(body):
    text = "v1." + base64.urlsafe_b64encode(zlib.compress(json.dumps(body, separators=(",", ":")).encode())).decode()
    if len(text) > WATCH_CURSOR_MAX:
        raise Unreadable("the cursor would be longer than 4096 characters; nothing was read")
    return text


def decode_cursor(text):
    try:
        if not text.startswith("v1."):
            raise ValueError
        body = json.loads(zlib.decompress(base64.urlsafe_b64decode(text[3:])))
        if not isinstance(body, dict) or not isinstance(body.get("t"), int):
            raise ValueError
        return body
    except (ValueError, zlib.error, TypeError):
        raise Refused("--cursor is not one copy-watch gave")


def reader():
    """(wallet, fetch) for the wallet read: the verifier's key, or the duty's own. None when there is
    no Ondo account for it yet."""
    if verifying():
        wallet = os.environ.get("BEVO_VERIFY_WALLET") or ""
        if not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
            raise Refused("BEVO_VERIFY_WALLET must be a 0x address; nothing was read")
        try:
            cred = json.loads(os.environ.get("BEVO_VERIFY_CREDENTIAL") or "null") or {}
        except ValueError:
            cred = {}
        if cred.get("noAccount"):
            raise NoCredential("there was no Ondo account to grant a key on; run copy-grant again")
        if not (isinstance(cred.get("keyId"), str) and isinstance(cred.get("secret"), str)):
            raise NoCredential("no usable read-only key in BEVO_VERIFY_CREDENTIAL; run copy-grant")
        key = {"keyId": cred["keyId"], "secret": cred["secret"]}
        return wallet.lower(), lambda path: ondo._http("GET", path, api_key=key)
    if not os.environ.get("BEVO_SERVICE_ID"):
        raise Refused("copy-watch runs only inside a duty or the verifier; nothing was read")
    owner = ondo._owner(None)
    session = ondo._session(owner)
    if not session.get("termsAccepted") or not session.get("apiKey"):
        return owner, None
    return owner, lambda path: ondo.call(owner, "GET", path)


def fills_since(fetch, since_ms):
    """Every fill from `since_ms` on, newest first, read in pages back from now. More than
    WATCH_MAX_PAGES pages is a failed read, never a silent cut."""
    rows, seen, end = [], set(), None
    for _ in range(WATCH_MAX_PAGES):
        path = f"/v1/perps/fills?limit={WATCH_PAGE}&startTime={since_ms}" + (f"&endTime={end}" if end else "")
        page = fetch(path) or []
        if not isinstance(page, list):
            raise Unreadable("Ondo's fills answer is not a list")
        fresh = [r for r in page if r.get("id") not in seen]
        for r in fresh:
            seen.add(r.get("id"))
        rows += fresh
        if len(page) < WATCH_PAGE or not fresh:
            return rows
        end = min(ms_of(r.get("time")) for r in page)
    raise Unreadable(f"Ondo lists more than {WATCH_MAX_PAGES * WATCH_PAGE} fills since the cursor")


def held_now(positions):
    return {p["market"]: float(num(p["netQuantity"]) * (1 if p["direction"] == "long" else -1)) for p in positions}


def group(rows):
    """Ondo's fills as events, oldest first: an order's taker fills as one, each fill of a resting
    order on its own."""
    events, by_order = [], {}
    for r in sorted(rows, key=lambda r: (ms_of(r.get("time")), str(r.get("id")))):
        buy = str(r.get("side")).lower() == "buy"
        signed = float(num(r.get("size"))) * (1 if buy else -1)
        maker = bool(r.get("isMaker"))
        gid = (str(r.get("orderId")), r.get("id")) if maker else (str(r.get("orderId")),)
        e = by_order.get(gid)
        if e is None:
            e = {"market": str(r.get("market")), "order": str(r.get("orderId")), "fill": r.get("id") if maker else None,
                 "buy": buy, "signed": 0.0, "rows": [], "ts": 0}
            by_order[gid] = e
            events.append(e)
        e["rows"].append(r)
        e["signed"] = round(e["signed"] + signed, 12)
        e["ts"] = max(e["ts"], ms_of(r.get("time")))
    events.sort(key=lambda e: (e["ts"], e["order"], str(e["fill"])))
    return events


def walk(start, events):
    pos = dict(start)
    for e in events:
        pos[e["market"]] = round(pos.get(e["market"], 0.0) + e["signed"], 12)
    return {k: v for k, v in pos.items() if abs(v) > 1e-12}


def walked_back(now, events):
    pos = dict(now)
    for e in reversed(events):
        pos[e["market"]] = round(pos.get(e["market"], 0.0) - e["signed"], 12)
    return {k: v for k, v in pos.items() if abs(v) > 1e-12}


def same(a, b):
    return all(abs(a.get(k, 0.0) - b.get(k, 0.0)) <= 1e-9 for k in set(a) | set(b))


def label_parts(events, start):
    """Each event as the position before it makes it: an open (or an add), a close, or, through zero,
    a close of the old side and an open of the new one."""
    pos = dict(start)
    for e in events:
        before = pos.get(e["market"], 0.0)
        pos[e["market"]] = round(before + e["signed"], 12)
        qty = abs(e["signed"])
        gross = float(sum(num(r.get("filledCost")) or num(r.get("price")) * num(r.get("size")) for r in e["rows"]))
        fee = float(sum(num(r.get("fee")) - num(r.get("feeRebate")) for r in e["rows"]))
        pnls = [r.get("pnl") for r in e["rows"] if r.get("pnl") not in (None, "")]
        pnl = float(sum(num(v) for v in pnls)) if pnls else None

        def part(verb, side, amount, suffix="", fraction=None, part_pnl=None):
            share = amount / qty if qty else 0.0
            return {"verb": verb, "side": side, "qty": amount, "gross": gross * share, "fee": fee * share,
                    "suffix": suffix, "fraction": fraction, "pnl": part_pnl}

        opening = "long" if e["buy"] else "short"
        if abs(before) <= 1e-12 or (before > 0) == e["buy"]:
            e["parts"] = [part("open", opening, qty)]
        elif qty <= abs(before) + 1e-9:
            e["parts"] = [part("close", "short" if before < 0 else "long", qty,
                               fraction=max(1e-6, min(1.0, round(qty / abs(before), 6))), part_pnl=pnl)]
        else:
            e["parts"] = [part("close", "short" if before < 0 else "long", abs(before), fraction=1.0, part_pnl=pnl),
                          part("open", opening, qty - abs(before), suffix=":flip")]


def cash_before(events, cash_now, leverage):
    """Free margin before each fill, worked back from what is free now: an open takes its margin and
    fee, a close gives its margin back with its result, less its fee."""
    cash = cash_now
    for e in reversed(events):
        lev = leverage(e["market"]) or 1
        for p in reversed(e["parts"]):
            if p["verb"] == "open":
                cash += p["gross"] / lev + p["fee"]
            else:
                pnl = p["pnl"] or 0.0
                entry = p["gross"] - pnl if p["side"] == "long" else p["gross"] + pnl
                cash -= entry / lev + pnl - p["fee"]
            p["cash_before"] = max(0.0, cash)


def forced_windows(fetch, since_ms):
    """Ondo's liquidations of this account since `since_ms`: (start, end) ms windows. Best effort."""
    try:
        rows = fetch(f"/v1/perps/liquidation_history?startTime={since_ms}&limit=100") or []
    except (ApiError, Refused):
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        start = ms_of(r.get("initiatedAt") or r.get("time"))
        out.append((start - 5000, max(start, ms_of(r.get("time"))) + LIQUIDATION_WINDOW_MS))
    return out


def watch_fill(account_id, e, part, leverage, windows):
    key = ondo.fill_key(account_id, e["order"], e["fill"]) + part["suffix"]
    qty = part["qty"]
    fill = {"price": round(part["gross"] / qty, 8) if qty else 0.0, "amountUsd": round(part["gross"], 6),
            "feeUsd": round(part["fee"], 6), "quantity": round(qty, 9), "venueRef": e["order"],
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e["ts"] / 1000)), "realisedUsd": None}
    lev = leverage(e["market"])
    out = {"idempotencyKey": key, "market": MARKET, "verb": part["verb"], "side": part["side"],
           "instrument": instrument(e["market"], lev), "fill": fill, "route": "gtc" if e["fill"] else "ioc"}
    client = next((str(r["clientOrderId"]) for r in e["rows"] if r.get("clientOrderId")), None)
    if client:
        out["clientRef"] = client
    adl = any(r.get("isADL") for r in e["rows"])
    if adl or (not client and part["verb"] == "close" and any(a <= e["ts"] <= b for a, b in windows)):
        out["forced"] = True
    if part["verb"] == "close":
        out["positionFraction"] = part["fraction"]
        if part["pnl"] is not None:
            fill["realisedUsd"] = round(part["pnl"] - part["fee"], 6)
    else:
        out["spendUsd"] = round(part["gross"] / (lev or 1) + part["fee"], 6)
        out["venueCashBeforeUsd"] = round(part["cash_before"], 6)
    return out


def instrument(name, lev):
    """Opaque to the server: what a copy needs to place the same trade, the leader's leverage with it."""
    return {"positionKey": name, "name": name, **({"leverage": int(lev)} if lev else {})}


def flows_of(wallet, deposits, withdrawals):
    """Everything Ondo credited from and paid out to this wallet, from its own histories: a withdrawal
    to the wallet counts what reaches it (Ondo takes its fee on top), one anywhere else what left."""
    out = {"depositedUsd": 0.0, "withdrawnUsd": 0.0, "transferredOutUsd": 0.0}
    for r in deposits or []:
        if status_of(r) in SETTLED_OK:
            out["depositedUsd"] += float(num(r.get("usdValue")) or num(r.get("size")))
    for r in withdrawals or []:
        if status_of(r) in SETTLED_BAD:
            continue
        amount = float(num(r.get("usdValue")) or num(r.get("size")))
        if str(r.get("address") or "").lower() == wallet:
            out["withdrawnUsd"] += amount
        else:
            out["transferredOutUsd"] += amount + float(num(r.get("usdFee")))
    return {k: round(v, 6) for k, v in out.items()}


def status_of(row):
    raw = str(row.get("transactionStatus") or row.get("status") or "").upper()
    return re.sub(r"^(WITHDRAWAL|DEPOSIT)_", "", raw)


def in_transit(deposits, withdrawals):
    rows = list(deposits or []) + list(withdrawals or [])
    return float(sum(num(r.get("size")) for r in rows if status_of(r) not in SETTLED_OK + SETTLED_BAD))


def account_shape(balance, positions, orders, account, moving):
    """`account`, in the shape every venue answers (venue.py precheck's)."""
    free = num(balance.get("withdrawableMargin"))
    fee = num(account.get("withdrawalFeeUSD"))
    sendable = max(free - fee, Decimal(0))
    out = {"freeUsd": float(cents(sendable)), "inTransitUsd": round(moving, 2),
           "positions": [{"key": p["market"], "title": f"{p['market']} {p['direction']} {ondo._text(abs(num(p['netQuantity'])))}",
                          "valueUsd": float(cents(max(num(p.get("usedMargin")), Decimal(0)))), "closable": True}
                         for p in positions],
           "orders": [{"key": str(o["orderId"]), "title": ondo._order_line(o), "reservedUsd": None} for o in orders]}
    if sendable <= 0 and free >= Decimal("0.01"):
        out["held"] = [{"key": "dust", "title": "Ondo balance smaller than Ondo's withdrawal fee",
                        "valueUsd": float(cents(free))}]
    return out


def watch(cursor_text):
    """Read only: the account at Ondo and its fills since the cursor, oldest first. Signs nothing,
    files no card and writes nothing but Ondo's rate file."""
    as_of = now_iso()
    not_used = {"schema": 1, "asOf": as_of, "notUsed": True}
    wallet, fetch = reader()
    if fetch is None:
        return not_used
    state = decode_cursor(cursor_text) if cursor_text else None
    account = fetch("/v1/account") or {}
    account_id = str(account.get("accountID") or "")
    if not account_id:
        raise Unreadable("Ondo's account answer has no account id")
    balance = fetch("/v1/perps/balance") or {}
    positions = [p for p in fetch("/v1/perps/positions") or []
                 if p.get("direction") in ("long", "short") and num(p.get("netQuantity")) != 0]
    orders = fetch("/v1/perps/orders?status=open") or []
    deposits, withdrawals = fetch("/v1/wallet/deposits"), fetch("/v1/wallet/withdrawals")
    levs = {p["market"]: int(num(p.get("leverage"))) or None for p in positions}

    def leverage(name):
        if name not in levs:
            rows = fetch("/v1/perps/leverage?market=" + ondo.urllib.parse.quote(name)) or []
            row = next((r for r in rows if r.get("market") == name), {})
            levs[name] = int(num(row.get("leverage"))) or None
        return levs[name]

    now = held_now(positions)
    out = {"schema": 1, "asOf": as_of, "equityUsd": float(round(num(balance.get("marginBalance")), 2)),
           "cashUsd": float(cents(max(num(balance.get("availableMargin")), Decimal(0)))),
           "subaccounts": {"total": 1, "readable": 1},
           "flows": flows_of(wallet, deposits, withdrawals),
           "positions": [{"positionKey": p["market"], "market": MARKET, "side": p["direction"],
                          "quantity": float(abs(num(p["netQuantity"]))),
                          "instrument": instrument(p["market"], levs.get(p["market"]))} for p in positions],
           "fills": [],
           "account": account_shape(balance, positions, orders, account, in_transit(deposits, withdrawals))}
    now_ms = int(time.time() * 1000)
    if state is None:
        rows = fills_since(fetch, now_ms - WATCH_FIRST_LOOKBACK_MS)
        newest = max((ms_of(r.get("time")) for r in rows), default=None)
        if newest is not None and now_ms - newest < WATCH_QUIET_MS:
            raise Unreadable("a fill a moment ago may not show in the positions yet; read again next tick")
        t = newest if newest is not None else now_ms - WATCH_FIRST_LOOKBACK_MS
        out["cursor"] = encode_cursor({"t": t, "s": [r.get("id") for r in rows if ms_of(r.get("time")) == t], "p": now})
        return out
    since, seen = state["t"], set(state.get("s") or [])
    rows = [r for r in fills_since(fetch, since - WATCH_OVERLAP_MS)
            if r.get("id") not in seen and ms_of(r.get("time")) >= since - WATCH_OVERLAP_MS]
    if not rows:
        out["cursor"] = cursor_text
        return out
    events = group(rows)
    snap = state.get("p") if isinstance(state.get("p"), dict) else None
    start = dict(snap) if snap is not None else walked_back(now, events)
    if not same(walk(start, events), now):
        if now_ms - events[-1]["ts"] < WATCH_REBASE_S * 1000:
            raise Unreadable("Ondo's positions do not match its fills yet (a fill not shown in the positions, or "
                             "not listed); read again next tick")
        start = walked_back(now, events)  # a move with no fill: taken as it is
    label_parts(events, start)
    cash_before(events, float(max(num(balance.get("availableMargin")), Decimal(0))), leverage)
    windows = forced_windows(fetch, since - WATCH_OVERLAP_MS) if events else []
    taken, last_ts = [], since
    for e in events:
        if len(taken) >= WATCH_MAX_EVENTS and e["ts"] != last_ts:
            break
        taken.append(e)
        last_ts = e["ts"]
        for part in e["parts"]:
            out["fills"].append(watch_fill(account_id, e, part, leverage, windows))
    ids = [r.get("id") for e in taken for r in e["rows"] if ms_of(r.get("time")) >= last_ts - WATCH_OVERLAP_MS]
    ids += [i for i in seen if i not in ids] if last_ts == since else []
    out["cursor"] = encode_cursor({"t": last_ts, "s": ids, "p": walk(start, taken)})
    return out


def copy_watch(cursor_text):
    try:
        return watch(cursor_text)
    except ApiError as e:
        if e.status == 429:
            raise RateLimited(f"Ondo asked to slow down ({e}); read again shortly")
        if e.status in (401, 403) or e.code in ("api_key_not_found", "invalid_signature", "unauthorized"):
            raise NoCredential(f"Ondo refused the key ({e})")
        raise Unreadable(f"Ondo could not be read ({e})")
    except (Refused, Unreadable):
        raise
    except Exception as e:  # noqa: BLE001 - one line saying so, never a traceback on stdout
        raise Unreadable(f"copy-watch failed ({type(e).__name__}: {e})")


# ---- copy-grant: a read-only key for the verifier -----------------------------------

def b64_json(value):
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")


def un_b64_json(text):
    try:
        return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except ValueError:
        raise Refused("the pending is not one copy-grant gave")


def copy_grant(resume, signature):
    """The wallet signs Ondo's sign-in; on that session a key with no scopes is made (it reads and
    can do nothing else), the keys an earlier grant made are deleted, and every session of the
    account is ended, so nothing but the read-only key outlives the grant. Nothing is kept here: the
    sign-in travels in `pending` from step to step."""
    if not verifying():
        raise Refused("copy-grant runs only in the verifier (BEVO_VERIFY=1); nothing was done")
    wallet = (os.environ.get("BEVO_VERIFY_WALLET") or "").lower()
    if not re.fullmatch(r"0x[0-9a-f]{40}", wallet):
        raise Refused("BEVO_VERIFY_WALLET must be a 0x address; nothing was done")
    pending = os.environ.get("BEVO_VERIFY_PENDING") or resume or ""
    if not pending:
        ch = ondo._challenge(wallet)
        p = {"v": 1, "wallet": wallet, "id": ch["id"], "message": ch["message"], "at": int(time.time())}
        return {"needsSignature": {"kind": "personalMessage", "payload": ch["message"], "purpose": GRANT_PURPOSE},
                "pending": b64_json(p)}
    p = un_b64_json(pending)
    if not isinstance(p, dict) or p.get("v") != 1 or p.get("wallet") != wallet:
        raise Refused("the pending is not one copy-grant gave for this wallet")
    sig = signature or os.environ.get("BEVO_VERIFY_SIGNATURE") or ""
    try:
        signer = ondo.recover(ondo.personal_digest(p["message"]), sig)
    except (ValueError, TypeError, IndexError):
        signer = ""
    if signer.lower() != wallet:
        raise Refused(f"the signature is not {wallet}'s over Ondo's sign-in; nothing was made")
    done = ondo._http("POST", "/v1/auth/erc-4361/login/complete_challenge", {"id": p["id"], "signature": sig})
    token = (done or {}).get("token")
    if not token:
        raise Unreadable("Ondo's login answered without a session; run copy-grant again")
    try:
        made = ondo._http("POST", "/v1/api_keys", {"name": GRANT_KEY_NAME, "scopes": []}, token)
        key = {"keyId": made["keyId"], "secret": made["secretKey"]}
    except (ApiError, KeyError, TypeError):
        # No account the owner opened (its terms never accepted): nothing to read yet.
        end_sessions(token)
        return {"credential": {"noAccount": True}, "expiresAt": None}
    if made.get("scopes"):
        ondo._delete_key(key["keyId"], token)
        end_sessions(token)
        raise Refused(f"Ondo made the key with scopes {made['scopes']}, not none; it was deleted and nothing kept")
    try:
        for k in ondo._http("GET", "/v1/api_keys", token=token) or []:
            if k.get("name") == GRANT_KEY_NAME and k.get("keyId") != key["keyId"]:
                ondo._delete_key(k["keyId"], token)
    except (ApiError, Refused):
        pass
    end_sessions(token)
    return {"credential": {**key, "accountId": str(done.get("accountId") or "")}, "expiresAt": None}


def end_sessions(token):
    """Ondo ends every session of the account at once (no single one): the duty signs in again by
    itself when it next needs one, and trades on its own key meanwhile."""
    try:
        ondo._http("GET", "/v1/auth/invalidate_jwt", token=token)
    except (ApiError, Refused):
        pass


# ---- command line ---------------------------------------------------------------

def run(argv):
    p = argparse.ArgumentParser(prog="copytrade.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("copy-setup")
    s.add_argument("--idempotency-key", required=True)
    s.add_argument("--usd", help="move at most this much of the wallet's cash to Ondo")
    s = sub.add_parser("copy")
    s.add_argument("--action", required=True)
    s.add_argument("--idempotency-key", required=True)
    s = sub.add_parser("copy-watch")
    s.add_argument("--cursor")
    s = sub.add_parser("copy-grant")
    s.add_argument("--resume")
    s.add_argument("--signature")
    a = p.parse_args(argv)
    if verifying() and a.cmd not in ("copy-watch", "copy-grant"):
        raise Refused("the verifier runs only copy-watch and copy-grant; nothing was done")
    if a.cmd == "copy-setup":
        return copy_setup(a.idempotency_key, a.usd)
    if a.cmd == "copy":
        return copy(a.action, a.idempotency_key)
    if a.cmd == "copy-watch":
        return copy_watch(a.cursor)
    return copy_grant(a.resume, a.signature)


def cli(argv, write=print):
    try:
        out = run(argv)
    except Unreadable as e:
        write(json.dumps({"ok": False, "error": {"code": e.code, "message": str(e)[:300]}}))
        sys.stderr.write(f"error: {e}\n")
        return 1
    except Refused as e:
        write(json.dumps({"ok": False, "error": {"code": "refused", "message": str(e)[:300]}}))
        sys.stderr.write(f"refused: {e}\n")
        return 2
    write(json.dumps({"ok": True, **out}))
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
