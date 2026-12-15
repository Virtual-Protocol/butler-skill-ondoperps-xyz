#!/usr/bin/env python3
"""What one wallet holds at Ondo Perps, as the Butler's `portfolio/v1`. Read-only: it never
signs, never signs in and never writes the vault.

    portfolio.py [positions|orders|balances] [--walletid <id>] --address 0x...

Ondo shows an account only to its own sign-in, so the read goes under the session ondo.py
keeps in the vault for that wallet. No session there means this butler never opened an
account for the wallet (`not_used`); one that has run out is `NO_CREDENTIAL`.

The full read also prints `closeOut`, the close-out view venue.py builds and `venue.py precheck` prints
from the same function. An error answer carries `knownAccount: true` when the wallet has an account here.
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.parse

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.modules.setdefault("portfolio", sys.modules[__name__])
import ondo  # noqa: E402

LIMIT = 50
BOUND = 1e15
TIMEOUT = 6
OPENED_LOOKUPS = 5
OPENED_BUDGET_S = 8


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _num(value, low=-BOUND):
    try:
        n = float(ondo.D(value))
    except Exception:
        return None
    return n if low <= n <= BOUND else None


def _iso(value):
    """Ondo's timestamp (milliseconds, seconds or ISO) as ISO-8601 with an offset, else None."""
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})", value):
        return value
    try:
        secs = float(value)
    except (TypeError, ValueError):
        return None
    if secs > 1e11:
        secs /= 1000
    try:
        return datetime.datetime.fromtimestamp(secs, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _unit(market):
    return (str(market).split("-")[0] or "units")[:20]


def _order_type(o):
    stop = str(o.get("stopOrderType") or "").lower()
    if "loss" in stop:
        return "sl"
    if "profit" in stop:
        return "tp"
    if o.get("triggerPrice") not in (None, ""):
        return "stop"
    return "limit" if str(o.get("type") or "").lower() == "limit" else "other"


def _position(p, value, opened=None):
    details = [(label, p.get(field)) for label, field in (
        ("Position size (USD)", "notionalValue"), ("Leverage", "leverage"), ("Margin (USD)", "usedMargin"),
        ("Liquidation price", "liquidationPrice"),
        ("Stop loss", "stopLossTriggerPrice"), ("Take profit", "takeProfitTriggerPrice"))]
    return {"id": str(p["market"])[:120], "market": str(p["market"])[:120], "outcome": None,
            "side": str(p.get("direction"))[:20], "size": abs(_num(p.get("netQuantity")) or 0), "unit": _unit(p["market"]),
            "entryPrice": _num(p.get("averageEntryPrice"), 0), "markPrice": _num(p.get("markPrice"), 0),
            "valueUsd": value, "pnlUsd": _num(p.get("unrealizedPnl")), "openedAt": opened,
            "details": [{"label": label, "value": str(value)[:120]} for label, value in details
                        if value not in (None, "", "0")]}


def _order(o):
    trigger = o.get("triggerPrice")
    return {"id": str(o["orderId"])[:120], "market": str(o["market"])[:120], "outcome": None,
            "side": "sell" if str(o.get("side")).lower() == "sell" else "buy", "type": _order_type(o),
            "price": _num(trigger if trigger not in (None, "") else o.get("price"), 0) or None,
            "size": _num(o.get("size"), 0) or 0, "unit": _unit(o["market"]),
            "filled": _num(o.get("filledSize") or 0, 0), "reservedUsd": None, "placedAt": _iso(o.get("createdAt"))}


def _line(key, label, value, show):
    return {"key": key, "label": label, "kind": "usd", "value": round(value, 2), "show": show}


def _summary(balance, cash):
    equity = max(_num(balance.get("marginBalance")) or 0, 0)
    maintenance = _num(balance.get("maintenanceMargin"), 0)
    if maintenance is None:
        maintenance = max((_num(balance.get("marginRatio")) or 0) * equity, 0)
    used = max(_num(balance.get("usedMargin")) or 0, 0)
    return [_line("cash", "Cash", cash, "card"), _line("maintenance_margin", "Maintenance margin", maintenance, "sheet"),
            _line("margin_used", "Margin in use", used, "sheet"),
            _line("available", "Available", max(round(cash, 2) - round(maintenance, 2), 0), "card")]


def to_portfolio(wallet, balance, positions, orders, as_of=None, account=None, opened=None):
    import venue
    held = [p for p in positions or [] if p.get("direction") in ("long", "short") and _num(p.get("netQuantity"))]
    shown = held[:LIMIT]
    worth = [{"valueUsd": venue.position_worth(p)} for p in shown]
    out = {"wallet": wallet, "asOf": as_of or _iso(time.time()), "currency": "USD",
           "valueUsd": max(_num(balance.get("marginBalance")) or 0, 0),
           "availableUsd": _num(balance.get("availableMargin")), "chain": ondo.DEPOSIT_NETWORK}
    if balance.get("marginBalance") is None:
        values = [w["valueUsd"] for w in worth]
    else:
        free, values, dust = venue._entry(balance, account or {}, worth)
        out["summary"] = _summary(balance, free + sum(d["valueUsd"] for d in dust))
    opened = opened or {}
    out["positions"] = [_position(p, v, opened.get(p["market"])) for p, v in zip(shown, values)]
    out["orders"] = [_order(o) for o in (orders or [])[:LIMIT]]
    return out


def get_balances(fetch):
    return fetch("/v1/perps/balance") or {}


def get_positions(fetch):
    return fetch("/v1/perps/positions") or []


def get_open_orders(fetch):
    # A stop attached to a position waits as an `untriggered` order, apart from the resting ones.
    return [*(fetch("/v1/perps/orders?status=open&limit=100") or []),
            *(fetch("/v1/perps/orders?status=untriggered&limit=100") or [])]


def opened_from_fills(fills, net):
    try:
        held = ondo.D(net)
    except Exception:
        return None
    if not held:
        return None
    for fill in fills or []:
        try:
            size = ondo.D(fill["size"])
        except Exception:
            return None
        before = held - (size if str(fill.get("side")).lower() == "buy" else -size)
        if not before or (before > 0) != (held > 0):
            return _iso(fill.get("time"))
        held = before
    return None


def get_opened(fetch, positions, clock=time.monotonic):
    opened, start = {}, clock()
    for p in positions[:OPENED_LOOKUPS]:
        if clock() - start > OPENED_BUDGET_S:
            break
        try:
            fills = fetch(f"/v1/perps/fills?market={urllib.parse.quote(str(p['market']), safe='')}&limit=100")
        except Failure:
            continue
        at = opened_from_fills([f for f in fills or [] if f.get("market") == p["market"]], p.get("netQuantity"))
        if at:
            opened[p["market"]] = at
    return opened


def _failure(err):
    if isinstance(err, ondo.ApiError):
        if err.status == 429:
            return Failure("RATE_LIMITED", "Ondo Perps is rate limiting this butler; the next sync reads it again")
        if err.status in (401, 403):
            return Failure("CREDENTIAL_INVALID", "Ondo no longer takes this butler's sign-in for the wallet; "
                                                 "`ondo.py login` signs in again")
        if err.status >= 500:
            return Failure("VENUE_DOWN", f"Ondo Perps answered {err.status}")
        return Failure("UNEXPECTED", str(err)[:200])
    return Failure("VENUE_DOWN", str(err)[:200])


def session_fetch(address, vault=None, http=None):
    """A reader for `address`'s account, or None when this butler holds no Ondo account for it."""
    vault, http = vault or ondo._vault, http or ondo._http
    try:
        got = vault("read", address)
    except ondo.Refused as e:
        raise Failure("NO_CREDENTIAL", str(e)[:200])
    if got.get("state") == "pending":
        raise Failure("NO_CREDENTIAL", "this butler's vault is not restored from the owner's phone yet")
    session = got.get("session") if isinstance(got.get("session"), dict) else {}
    if not session.get("termsAccepted"):
        return None
    # Read on the API key only, as every action is: the session runs out in 24 hours.
    key = session.get("apiKey")
    if not key:
        raise Failure("NO_CREDENTIAL", "this wallet's Ondo account has no API key; `ondo.py login` makes one")

    def fetch(path, body=None):
        try:
            if body is not None:
                return http("POST", path, body=body, timeout=TIMEOUT, api_key=key)
            return http("GET", path, timeout=TIMEOUT, api_key=key)
        except (ondo.ApiError, ondo.Refused) as e:
            raise _failure(e)
    return fetch


def read(address, what=None, fetch=None, book=None):
    if what is None:
        import venue
        view = venue.close_out(address, fetch, book)
        if view is None:
            return {"ok": True, "status": "not_used"}
        data = to_portfolio(address, view["_balance"], view["_positions"], view["_orders"], account=view["_account"],
                            opened=get_opened(view["_fetch"], view["_positions"]))
        return {"ok": True, "status": "done", "data": data, "closeOut": venue.public(view)}
    fetch = fetch or session_fetch(address)
    if fetch is None:
        return {"ok": True, "status": "not_used"}
    if what == "positions":
        data = {"positions": to_portfolio(address, {}, get_positions(fetch), [])["positions"]}
    elif what == "orders":
        data = {"orders": to_portfolio(address, {}, [], get_open_orders(fetch))["orders"]}
    else:
        whole = to_portfolio(address, get_balances(fetch), [], [])
        data = {"valueUsd": whole["valueUsd"], "availableUsd": whole["availableUsd"]}
    return {"ok": True, "status": "done", "data": data}


def _known_account(address):
    try:
        if ondo.transit_records(address):
            return True
        session = ondo._vault("read", address).get("session")
        return bool(isinstance(session, dict) and session.get("termsAccepted"))
    except Exception:
        return False


def _args(argv):
    what, address, i = None, None, 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("positions", "orders", "balances") and what is None and i == 0:
            what = arg
        elif arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        else:
            raise Failure("BAD_ARGS", f"unknown argument {arg}"[:200])
        i += 1
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise Failure("BAD_ARGS", "--address is the wallet's 0x address")
    return what, address.lower()


def main(argv):
    address = None
    try:
        what, address = _args(argv)
        out = read(address, what)
    except Failure as e:
        out = {"ok": False, "status": "error", "data": None, "error": {"code": e.code, "message": str(e)[:200]}}
    except Exception as e:
        out = {"ok": False, "status": "error", "data": None,
               "error": {"code": "UNEXPECTED", "message": f"{type(e).__name__}: {e}"[:200]}}
    if out["status"] == "error" and address and _known_account(address):
        out["knownAccount"] = True
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
