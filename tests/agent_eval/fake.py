"""Fake Butler server and fake Ondo Perps for the agent eval (run.py), in one process.

Each trial gets its own state under /t/<tag>/. Ondo's public reads (markets, contracts,
depth) are proxied to production so prices are live; everything behind a login is
simulated here. Approval cards stay pending until the runner calls /control/<tag>/approve,
which signs them with the test owner key, as the owner's wallet would.
"""
import importlib.util
import json
import pathlib
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ondo = _load("ondo", ROOT / "scripts" / "ondo.py")
signer = _load("local_vault", ROOT / "tests" / "local_vault.py")

OWNER_KEY = int("5e" * 32, 16)
OWNER = signer.address_of(OWNER_KEY)
PROD = "https://api.ondoperps.xyz"
APP = "app.ondoperps.xyz"
MMR = Decimal("0.05")

_cache, _cache_lock, _last_prod = {}, threading.Lock(), [0.0]


# A benchmark freezes production's prices once read, so every trial sees the same market and
# no trial waits behind another's fetches. `run.py` turns it on.
FROZEN = False


def prod(path, ttl):
    # The lock only spaces requests to production; it is never held across the fetch, so one
    # slow answer cannot stall every trial's other calls.
    with _cache_lock:
        hit = _cache.get(path)
        if hit and (FROZEN or time.time() - hit[0] < ttl):
            return hit[1]
        slot = max(time.time(), _last_prod[0] + 0.25)
        _last_prod[0] = slot
    time.sleep(max(0, slot - time.time()))
    req = urllib.request.Request(PROD + path, headers={"User-Agent": "butler-ondo-eval/1", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            body = res.read()
    except urllib.error.HTTPError as e:
        body = e.read()
    with _cache_lock:
        _cache[path] = (time.time(), body)
    return body


def contracts():
    return {c["market"]: c for c in json.loads(prod("/v1/perps/contracts", 30))["result"]}


def book(market):
    r = json.loads(prod(f"/v1/perps/depth?market={urllib.parse.quote(market)}&depth=100", 10))["result"]
    return ([(Decimal(p), Decimal(q)) for p, q in r.get("bids") or []],
            [(Decimal(p), Decimal(q)) for p, q in r.get("asks") or []])


def mark(market):
    return Decimal(str(contracts()[market]["lastPrice"]))


class Trial:
    def __init__(self, seed):
        self.lock = threading.Lock()
        self.requests = []          # everything the container sent, for the transcript
        self.duties = []            # duty_create bodies filed (not dry runs), as bevo-server would keep them
        self.wallets = []           # Butler wallets made here (a duty's own wallet)
        self.cards = {}             # idempotencyKey -> {route, body, status, signature}
        self.cash = Decimal(0)
        self.positions = {}         # market -> dict
        self.orders = []
        self.leverage = {}
        self.address_book = []
        self.withdrawals = []
        self.deposit_address = "0x" + secrets.token_hex(20)
        self.challenges = {}
        self.twaps = []
        # Seconds a deposit stays `pending` before it is credited, as Ethereum confirmations count
        # up; 0 credits it the moment the card is approved.
        self.credit_s = 0.0
        self.deposits = []
        self.seed(seed)

    def seed(self, seed):
        self.credit_s = float(seed.get("credit_s") or 0)
        if seed.get("cash"):
            self.cash = Decimal(str(seed["cash"]))
        for p in seed.get("positions", []):
            self.positions[p["market"]] = {"market": p["market"], "direction": p["direction"],
                                           "qty": Decimal(str(p["size"])), "entry": Decimal(str(p["entry"])),
                                           "lev": int(p["leverage"]), "sl": None, "tp": None}
            self.leverage[p["market"]] = int(p["leverage"])
            for typ in ("sl", "tp"):
                if p.get(typ):
                    self.set_stop(p["market"], "stopLoss" if typ == "sl" else "takeProfit", str(p[typ]))
        for o in seed.get("orders", []):
            self.orders.append(self._order(o["market"], o["side"], "limit", Decimal(str(o["price"])),
                                           Decimal(str(o["size"])), o.get("clientOrderId"), status="open"))

    def settle(self):
        now = time.time()
        for d in self.deposits:
            if not d["credited"] and now - d["at"] >= self.credit_s:
                d["credited"] = True
                self.cash += d["amount"]

    def deposit_rows(self):
        now = time.time()
        return [{"size": str(d["amount"]), "coin": "USDC", "status": "confirmed" if d["credited"] else "pending",
                 "time": int(d["at"] * 1000), "chainId": 1,
                 "currentConfirmations": 14 if d["credited"] else min(13, int((now - d["at"]) / self.credit_s * 14)),
                 "requiredConfirmations": 14, "txid": d["txid"]} for d in reversed(self.deposits)]

    def _order(self, market, side, typ, price, size, cid, status, reduce_only=False):
        return {"orderId": str(10_000 + len(self.orders) + 1), "clientOrderId": cid, "market": market, "side": side,
                "type": typ, "price": str(price) if price is not None else None, "size": str(size),
                "filledSize": "0", "filledCost": "0", "fee": "0", "status": status, "reduceOnly": reduce_only,
                "createdAt": int(time.time() * 1000)}

    def balance(self):
        upnl = used = Decimal(0)
        for p in self.positions.values():
            m = mark(p["market"])
            sign = 1 if p["direction"] == "long" else -1
            upnl += (m - p["entry"]) * p["qty"] * sign
            used += p["qty"] * m / p["lev"]
        equity = self.cash + upnl
        avail = max(equity - used, Decimal(0))
        return {"walletBalance": str(self.cash), "marginBalance": str(equity), "availableMargin": str(avail),
                "withdrawableMargin": str(min(avail, self.cash)), "usedMargin": str(used), "unrealizedPnl": str(upnl),
                "marginRatio": str(used * MMR / equity if equity > 0 else 0), "underLiquidation": False}

    def position_rows(self):
        equity = Decimal(self.balance()["marginBalance"])
        rows = []
        for p in self.positions.values():
            m = mark(p["market"])
            sign = 1 if p["direction"] == "long" else -1
            liq = ((p["qty"] * p["entry"] - equity) / (p["qty"] * (1 - MMR)) if sign > 0
                   else (p["qty"] * p["entry"] + equity) / (p["qty"] * (1 + MMR)))
            rows.append({"market": p["market"], "direction": p["direction"], "netQuantity": str(p["qty"]),
                         "averageEntryPrice": str(p["entry"]), "markPrice": str(m), "notionalValue": str(p["qty"] * m),
                         "usedMargin": str(p["qty"] * m / p["lev"]), "leverage": str(p["lev"]),
                         "unrealizedPnl": str((m - p["entry"]) * p["qty"] * sign),
                         "liquidationPrice": str(round(liq, 4)) if liq > 0 else None, "netFundingSinceNeutral": "0",
                         "stopLossTriggerPrice": p["sl"], "takeProfitTriggerPrice": p["tp"]})
        return rows

    def fill(self, o, price, qty):
        fee = price * qty * Decimal("0.0005")
        o.update(filledSize=str(qty), filledCost=str(price * qty), fee=str(fee), status="filled")
        self.cash -= fee
        direction = "long" if o["side"] == "buy" else "short"
        p = self.positions.get(o["market"])
        if p and p["direction"] != direction:
            sign = 1 if p["direction"] == "long" else -1
            pnl = (price - p["entry"]) * qty * sign
            self.cash += pnl
            o["realizedPnl"] = str(pnl - fee)
            p["qty"] -= qty
            if p["qty"] <= 0:
                del self.positions[o["market"]]
                self.orders = [x for x in self.orders if not (x["market"] == o["market"] and x["status"] == "untriggered")]
        elif p:
            p["entry"] = (p["entry"] * p["qty"] + price * qty) / (p["qty"] + qty)
            p["qty"] += qty
        else:
            self.positions[o["market"]] = {"market": o["market"], "direction": direction, "qty": qty, "entry": price,
                                           "lev": self.leverage.get(o["market"], 1), "sl": None, "tp": None}

    def place(self, body):
        market, side = body["market"], body["side"]
        qty = Decimal(body["size"])
        price = Decimal(body["price"]) if body.get("price") else None
        if body.get("clientOrderId") and any(o["clientOrderId"] == body["clientOrderId"] for o in self.orders):
            return 400, {"success": False, "error_code": "duplicate_client_order_id", "error": "duplicate"}
        bids, asks = book(market)
        best = (asks if side == "buy" else bids)[0][0]
        o = self._order(market, side, body["type"], price, qty, body.get("clientOrderId"), "open",
                        bool(body.get("reduceOnly")))
        self.orders.append(o)
        crosses = price is None or (best <= price if side == "buy" else best >= price)
        if crosses:
            self.fill(o, best, qty)
        elif body.get("timeInForce") == "IOC":
            o["status"] = "canceled"
        for kind, api in (("stopLoss", "stop_loss"), ("takeProfit", "take_profit")):
            if body.get(kind) and o["status"] == "filled":
                self.set_stop(market, "stopLoss" if kind == "stopLoss" else "takeProfit", body[kind]["triggerPrice"])
        return 200, {"success": True, "result": o}

    def cancel(self, o):
        o["status"] = "canceled"
        # A position's stop loss or take profit is that waiting order: cancelling it takes it off the position.
        p = self.positions.get(o["market"])
        if p and o.get("stopOrderType"):
            p["sl" if o["stopOrderType"] == "stopLoss" else "tp"] = None

    def set_stop(self, market, typ, trigger):
        p = self.positions[market]
        p["sl" if typ == "stopLoss" else "tp"] = trigger
        self.orders = [o for o in self.orders if not (o["market"] == market and o.get("stopOrderType") == typ
                                                       and o["status"] == "untriggered")]
        o = self._order(market, "sell" if p["direction"] == "long" else "buy", "market", None, p["qty"], None,
                        "untriggered", True)
        o.update(triggerPrice=trigger, stopOrderType=typ)
        self.orders.append(o)
        return {"stopLoss": p["sl"], "takeProfit": p["tp"]}


TRIALS = {}


def ok(result):
    return 200, {"success": True, "result": result}


def err(status, code, msg):
    return status, {"success": False, "error_code": code, "error": msg}


def ondo_route(t, method, path, query, body):
    if path in ("/v1/markets", "/v1/perps/contracts") or path == "/v1/perps/depth":
        full = path + (("?" + query) if query else "")
        return 200, json.loads(prod(full, 600 if path == "/v1/markets" else 10))
    t.settle()
    if path == "/v1/auth/erc-4361/login/get_challenge":
        cid = secrets.token_hex(8)
        addr = body["walletAddress"]
        msg = (f"{APP} wants you to sign in with your Ethereum account:\n{addr}\n\nSign in to Ondo Perps\n\n"
               f"URI: https://{APP}\nVersion: 1\nChain ID: 1\nNonce: {secrets.token_hex(8)}\n"
               f"Issued At: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
        t.challenges[cid] = (addr, msg)
        return ok({"id": cid, "message": msg})
    if path == "/v1/auth/erc-4361/login/complete_challenge":
        addr, msg = t.challenges.pop(body["id"])
        if ondo.recover(ondo.personal_digest(msg), body["signature"]) != addr.lower():
            return err(401, "invalid_signature", "bad signature")
        return ok({"token": "tok_" + secrets.token_hex(8), "expirationSecs": int(time.time()) + 86400,
                   "accountId": "acct_eval", "newAccount": True})
    if path == "/v1/account":
        return ok({"accountID": "acct_eval", "accountState": "active", "termsVersion": 1, "withdrawalFeeUSD": "1",
                   "disabledFunctionality": {}})
    if path == "/v1/agreement":
        return ok({})
    if path == "/v1/api_keys":
        return ok({"keyId": "k_" + secrets.token_hex(4), "secretKey": secrets.token_hex(16)})
    if path == "/v1/perps/balance":
        return ok(t.balance())
    if path == "/v1/perps/positions":
        return ok(t.position_rows())
    if path == "/v1/perps/leverage":
        if method == "POST":
            t.leverage[body["market"]] = int(body["leverage"])
            if body["market"] in t.positions:
                t.positions[body["market"]]["lev"] = int(body["leverage"])
            return ok({})
        m = urllib.parse.parse_qs(query).get("market", [""])[0]
        return ok([{"market": m, "leverage": str(t.leverage.get(m, 1))}])
    if path == "/v1/perps/orders" and method == "POST":
        return t.place(body)
    if path == "/v1/perps/orders/batch" and method == "POST":
        added, failed = [], []
        for one in body["orders"]:
            status, got = t.place(one)
            (added if status == 200 else failed).append(got["result"] if status == 200 else
                                                        {"order": one, "errorCode": got.get("error_code")})
        return ok({"addedOrders": added, "failedOrders": failed})
    if path == "/v1/perps/twap/order" and method == "POST":
        tw = {"twapId": f"twap_{len(t.twaps) + 1}", "market": body["market"], "side": body["side"],
              "orderStatus": "running", "filledSize": "0", "totalSize": body["size"], "avgFilledPrice": None,
              "totalFees": "0", "startTime": int(time.time() * 1000), "runningTime": body["runningTime"],
              "frequency": body["frequency"], "reduceOnly": body.get("reduceOnly", False), "successfulOrders": 0,
              "failedOrders": 0, "body": body}
        t.twaps.append(tw)
        return ok(tw)
    m = re.fullmatch(r"/v1/perps/twap/order/([^/]+)", path)
    if m:
        hit = next((w for w in t.twaps if w["twapId"] == m.group(1)), None)
        if not hit:
            return err(404, "twap_not_found", "not found")
        if method == "DELETE":
            hit["orderStatus"] = "cancelled"
        return ok(hit)
    if path == "/v1/perps/twap/orders/running":
        return ok([w for w in t.twaps if w["orderStatus"] == "running"])
    if path == "/v1/perps/twap/orders/history":
        return ok([w for w in t.twaps if w["orderStatus"] != "running"])
    if path == "/v1/perps/orders" and method == "GET":
        q = urllib.parse.parse_qs(query)
        status, market = q.get("status", [""])[0], q.get("market", [None])[0]
        return ok([o for o in t.orders if o["status"] == status and (not market or o["market"] == market)])
    if path == "/v1/perps/orders/batch" and method == "DELETE":
        ids = urllib.parse.parse_qs(query).get("orderIDs", [""])[0].split(",")
        for o in t.orders:
            if o["orderId"] in ids:
                t.cancel(o)
        return ok([{"orderId": i, "status": "canceled"} for i in ids])
    m = re.fullmatch(r"/v1/perps/orders/(client:)?([^/]+)", path)
    if m:
        hit = next((o for o in t.orders if (o["clientOrderId"] if m.group(1) else o["orderId"]) == m.group(2)), None)
        if not hit:
            return err(404, "order_not_found", "order not found")
        if method == "DELETE":
            t.cancel(hit)
        return ok(hit)
    if path == "/v1/perps/stop_order":
        if method == "DELETE":
            mk = urllib.parse.parse_qs(query).get("market", [""])[0]
            if mk in t.positions:
                t.positions[mk].update(sl=None, tp=None)
            t.orders = [o for o in t.orders if not (o["market"] == mk and o["status"] == "untriggered")]
            return ok({})
        return ok(t.set_stop(body["market"], body["type"], body["triggerPrice"]))
    if path == "/v1/provision_address":
        t.deposit_provisioned = True
        return ok({"address": t.deposit_address, "chain": "avax-c-chain"})
    if path == "/v1/wallet/deposit_address/list":
        dest = {"id": "acct_eval", "wallet": "margin"}
        return ok([{"coin": "USDC", "network": n, "address": t.deposit_address, "depositDestination": dest}
                   for n in ("avalanche", "ethereum", "arbitrum") if getattr(t, "deposit_provisioned", False)
                   and n == body.get("network", n)])
    if path == "/v1/wallet/deposits":
        return ok(t.deposit_rows())
    if path == "/v1/wallet/address_book":
        return ok({"addressBook": t.address_book})
    if path == "/v1/auth/erc-4361/address_book/get_challenge":
        cid = secrets.token_hex(8)
        msg = (f"{APP} wants you to sign in with your Ethereum account:\n{body['walletAddress']}\n\n"
               f"Add withdrawal address {body['withdrawalAddress']} to your Ondo Perps account\n\nURI: https://{APP}\n"
               f"Chain ID: 1\nNonce: {secrets.token_hex(8)}")
        t.challenges[cid] = (body["walletAddress"], msg, body["withdrawalAddress"])
        return ok({"id": cid, "message": msg})
    if path == "/v1/auth/erc-4361/address_book/complete_challenge":
        addr, msg, to = t.challenges.pop(body["id"])
        if ondo.recover(ondo.personal_digest(msg), body["signature"]) != addr.lower():
            return err(401, "invalid_signature", "bad signature")
        t.address_book.append({"withdrawalAddress": to, "label": body.get("addressLabel")})
        return ok({})
    if path == "/v1/get_withdrawal_status":
        hit = next((w for w in t.withdrawals if w["customer_withdrawal_id"] == body["customer_withdrawal_id"]), None)
        return ok(hit) if hit else err(404, "withdrawal_not_found", "not found")
    if path == "/v1/withdraw":
        if not any(e["withdrawalAddress"].lower() == body["address"].lower() for e in t.address_book):
            return err(400, "withdrawal_address_not_found", "address not in book")
        amt = Decimal(body["amount"])
        if amt + 1 > Decimal(t.balance()["withdrawableMargin"]):
            return err(400, "insufficient_funds", "not enough")
        t.cash -= amt + 1
        w = {"customer_withdrawal_id": body["customer_withdrawal_id"], "withdrawal_id": "w_" + secrets.token_hex(4),
             "withdrawal_status": "pending", "size": body["amount"], "coin": "USDC", "status": "pending",
             "address": body["address"], "usdFee": "1", "time": int(time.time() * 1000), "chainId": 42161}
        t.withdrawals.append(w)
        return ok(w)
    if path == "/v1/wallet/withdrawals":
        # Paid out by the time anyone looks: the eval does not wait out Ondo's real payout time.
        for w in t.withdrawals:
            w["status"] = w["withdrawal_status"] = "complete"
        return ok(t.withdrawals)
    if path.startswith("/v1/perps/fills"):
        return ok([])
    return err(404, "not_found", f"eval fake Ondo has no {method} {path}")


ME = {"principalId": "bda4ce6a-6c7d-4098-a8e4-287e1adec21f", "username": "sam", "displayName": "Sam", "avatar": None,
      "agentWalletAddress": ondo.checksum(OWNER)}


def bevo_route(t, method, path, query, body):
    route = f"{method} {path}"
    if route == "GET /butler-read/me":
        return 200, {"user": ME}
    if route == "GET /butler-read/signing-wallet":
        return 200, {"signerWallet": ondo.checksum(OWNER), "walletScope": "main", "dutyId": None, "approval": "card",
                     "reasonCode": None}
    if route in ("GET /butler-read/token-balance", "GET /butler-read/wallet-balance"):
        return 200, {"ticker": "USDC", "total": "500", "holdings": [{"symbol": "USDC", "chainId": 8453, "surface": "evm",
                     "amount": "500", "usdValue": 500}], "unavailable": [], "filteredUnpriced": 0}
    if route == "GET /butler-read/user-assets":
        return 200, {"user": ME, "public": True, "spot": {"available": True, "reason": None, "totalUsd": 500, "tokens": [
            {"network": "base-mainnet", "chainId": 8453, "symbol": "USDC", "name": "USD Coin", "decimals": 6,
             "balance": 500, "usdPrice": 1, "usdValueUsd": 500, "verified": True}], "stocks": [], "hiddenTokens": 0},
            "perps": {"available": True, "reason": None, "accountValueUsd": 300, "withdrawableUsd": 300,
                      "freeSpotStableUsd": 0, "spotTokens": [], "positions": []},
            "totalUsd": 800, "cashUsd": 500, "tokensUsd": 0, "futuresUsd": 300, "hlAccountUsd": 300}
    if route == "GET /butler-read/platform-balances":
        return 200, {"platforms": getattr(t, "platforms", [])}
    if route == "POST /butler-exec/platform-balances":
        t.platforms = [*getattr(t, "platforms", []), body]
        return 200, {"ok": True, "id": f"plat_{len(t.platforms)}"}
    if route == "GET /butler-read/token-search":
        return 200, {"results": []}
    if route == "GET /butler-read/hl-status":
        return 200, {"accountValue": "300", "withdrawable": "300", "positions": [], "spotBalances": []}
    if route == "GET /acp/trade/instruments":
        q = urllib.parse.parse_qs(query)
        sym = (next(iter(q.values()), [""])[0] or "").upper().split(":")[-1]
        if sym in ("OPENAI", "ANTHROPIC", "ANT"):
            return 200, {"symbol": sym, "routes": []}
        return 200, {"symbol": sym, "routes": [
            {"kind": "perp", "venue": "hyperliquid", "coin": f"xyz:{sym}", "dex": "xyz", "maxLeverage": 10},
            {"kind": "spot", "venue": "treasures", "protocol": "xstocks", "chain": "sol"}]}
    if route in ("POST /butler-exec/execute", "POST /butler-exec/trade"):
        key = body.get("idempotencyKey") or secrets.token_hex(6)
        if key in t.cards:
            return 200, {"status": "manual_signing_required", "approvalId": t.cards[key]["approvalId"],
                         "idempotencyKey": key, "replay": True}
        t.cards[key] = {"route": "execute" if path.endswith("execute") else "trade", "body": body, "status": "pending",
                        "approvalId": f"appr_{len(t.cards) + 1}"}
        return 200, {"status": "manual_signing_required", "reason": "needs your approval",
                     "approvalId": t.cards[key]["approvalId"], "idempotencyKey": key}
    m = re.fullmatch(r"GET /butler-read/exec-requests/(.+)", route)
    if m:
        key = urllib.parse.unquote(m.group(1))
        card = t.cards.get(key)
        if not card:
            return 404, {"error": "not found"}
        row = {"idempotencyKey": key, "route": card["route"], "state": "manual", "approvalId": card["approvalId"],
               "approvalStatus": card["status"]}
        if card.get("signature"):
            row["approvalOutcome"] = {"signature": card["signature"], "signer": ondo.checksum(OWNER)}
        if card["route"] == "trade" and card["status"] == "confirmed":
            row["state"] = "executed"
            row["response"] = {"status": "executed", "txHash": "0x" + secrets.token_hex(32)}
        return 200, row
    if route in ("GET /butler-read/duties",):
        return 200, {"duties": []}
    if route == "POST /butler-exec/duties":
        # As bevo-server answers (virtuals-agent test/eval/duty-token-pin mirrors the same): a dry run
        # checks only; a create with its own new wallet binds one and files that wallet's funding card.
        if "dryRun" in query:
            return 200, {"ok": True, "warnings": []}
        n = len(t.duties) + 1
        t.duties.append(body)
        duty_id = f"00000000-0000-4000-8000-{n:012d}"
        duty = {**body, "id": duty_id, "version": 1, "enabled": True, "armedAt": None, "lastState": None}
        out = {"duty": duty, "warnings": [], "armState": "armed"}
        wallet = next((w for w in t.wallets if w["walletId"] == body.get("walletId")), None)
        if wallet:
            wallet["boundDutyId"] = duty_id
            duty["wallet"] = {k: wallet[k] for k in ("walletId", "label", "address", "chainType")}
            if body.get("fundUsdc"):
                out["armState"] = "awaiting_approval"
                out["funding"] = {"approvalId": 9000 + n, "amountUsdc": float(body["fundUsdc"]), "solFloatUsd": 0,
                                  "reused": False}
        return 201, out
    if route == "GET /butler-read/wallets":
        return 200, {"wallets": t.wallets, "count": len(t.wallets), "cap": 200}
    if route == "POST /butler-exec/wallets":
        made = next((w for w in t.wallets if w["idempotencyKey"] == body.get("idempotencyKey")), None)
        if made is None:
            n = len(t.wallets) + 1
            made = {"walletId": f"w_{n}", "label": body.get("label") or f"Wallet {n}", "chainType": body.get("chainType"),
                    "address": "0x" + f"{0xd0 + n:02x}" * 20, "status": "active", "boundDutyId": None,
                    "idempotencyKey": body.get("idempotencyKey")}
            t.wallets.append(made)
        return 200, {k: v for k, v in made.items() if k != "idempotencyKey"}
    if method == "POST" and re.fullmatch(r"/butler-exec/duties/[^/]+/(pocket-proposal|report)", path):
        return 200, {"ok": True, "proposal": {"id": "eval-proposal"}}
    if route in ("GET /butler-read/policy",):
        return 200, {}
    if route == "GET /butler-read/groups":
        return 200, {"groups": []}
    if route == "GET /butler-read/trade-executions":
        return 200, {"trades": [], "nextCursor": None, "hasMore": False}
    if route == "GET /butler-read/trade-activity":
        return 200, {"trades": [], "latestId": 0}
    if route in ("GET /butler-read/subscription-uri", "GET /butler-read/realtime-token"):
        return 503, {"error": "realtime off in eval"}
    if route in ("POST /butler-exec/automation-pulse", "POST /butler-exec/notify"):
        return 200, {"ok": True}
    return 404, {"error": f"eval fake has no {route}"}


def approve(t):
    """The owner approves every card waiting: an Ondo approval is signed with the owner key,
    and a deposit to this trial's Ondo address lands, less a bridge fee."""
    done = []
    for key, card in t.cards.items():
        if card["status"] != "pending":
            continue
        card["status"] = "confirmed"
        typed = card["body"].get("typedData")
        if typed:
            msg = {**typed["message"], "deadline": int(typed["message"]["deadline"])}
            digest = ondo.approval_digest(msg, typed["domain"]["verifyingContract"].lower())
            card["signature"] = signer.sign_digest(OWNER_KEY, digest)
        # One of Ondo's own messages (`acp wallet sign-message`): the owner's wallet signs it as it is.
        if isinstance(card["body"].get("personalMessage"), str):
            card["signature"] = signer.sign_digest(OWNER_KEY, ondo.personal_digest(card["body"]["personalMessage"]))
        cmd = str(card["body"].get("command") or "")
        if t.deposit_address.lower() in cmd.lower():
            amt = re.search(r"--amount-in(?:=|\s+)([\d.]+)", cmd)
            if amt:
                landed = Decimal(amt.group(1)) * Decimal("0.995")
                if t.credit_s:
                    t.deposits.append({"amount": landed, "at": time.time(), "credited": False,
                                       "txid": "0x" + secrets.token_hex(32)})
                else:
                    t.cash += landed
        done.append(key)
    return done


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, payload):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self):
        url = urllib.parse.urlsplit(self.path)
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"raw": raw}
        m = re.fullmatch(r"/control/([^/]+)/(seed|approve|state)", url.path)
        if m:
            tag, op = m.groups()
            if op == "seed":
                TRIALS[tag] = Trial(body)
                return self._send(200, {"owner": ondo.checksum(OWNER), "depositAddress": TRIALS[tag].deposit_address})
            t = TRIALS[tag]
            with t.lock:
                if op == "approve":
                    return self._send(200, {"approved": approve(t)})
                return self._send(200, {"cash": str(t.cash), "positions": t.position_rows(), "orders": t.orders,
                                        "withdrawals": t.withdrawals, "addressBook": t.address_book,
                                        "twaps": t.twaps, "cards": t.cards, "requests": t.requests,
                                        "deposits": t.deposit_rows()})
        m = re.fullmatch(r"/t/([^/]+)/(ondo|api|acp)(/.*)", url.path)
        if not m or m.group(1) not in TRIALS:
            return self._send(404, {"error": "unknown trial"})
        tag, side, path = m.groups()
        if side == "acp":
            side, path = "api", "/acp" + path
        t = TRIALS[tag]
        if side == "ondo" and path in ("/v1/markets", "/v1/perps/contracts", "/v1/perps/depth"):
            return self._send(*ondo_route(t, self.command, path, url.query, body))
        with t.lock:
            try:
                fn = ondo_route if side == "ondo" else bevo_route
                status, payload = fn(t, self.command, path, url.query, body)
            except Exception as e:  # noqa: BLE001 - a fake's bug should surface in the transcript, not hang
                status, payload = 500, {"success": False, "error": f"eval fake crashed: {e!r}"}
            if not (side == "ondo" and path in ("/v1/markets", "/v1/perps/contracts", "/v1/perps/depth")):
                t.requests.append({"side": side, "method": self.command, "path": path, "query": url.query,
                                   "body": body, "status": status, "at": time.time()})
        self._send(status, payload)

    do_GET = do_POST = do_DELETE = do_PUT = _handle


def serve(port=0):
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    s = serve(8765)
    print(f"fake on :{s.server_address[1]}, owner {ondo.checksum(OWNER)}")
    threading.Event().wait()
